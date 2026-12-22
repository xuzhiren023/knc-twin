"""Independent simulations on several host processors (standard library only).

One simulation is one sequential event loop and stays on one processor. What a multi-core host
speeds up is a set of simulations that do not depend on each other: the candidates of a batch, the
regions of a roll-up, the rows of a validation run, the classes of the test suite. Each of them is
a task here. A task gets everything it needs in its argument and returns plain data, so a run on N
processes gives the same results, in the same order, as a run on one.

Number of processes (`--jobs`, or the environment variable KNC_TWIN_JOBS when the option is absent):
  auto   the processors this process may use, at most AUTO_LIMIT (the default)
  max    every processor this process may use
  N      exactly N (1: everything in the calling process)

How a run goes: the calling process starts on the tasks itself, in their order. If the work is not
over after INLINE_SECONDS, every task nobody has started goes to worker processes, so short work
never pays for starting one and long work loses nothing by waiting. At most N tasks are computed at
any moment, the one the calling process is still finishing included. A worker never starts workers,
and neither does a program it starts.
"""
import collections
import os
import sys
import threading

from .errors import InvalidInput

ENV = "KNC_TWIN_JOBS"
AUTO_LIMIT = 8
INLINE_SECONDS = 2.0
WINDOWS_LIMIT = 61          # the most worker processes one pool can wait for on Windows

_in_worker = False
_pool = None                # (workers, executor): one pool, kept while the process lives
_pool_lock = threading.Lock()
_started = 0                # pools started (for the tests)


def host_cpus():
    """Processors this process may use: the affinity mask where the system has one."""
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def resolve(value=None):
    """The number of processes for `value` (None: KNC_TWIN_JOBS, else auto)."""
    if _in_worker:
        return 1
    if value is None or str(value).strip() == "":
        value = os.environ.get(ENV) or "auto"
    text = str(value).strip().lower()
    if text == "auto":
        return min(host_cpus(), AUTO_LIMIT)
    if text == "max":
        return host_cpus()
    try:
        n = int(text)
    except ValueError:
        raise InvalidInput("jobs must be a number of processes (1 or more), 'auto' or 'max', not %r" % (value,))
    if n < 1:
        raise InvalidInput("jobs must be 1 or more, not %d" % n)
    return n


def describe(value=None):
    """For a result file: how many processes a run may use and where the number came from."""
    given = value is not None and str(value).strip() != ""
    source = "--jobs" if given else (ENV if os.environ.get(ENV) else "default (auto: at most %d)" % AUTO_LIMIT)
    return {"processes": resolve(value), "host_processors": host_cpus(), "from": source}


def _note(text):
    sys.stderr.write("knc-twin: %s\n" % text)
    sys.stderr.flush()


def _mark_worker():
    global _in_worker
    _in_worker = True
    os.environ[ENV] = "1"       # a program this worker starts runs in one process too


