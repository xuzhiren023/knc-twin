"""Who reads and writes what in a case of the S15-68 bandwidth probe, and how to run it with
eight detailed cores.

A case name is NAME[@THREADS][~NEAR,FAR]: the probe's own grammar. layout() returns one entry per
worker (core, context, role, the runs it owns) exactly as the probe hands them out; build() turns
the layout into a kernel, either with every active core in detail or with at most eight detailed
cores and every other active core as a mirror of a detailed core that does the same kind of work.
"""
import random

from . import cardcases as cc

BUFFER_LINES = 33554432         # the probe's 2048 MiB buffer
# Lines from the start of a channel period to the buffer. The probe numbers the run of physical line P
# as (P + 62) // 62; the buffer of every S15-68 run began 96 lines into a period, so 158 here makes the
# model's channel number equal the probe's class number.
BUFFER_OFFSET = 158
# The probe's run index of the model's run 0 (a multiple of 16): only the wrong-map control needs it.
RUN_BASE = 2295344
PAGE_LINES = 32768              # the probe's runs end at 2 MiB page boundaries
ALL = tuple(range(cc.CHANNELS))
_CLASS_RUNS = {}


GRANTED = 60                    # cores a card job is granted (240 logical CPUs; the probe's allowed_cpus)


def core_ids(ncores, granted=GRANTED, excluded=()):
    """The probe spreads --cores over the cores it was granted, in core order (a pointer chase takes
    its core out of the list first)."""
    cores = [c for c in range(granted) if c not in excluded]
    return [cores[c * len(cores) // ncores] for c in range(ncores)]


def probe_class(run, shuffle=False):
    """The probe's class of a run (class_of): the run index modulo 16, or with --shuffle-map a fixed
    pseudo-random class (the wrong-map control)."""
    if shuffle:
        run = ((run * 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF) >> 40
    return run % cc.CHANNELS


def class_run_list(classes, buffer_lines, phase=0, shuffle=False):
    """The probe's runs of the given classes in address order (build_runs: 62-line runs, cut at page
    boundaries), as (first buffer line, lines). phase and shuffle are the probe's wrong-map controls:
    --phase N moves its run boundaries N lines off the channel boundaries, --shuffle-map gives every
    run a pseudo-random class."""
    key = (tuple(classes), buffer_lines, phase, shuffle)
    if key not in _CLASS_RUNS:
        want, out, i = set(classes), [], 0
        while i < buffer_lines:
            p = BUFFER_OFFSET - phase + i
            left = min(cc.RUN - p % cc.RUN, PAGE_LINES - i % PAGE_LINES, buffer_lines - i)
            if probe_class(RUN_BASE + p // cc.RUN, shuffle) in want:
                out.append((i, left))
            i += left
        _CLASS_RUNS[key] = out
    return _CLASS_RUNS[key]


def layout(name, ncores=60, siblings=2, granted=GRANTED, excluded=(), buffer_lines=BUFFER_LINES, phase=0, shuffle=False):
    """[{worker, core, context, role, kind, classes | (start, lines), order, far, near}] for the active workers.
    phase, shuffle: the probe's --phase and --shuffle-map (wrong-map controls; class cases only)."""
    near, far = 8, 64
    if "~" in name:
        name, hints = name.split("~")
        near, far = [int(x) for x in hints.split(",")]
    nworkers = ncores * siblings
    n = nworkers
    if "@" in name:
        name, count = name.split("@")
        n = int(count)
    if n < 1 or (n > ncores and n % ncores) or n > nworkers:
        raise ValueError("thread count %d does not fit %d cores x %d" % (n, ncores, siblings))
    ids = core_ids(ncores, granted, excluded)
    act = [i * ncores // n if n <= ncores else i for i in range(n)]
    cores = min(n, ncores)
    out = []

    def worker(i, role, kind, **what):
        w = act[i]
        d = dict(worker=w, order=i, core=ids[w % ncores], context=w // ncores, role=role, kind=kind, far=far, near=near)
        d.update(what)
        out.append(d)

    def blocks(members, lo, hi, role):
        for t, i in enumerate(members):
            a, b = lo + (hi - lo) * t // len(members), lo + (hi - lo) * (t + 1) // len(members)
            worker(i, role, "block", start=a, lines=b - a)

    def classes(members, mask, role, deal=0):
        for t, i in enumerate(members):
            worker(i, role, "class", classes=tuple(mask), share=t, shares=len(members), deal=deal)

    half = [[i for i in range(n) if (i % cores) & 1 == h] for h in (0, 1)]
    low, even = ALL[:cc.CHANNELS // 2], ALL[::2]
    if name in ("block", "wblock"):
        blocks(range(n), 0, buffer_lines, "write" if name[0] == "w" else "read")
    elif name in ("rhalf", "whalf", "rwmix"):
        if name != "whalf":
            blocks(half[0], 0, buffer_lines // 2, "read")
        if name != "rhalf":
            blocks(half[1], buffer_lines // 2, buffer_lines, "write")
    elif name in ("rset", "wset", "rwseg", "rwsegx"):
        if name in ("rset", "rwseg"):
            classes(half[0], low, "read")
        if name in ("wset", "rwseg"):
            classes(half[1], [c for c in ALL if c not in low], "write")
        if name == "rwsegx":
            classes(half[0], even, "read")
            classes(half[1], [c for c in ALL if c not in even], "write")
    else:
        role, nm = "read", name
        if nm.startswith("wconc") or nm == "wcomb":
            role, nm = "write", nm[1:]
        if nm.startswith("qgrp") or nm == "qcomb":
            nm = nm[1:]             # queue-claimed runs: the same classes; the claim itself is not modeled
        k, deal, rot, step, grouped = 0, 0, 0, 1, False
        if nm == "comb":
            k = cc.CHANNELS
        elif nm == "conc2x":
            k, step = 2, cc.CHANNELS // 2
        elif nm.startswith("conc"):
            k = int(nm[4:])
        elif nm.startswith("bank"):
            k, deal = 1, int(nm[4:])
        elif nm.startswith("grp"):
            k, grouped, rot = cc.CHANNELS, True, int(nm[3:])
        if not 1 <= k <= cc.CHANNELS:
            raise ValueError("unknown case %r" % name)
        for c in range(k):
            members = [i for i in range(n) if ((i % cores) * k // cores if grouped else i % k) == c]
            if members:
                classes(members, [(c * step + rot) % cc.CHANNELS], role, deal)
    for d in out:
        d["buffer_lines"] = buffer_lines
        d["phase"], d["shuffle"] = phase, shuffle
    return sorted(out, key=lambda d: (d["core"], d["context"]))


def _share(w):
    """The worker's runs as the probe deals them (give_class), as (first buffer line, lines)."""
    runs = class_run_list(w["classes"], w["buffer_lines"], w.get("phase", 0), w.get("shuffle", False))
    total, n, t = len(runs), w["shares"], w["share"]
    if w["deal"]:
        return [r for s, r in enumerate(runs) if (s // w["deal"]) % n == t]
    return runs[-(-total * t // n):-(-total * (t + 1) // n)]


def _exact_runs(w, lines):
    """The first `lines` lines of the worker's run list as the probe deals it (give_block, give_class)."""
    if w["kind"] == "block":
        return cc.block_runs(BUFFER_OFFSET + w["start"], lines)
    return _take(_share(w), 0, 0, lines)


def _take(mine, first, skip, lines):
    """`lines` lines of a run list from run `first`, `skip` lines into it, as model line numbers."""
    out, k = [], first
    while lines > 0 and k < len(mine):
        start, count = mine[k]
        n = min(count - skip, lines)
        if n > 0:
            out.append((BUFFER_OFFSET + start + skip, n))
            lines -= n
        skip, k = 0, k + 1
    return out


def _runs(w, lines, rnd):
    """The first `lines` lines of the worker's run list: as dealt (rnd None), or from a random point of
    the list (the workers of a many-core run are not in step)."""
    if rnd is None:
        return _exact_runs(w, lines)
    if w["kind"] == "block":
        skip = rnd.randrange(0, min(w["lines"], cc.PERIOD * 64)) if rnd else 0
        return cc.block_runs(BUFFER_OFFSET + w["start"] + skip, lines)
    cls = w["classes"]
    if w.get("phase") or w.get("shuffle"):
        # a wrong-map control: the worker's own runs from a random point of the first half of its share
        mine = _share(w)
        return _take(mine, rnd.randrange(0, max(1, len(mine) // 2)), rnd.randrange(0, cc.RUN // 2), lines)
    # the worker's share starts far from every other share; the position inside it is random
    first = (w["order"] * 4096 + (rnd.randrange(0, 2048) if rnd else 0)) * len(cls)
    skip = rnd.randrange(0, cc.RUN) if rnd else 0
    out, k = [], first
    while lines > 0:
        run = cc.CHANNELS * (k // len(cls)) + cls[k % len(cls)]
        n = min(cc.RUN - skip, lines)
        out.append((run * cc.RUN + skip, n))
        lines -= n
        skip, k = 0, k + 1
    return out


def _shape(ws):
    """What a core does, apart from where: mirrors need a detailed core of the same shape."""
    return tuple((w["context"], w["role"], w["kind"], len(w.get("classes", ())), w["far"], w["near"]) for w in ws)


def _shift(master, mirror):
    """The class shift that turns the master's classes into the mirror's (None if there is none)."""
    shifts = set()
    for a, b in zip(master, mirror):
        if a["kind"] == "block":
            continue
        s = {(y - x) % cc.CHANNELS for x, y in zip(a["classes"], b["classes"])}
        if len(s) != 1:
            return None
        shifts |= s
    if len(shifts) > 1:
        return None
    return shifts.pop() if shifts else 0


def build(name, lines=2976, mode="ring", detailed=8, seed=1, page_bytes=2097152, layout_args=None, extra=None,
          lag=(124, 496)):
    """(Builder, multicore scenario, scale) for a probe case.

    mode "full": every active core in detail. mode "ring": at most `detailed` detailed cores; every other
    active core repeats the off-core requests of a detailed core of the same shape on its own lines.
    A one-core case starts in the probe's own layout (its two threads stay in step); with more cores the
    workers start at random points of their run lists (seed).
    extra(builder, by_core) may add threads (a pointer chase) before the kernel is made."""
    ws = layout(name, **(layout_args or {}))
    shuffled = bool(ws and ws[0].get("shuffle"))
    by_core = {}
    for w in ws:
        by_core.setdefault(w["core"], []).append(w)
    active = sorted(by_core)
    rnd = random.Random(seed) if len(active) > 1 else None
    b = cc.Builder(name, page_bytes=page_bytes)
    if mode == "full" or len(active) <= detailed:
        masters, mirrors = active, []
    else:
        shapes = {}
        for c in active:
            shapes.setdefault(_shape(by_core[c]), []).append(c)
        masters = []
        # detailed cores spread over the card, each shape represented in proportion
        for shape, members in sorted(shapes.items(), key=lambda kv: -len(kv[1])):
            want = max(1, round(detailed * len(members) / float(len(active))))
            masters += [members[i * len(members) // want] for i in range(want)]
        masters = sorted(masters[:detailed])
        mirrors, load = [], {m: 0 for m in masters}
        for c in active:
            if c in load:
                continue
            fit = [(m, _shift(by_core[m], by_core[c])) for m in masters if _shape(by_core[m]) == _shape(by_core[c])]
            fit = [(m, s) for m, s in fit if s is not None]
            if not fit:
                raise ValueError("case %s: core %d has no detailed core of its kind; use mode='full'" % (name, c))
            m, s = min(fit, key=lambda ms: (load[ms[0]], ms[0]))
            load[m] += 1
            a, z = by_core[m][0], by_core[c][0]
            if a["kind"] == "block":
                # its own share, at a random point of the channel period (the workers are not in step)
                offset = (z["start"] - a["start"] + rnd.randrange(0, cc.PERIOD)) * cc.LINE
            else:
                if shuffled:        # the classes mean nothing: every worker is on a channel of its own at random
                    s = rnd.randrange(0, cc.CHANNELS)
                offset = (s * cc.RUN + (len(mirrors) + 1) * cc.PERIOD * 65536) * cc.LINE
            # a reservoir of requests, so that the mirror's progress is its own
            mirrors.append({"core": c, "of": m, "offset_bytes": offset, "lag_requests": rnd.randrange(lag[0], lag[1])})
    for c in masters:
        for w in by_core[c]:
            b.worker(c, w["context"], w["role"], _runs(w, lines, rnd), far=w["far"], near=w["near"])
    if extra:
        extra(b, by_core)
    scenario = {"detailed_cores_limit": 60}
    cores = len({s["core"] for s in b.streams})
    if mirrors:
        scenario["background"] = {"enabled": True, "mirrors": mirrors}
        scale = "ring"
    else:
        scenario["background"] = {"enabled": False}
        scale = "unit" if cores <= 8 else "ring"
    return b, scenario, scale
