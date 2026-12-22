"""Independent simulations on several host processors (0.5.0, knc_model/jobs.py): how many
processes a run uses, that results come back in the order of the work, and that every command gives
the same results on several processes as on one.

These are tests of the host side only. One simulation is one sequential event loop; nothing here
changes a prediction.
"""
import contextlib
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import helpers

from knc_model import jobs
from knc_model.errors import InvalidInput

STARTS_WORKERS = True       # selftest runs this module in the calling process, not in one of its workers

# a fresh top-level process without the inline time, so that worker processes really compute
NO_INLINE = "import sys; from knc_model import jobs; jobs.INLINE_SECONDS = 0.0; "


def fresh(code, *argv):
    env = dict(os.environ)
    env.pop(jobs.ENV, None)
    return subprocess.run([sys.executable, "-c", NO_INLINE + code] + [str(a) for a in argv], cwd=helpers.SCRIPTS, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


def twin(*argv):
    """knc_twin.py with the given arguments; returns (exit code, result.json, output directory)."""
    out = os.path.join(tempfile.mkdtemp(prefix="knc-twin-jobs-"), "out")
    p = fresh("from knc_model import cli; sys.exit(cli.main(sys.argv[1:]))", *(list(argv) + ["--out", out]))
    path = os.path.join(out, "result.json")
    if not os.path.exists(path):
        raise AssertionError("no result.json (exit %d): %s %s" % (p.returncode, p.stdout[-800:], p.stderr[-1500:]))
    with open(path, encoding="utf-8") as f:
        return p.returncode, json.load(f), out


class TestHowManyProcesses(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(jobs.ENV, None)

    def test_auto_is_the_host_up_to_a_limit_and_max_is_the_host(self):
        with mock.patch.object(jobs, "host_cpus", return_value=48):
            self.assertEqual(jobs.resolve("auto"), jobs.AUTO_LIMIT)
            self.assertEqual(jobs.resolve(None), jobs.AUTO_LIMIT)
            self.assertEqual(jobs.resolve("max"), 48)
        with mock.patch.object(jobs, "host_cpus", return_value=4):
            self.assertEqual(jobs.resolve("auto"), 4)
            self.assertEqual(jobs.resolve("max"), 4)
        self.assertGreaterEqual(jobs.host_cpus(), 1)

    def test_a_number_is_taken_as_it_is(self):
        self.assertEqual(jobs.resolve("3"), 3)
        self.assertEqual(jobs.resolve(12), 12)
        self.assertEqual(jobs.resolve(" 1 "), 1)

    def test_the_environment_sets_the_default_and_the_option_wins(self):
        os.environ[jobs.ENV] = "5"
        self.assertEqual(jobs.resolve(None), 5)
        self.assertEqual(jobs.resolve("2"), 2)
        self.assertEqual(jobs.describe(None)["from"], jobs.ENV)
        self.assertEqual(jobs.describe("2"), {"processes": 2, "host_processors": jobs.host_cpus(), "from": "--jobs"})
        os.environ[jobs.ENV] = "max"
        self.assertEqual(jobs.resolve(None), jobs.host_cpus())

    def test_a_value_that_is_no_count_is_refused(self):
        for bad in ("0", "-2", "many", "1.5"):
            with self.assertRaises(InvalidInput, msg=bad):
                jobs.resolve(bad)
        os.environ[jobs.ENV] = "several"
        with self.assertRaises(InvalidInput):
            jobs.resolve(None)

    def test_a_worker_uses_one_process(self):
        with mock.patch.object(jobs, "_in_worker", True):
            self.assertEqual(jobs.resolve("max"), 1)
            self.assertEqual(list(jobs.run(math.sqrt, [4.0, 9.0], jobs="max", inline_seconds=0)), [2.0, 3.0])


class TestOrderedRun(unittest.TestCase):
    VALUES = [float(v * v) for v in range(60)]

    def setUp(self):
        if jobs._in_worker:
            self.skipTest("needs a process that may start workers")

    def test_results_come_in_the_order_of_the_tasks_and_equal_one_process(self):
        stats = {}
        several = list(jobs.run(math.sqrt, self.VALUES, jobs=3, inline_seconds=0, stats=stats))
        self.assertEqual(several, [float(v) for v in range(60)])
        self.assertEqual(several, list(jobs.run(math.sqrt, self.VALUES, jobs=1)))
        self.assertEqual(stats, {"tasks": 60, "processes": 3, "in_workers": 60})

    def test_tasks_with_a_higher_priority_start_first_and_the_order_of_results_stays(self):
        priority = [1 if v in (16.0, 2500.0) else 0 for v in self.VALUES]
        self.assertEqual(list(jobs.run(math.sqrt, self.VALUES, jobs=2, inline_seconds=0, priority=priority)),
                         [float(v) for v in range(60)])
        plan = jobs._Plan(math.sqrt, self.VALUES, 2, priority)
        self.assertEqual(list(plan.order)[:4], [4, 50, 0, 1])

    def test_short_work_starts_no_worker_process(self):
        jobs._shutdown()
        before, stats = jobs._started, {}
        self.assertEqual(list(jobs.run(math.sqrt, self.VALUES, jobs=4, stats=stats)), [float(v) for v in range(60)])
        self.assertEqual(jobs._started, before)
        self.assertEqual(stats, {"tasks": 60, "processes": 4, "in_workers": 0})

    def test_one_pool_serves_the_runs_that_follow(self):
        jobs._shutdown()
        before = jobs._started
        for _ in range(3):
            list(jobs.run(math.sqrt, self.VALUES, jobs=2, inline_seconds=0))
        self.assertEqual(jobs._started, before + 1)

    def test_never_more_tasks_at_once_than_processes(self):
        self._busy_caller([0.3] * 12)

    def test_the_same_when_the_workers_need_long_to_start(self):
        """Found by a run of the whole suite in one process on a busy host: the test above gave the worker
        processes one second to start and to finish two tasks, and failed when they needed longer. The
        first two tasks of the workers stand in for a slow start here."""
        self._busy_caller([0.3, 1.5, 1.5] + [0.3] * 9)

    def _busy_caller(self, seconds):
        import threading
        import time
        plan = jobs._Plan(time.sleep, seconds, 3, None)
        self.addCleanup(plan.close)
        most = {True: 0, False: 0}
        real = plan.done

        def done(future):
            with plan.cond:
                most[plan.here] = max(most[plan.here], plan.in_flight)
            real(future)
        plan.done = done
        with plan.cond:                     # this process takes the first task itself, as before the workers start
            plan.waiting.discard(0)
            plan.here = True
        self.assertTrue(plan.start())
        feeder = threading.Thread(target=plan.feed)
        feeder.daemon = True
        feeder.start()
        # the workers go on while this process is busy, two at a time. How long they need to start is the
        # host's affair: wait for their fourth task, not for a fixed time
        until = time.time() + 120.0
        with plan.cond:
            while len(plan.futures) < 4 and time.time() < until:
                plan.cond.wait(0.05)
            self.assertLessEqual(plan.in_flight, 2)
            taken = len(plan.futures)
            plan.here = False
            plan.cond.notify_all()
        self.assertGreaterEqual(taken, 4)
        self.assertEqual([plan.result(i) for i in range(1, len(seconds))], [None] * (len(seconds) - 1))
        plan.close()
        self.assertLessEqual(most[True], 2)
        self.assertEqual(most[False], 3)

    def test_an_error_of_a_task_is_raised_where_its_result_is_due(self):
        got = []
        with self.assertRaises(ValueError):
            for value in jobs.run(math.sqrt, [4.0, 9.0, -1.0, 16.0, 25.0], jobs=2, inline_seconds=0):
                got.append(value)
        self.assertEqual(got, [2.0, 3.0])

    def test_a_worker_starts_no_workers_and_tells_its_programs_the_same(self):
        self.assertEqual(list(jobs.run(jobs.resolve, ["max", "auto", "7"], jobs=3, inline_seconds=0)), [1, 1, 1])
        self.assertEqual(list(jobs.run(helpers.environment, [jobs.ENV] * 2, jobs=2, inline_seconds=0)), ["1", "1"])

    def test_the_work_is_finished_here_when_no_worker_can_start(self):
        err = io.StringIO()
        with mock.patch.object(jobs, "_executor", return_value=None), contextlib.redirect_stderr(err):
            self.assertEqual(list(jobs.run(math.sqrt, self.VALUES, jobs=3, inline_seconds=0)), [float(v) for v in range(60)])

    def test_the_work_is_finished_here_when_a_worker_dies(self):
        err, stats = io.StringIO(), {}
        with contextlib.redirect_stderr(err):
            got = list(jobs.run(helpers.stop_in_worker, list(range(8)), jobs=2, inline_seconds=0, stats=stats))
        self.assertEqual(got, [2 * v for v in range(8)])
        self.assertIn("the rest of the work runs in this process", err.getvalue())
        self.assertEqual(stats["in_workers"], 0)
        # and the next run gets a new pool
        self.assertEqual(list(jobs.run(math.sqrt, [4.0, 9.0, 16.0], jobs=2, inline_seconds=0)), [2.0, 3.0, 4.0])


def same_but(a, b, *volatile):
    a, b = dict(a), dict(b)
    for key in volatile:
        a.pop(key, None)
        b.pop(key, None)
    return a, b


class TestCommandsGiveTheSameResults(unittest.TestCase):
    """Each command once with one process and once with several: the same numbers, texts and order."""

    def setUp(self):
        if jobs._in_worker:
            self.skipTest("needs a process that may start workers")

    def _same_result(self, one, several, tasks, processes):
        for key in ("status", "message", "prediction", "parameters_used", "assumptions", "unsupported", "profile", "input"):
            self.assertEqual(one.get(key), several.get(key), key)
        self.assertEqual(one["host_execution"]["tasks_in_workers"], 0)
        self.assertEqual(several["host_execution"]["processes"], processes)
        self.assertEqual(several["host_execution"]["tasks"], tasks)
        self.assertEqual(several["host_execution"]["tasks_in_workers"], tasks)

    def test_batch(self):
        manifest = os.path.join(helpers.FIXTURES, "batch", "manifest.json")
        rc1, one, out1 = twin("batch", manifest, "--jobs", "1")
        rc3, several, out3 = twin("batch", manifest, "--jobs", "3")
        self.assertEqual((rc1, rc3), (0, 0))
        self._same_result(one, several, tasks=7, processes=3)
        with open(os.path.join(out1, "batch.md")) as a, open(os.path.join(out3, "batch.md")) as b:
            self.assertEqual(a.read(), b.read())

    def test_batch_with_a_candidate_that_cannot_run(self):
        with open(os.path.join(helpers.FIXTURES, "batch", "manifest.json")) as f:
            man = json.load(f)
        base = os.path.join(helpers.FIXTURES, "batch")
        for c in man["candidates"]:
            c["kernel"] = os.path.join(base, c["kernel"])
        man["candidates"] = man["candidates"][:3]
        man["candidates"].insert(1, {"name": "missing", "kernel": os.path.join(base, "no-such-kernel.json")})
        path = os.path.join(tempfile.mkdtemp(prefix="knc-twin-jobs-"), "manifest.json")
        with open(path, "w") as f:
            json.dump(man, f)
        rc1, one, _ = twin("batch", path, "--jobs", "1")
        rc2, several, _ = twin("batch", path, "--jobs", "2")
        self.assertEqual(rc1, rc2)
        self._same_result(one, several, tasks=4, processes=2)
        self.assertEqual([c["status"] == "ok" for c in several["prediction"]["candidates"]], [True, False, True, True])

    def test_batch_across_scales(self):
        from knc_model import cli
        from test_multicore_usability import register_kernel
        d = tempfile.mkdtemp(prefix="knc-twin-jobs-")

        def save(name, raw):
            path = os.path.join(d, name)
            with open(path, "w") as f:
                json.dump(raw, f)
            return path
        core = register_kernel(1)
        del core["streams"][0]["core"]
        manifest = save("manifest.json", {"schema": cli.BATCH_SCHEMA, "baseline": "core", "cross_scale": True, "candidates": [
            {"name": "core", "kernel": save("core.json", core)},
            {"name": "unit", "kernel": save("two.json", register_kernel(2)), "scale": "unit"},
            {"name": "ring", "kernel": save("two.json", register_kernel(2)), "scale": "ring"},
            {"name": "other work", "kernel": save("three.json", register_kernel(3)), "scale": "unit"}]})
        rc1, one, _ = twin("batch", manifest, "--jobs", "1")
        rc2, several, _ = twin("batch", manifest, "--jobs", "2")
        self.assertEqual(rc1, rc2)
        self._same_result(one, several, tasks=4, processes=2)
        self.assertEqual([c["status"] for c in several["prediction"]["candidates"]][:3], ["ok"] * 3)
        self.assertIn("l2.write_out_entries_per_core", several["parameters_used"])      # a parameter only the ring layer has

    def test_rollup(self):
        manifest = os.path.join(helpers.FIXTURES, "rollup", "manifest.json")
        rc1, one, _ = twin("rollup", manifest, "--jobs", "1")
        rc2, several, _ = twin("rollup", manifest, "--jobs", "2")
        self.assertEqual((rc1, rc2), (0, 0))
        self._same_result(one, several, tasks=several["host_execution"]["tasks"], processes=2)
        self.assertGreaterEqual(several["host_execution"]["tasks"], 2)

    def test_selftest(self):
        rc1, one, out1 = twin("selftest", "--pattern", "test_[fx]*.py", "--jobs", "1")
        rc2, several, out2 = twin("selftest", "--pattern", "test_[fx]*.py", "--jobs", "2")
        self.assertEqual((rc1, rc2), (0, 0))
        for key in ("tests_run", "failures", "errors", "skipped", "classes"):
            self.assertEqual(one["selftest"][key], several["selftest"][key], key)
        self.assertGreater(one["selftest"]["tests_run"], 20)
        self.assertGreater(several["host_execution"]["tasks_in_workers"], 0)

        def outcomes(out):
            with open(os.path.join(out, "unittest.log"), encoding="utf-8") as f:
                return [line for line in f.read().splitlines() if " ... " in line]
        self.assertEqual(outcomes(out1), outcomes(out2))
        self.assertEqual(len(outcomes(out1)), one["selftest"]["tests_run"])

    def test_selftest_runs_every_test_once(self):
        import unittest as ut
        from knc_model import cli
        tests_dir = os.path.join(helpers.ROOT, "tests")
        tasks, broken = cli.selftest_tasks(tests_dir, "test_*.py")
        suite = ut.TestLoader().discover(tests_dir, pattern="test_*.py", top_level_dir=tests_dir)

        def ids(s):
            for t in s:
                if isinstance(t, ut.TestSuite):
                    for x in ids(t):
                        yield x
                else:
                    yield t.id()
        self.assertEqual(broken.countTestCases(), 0)
        self.assertEqual(sorted(i for task in tasks for i in task["tests"]), sorted(ids(suite)))
        here = [t["name"] for t in tasks if t["here"]]
        self.assertTrue(here and all(name.startswith("test_v05_jobs.") for name in here), here)

    def test_card_harness(self):
        dirs = []
        for n in ("1", "2"):
            d = tempfile.mkdtemp(prefix="knc-twin-jobs-")
            p = fresh("import validate_card; sys.exit(validate_card.main(sys.argv[1:]))",
                      "--out", d, "--only", r"^B\.chase\.idle\.c[0-3]$", "--jobs", n)
            self.assertEqual(p.returncode, 0, p.stderr[-1500:])
            self.assertEqual(len(p.stdout.splitlines()), 4, p.stdout)
            dirs.append((d, [line.split("(")[0] for line in p.stdout.splitlines()]))
        (d1, lines1), (d2, lines2) = dirs
        self.assertEqual(lines1, lines2)
        self.assertEqual(sorted(os.listdir(d1)), sorted(os.listdir(d2)))
        for name in os.listdir(d1):
            with open(os.path.join(d1, name)) as a, open(os.path.join(d2, name)) as b:
                one, several = same_but(json.load(a), json.load(b), "seconds")
                self.assertEqual(one, several, name)

    def test_card_harness_predictions(self):
        texts = []
        for n in ("1", "2"):
            p = fresh("import validate_card; sys.exit(validate_card.main(sys.argv[1:]))",
                      "--predict", "idle/c0", "idle/c5", "idle/all", "--state", "B", "--chase-core", "59", "--jobs", n)
            self.assertEqual(p.returncode, 0, p.stderr[-1500:])
            texts.append([line.rsplit("(", 1)[0] for line in p.stdout.splitlines()])
        self.assertEqual(texts[0], texts[1])
        self.assertEqual(len(texts[0]), 3)
        self.assertIn("calibrated_forecast", texts[0][0])

    def test_heldout_harness(self):
        cases = os.path.join(helpers.ROOT, "tests", "heldout_native")
        reports = []
        for n in ("1", "2"):
            d = tempfile.mkdtemp(prefix="knc-twin-jobs-")
            p = fresh("import validate_heldout; sys.exit(validate_heldout.main(sys.argv[1:]))",
                      "--cases", cases, "--only-cases", "^w11-x87|^w10-scatter", "--out", d, "--jobs", n)
            self.assertEqual(p.returncode, 0, p.stderr[-1500:])
            with open(os.path.join(d, "validation.json"), encoding="utf-8") as f:
                reports.append(json.load(f))
        one, several = same_but(reports[0], reports[1], "python_seconds", "generated_utc", "invocation")
        self.assertEqual(one, several)
        self.assertEqual(len(several["rows"]), 12)
        self.assertTrue(all(row["status"] == "ok" for row in several["rows"]))


if __name__ == "__main__":
    unittest.main()