def _shutdown(stop=False):
    """Give the pool up. stop: its workers are computing results nobody will read; end them now
    rather than let them finish (a pool waits for its workers when the program ends)."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        workers = list((getattr(pool[1], "_processes", None) or {}).values()) if stop else []
        try:
            pool[1].shutdown(wait=False)
        except Exception:
            pass
        for process in workers:
            try:
                process.terminate()
            except Exception:
                pass


def _executor(workers):
    """A pool of at least `workers` processes, or None where the host cannot start one."""
    global _pool, _started
    if sys.platform == "win32":
        workers = min(workers, WINDOWS_LIMIT)
    with _pool_lock:
        if _pool is not None and _pool[0] >= workers:
            return _pool[1]
    _shutdown()
    try:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor
        # "spawn" on every system: a worker is a fresh interpreter, never a copy of a process with threads
        ex = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"), initializer=_mark_worker)
    except (ImportError, OSError, ValueError, NotImplementedError) as e:
        _note("no worker processes on this host (%s: %s); the work runs in this process" % (type(e).__name__, e))
        return None
    with _pool_lock:
        _pool = (workers, ex)
        _started += 1
    return ex


class _Plan(object):
    """Who computes which task: this process until the inline time is over, worker processes from then on.

    Three threads meet here: the caller's (result), a feeder of its own that hands tasks to the pool
    (start, feed), and the pool's (done). The pool is never called with the plan's lock held and never
    from its own callback: it calls back while it holds a lock of its own."""

    def __init__(self, func, tasks, workers, priority):
        self.func, self.tasks, self.workers = func, tasks, workers
        self.cond = threading.Condition()
        self.waiting = set(range(len(tasks)))       # tasks nobody has started
        order = sorted(self.waiting, key=lambda i: (-priority[i], i)) if priority else range(len(tasks))
        self.order = collections.deque(order)       # the order in which workers take them
        self.futures = {}
        self.pool = None
        self.here = False                           # this process is computing a task itself
        self.in_flight = 0
        self.from_workers = 0                       # results a worker computed
        self.closed = False

    def start(self):
        """The pool, if tasks are left for it. True: there is one."""
        with self.cond:
            if self.closed or not self.waiting or self.pool is not None:
                return False
        pool = _executor(self.workers)
        with self.cond:
            self.pool = pool
            self.cond.notify_all()
        return pool is not None

    def feed(self):
        """Hand the tasks nobody has started to the pool, never more at a time than may be computed."""
        while True:
            with self.cond:
                while (not self.closed and self.pool is not None and self.order
                       and self.in_flight >= self.workers - (1 if self.here else 0)):
                    self.cond.wait()
                if self.closed or self.pool is None or not self.order:
                    return
                i = self.order.popleft()
                if i not in self.waiting:
                    continue            # this process computed it before the workers started
                self.waiting.discard(i)
                self.in_flight += 1
                pool = self.pool
            try:
                future = pool.submit(self.func, self.tasks[i])
            except Exception as e:      # the pool is broken or shut down: this process computes the task
                with self.cond:
                    self.in_flight -= 1
                    self.waiting.add(i)
                self.lost("%s: %s" % (type(e).__name__, e))
                return
            with self.cond:
                self.futures[i] = future
                self.cond.notify_all()
            future.add_done_callback(self.done)

    def done(self, future):     # a thread of the pool, or the thread that cancels
        with self.cond:
            self.in_flight -= 1
            self.cond.notify_all()

    def lost(self, why):
        with self.cond:
            had, self.pool = self.pool is not None and not self.closed, None
            self.cond.notify_all()
        if had:
            _shutdown()
            _note("the worker processes stopped (%s); the rest of the work runs in this process" % why)

    def result(self, i):
        with self.cond:
            while i not in self.futures:
                if self.pool is None and i in self.waiting:     # no workers (yet, or any more): this process computes it
                    self.waiting.discard(i)
                    self.here = True
                    break
                self.cond.wait()                                # a worker takes it as soon as one is free
            future = self.futures.get(i)
        if future is None:
            try:
                return self.func(self.tasks[i])
            finally:
                with self.cond:
                    self.here = False
                    self.cond.notify_all()
        from concurrent.futures.process import BrokenProcessPool
        try:
            value = future.result()
        except BrokenProcessPool as e:          # a worker died (out of memory, killed) or could not load the task
            self.lost("%s" % (e,))
            return self.func(self.tasks[i])
        self.from_workers += 1
        return value

    def close(self):
        """The caller is through, with every result or without (an error, or it stopped asking)."""
        with self.cond:
            self.closed = True
            unread = [f for f in self.futures.values() if not f.done()]
            self.cond.notify_all()
        if unread:
            _shutdown(stop=True)


def run(func, tasks, jobs=None, inline_seconds=None, priority=None, stats=None):
    """Yield func(task) for every task, in the order of `tasks`.

    func must be a function of a module (workers import it by name); its argument and result must be
    plain data. priority: one number per task; when workers take over, they take tasks with a higher
    number first (put a task known to be long there). stats: a dict that receives the number of
    tasks, the processes allowed and how many results workers computed. An exception a task raises
    is raised here when its result is due."""
    tasks = list(tasks)
    allowed = resolve(jobs)
    workers = min(allowed, len(tasks))
    if stats is not None:
        stats.update(tasks=len(tasks), processes=allowed, in_workers=0)
    if workers < 2:
        for task in tasks:
            yield func(task)
        return
    if inline_seconds is None:
        inline_seconds = INLINE_SECONDS
    plan = _Plan(func, tasks, workers, priority)

    def take_over():
        if plan.start():
            plan.feed()
    timer = None
    if inline_seconds > 0:
        timer = threading.Timer(inline_seconds, take_over)
        timer.daemon = True
        timer.start()
    elif plan.start():
        feeder = threading.Thread(target=plan.feed)
        feeder.daemon = True
        feeder.start()
    try:
        for i in range(len(tasks)):
            value = plan.result(i)
            if stats is not None:
                stats["in_workers"] = plan.from_workers
            yield value
    finally:
        if timer is not None:
            timer.cancel()
        plan.close()
