#!/usr/bin/env python3
"""Compare the multi-core model (--scale unit|ring) with measurements made on the card.

  validate_card.py --out DIR [--only REGEX] [--mode ring|check|full|both] [--shard K/N] [--list] [--jobs N|auto|max]
  validate_card.py --report DIR [--write-doc]
  validate_card.py --predict CASE [CASE ...] --state B|C|D [--cores N] [--siblings N] [--chase-core K]
                   [--granted N] [--page-bytes 4096] [--shuffle-map] [--clock-hz HZ] [--out DIR]

Every case rebuilds a program that ran on a Xeon Phi 7120 (the S15-68 bandwidth probe from its
compiler output, the S18-135 power demo from its source) with the same cores, threads, hint
distances and placement over the GDDR5 channels, runs it in the twin and compares the result with
the number measured on the card. Rows marked "calibration" fixed one parameter of
profiles/ring-7120.json or of a state overlay; every other row is a validation row.

mode ring: at most eight detailed cores; every other active core is a mirror (the supported mode).
mode check: the six rows the record repeats with every active core in detail, the check on the
mirror approximation (about two minutes on six processors).
mode full: every row with more than eight active cores that way (many times longer; the report
then shows a second figure on each of those rows). mode both: ring and full.

Results are written one JSON per case and mode into DIR; --report prints the table and, with
--write-doc, rewrites references/card-validation.md and references/card-validation.json.

--predict runs probe cases that have no measurement yet (the probe's own case grammar,
NAME[@THREADS][~NEAR,FAR]) and prints the twin's figure and result class for each: the prediction to
write down before a card run. --chase-core adds the pointer chase on that core and prints its
latency; a chase case is LOAD/all or LOAD/cK as in the probe (idle/c3: no load, chase on channel
class 3). --granted N: the card job was granted cores 0..N-1 only (the probe then spreads --cores
over those). --page-bytes 4096: the probe ran with --pages small. --shuffle-map: the probe's
wrong-map control. --clock-hz sets the core clock
when the card does not run at a clock a state names.

--jobs N|auto|max (or KNC_TWIN_JOBS): the cases are independent simulations and run in worker
processes; auto, the default, is the host's processors and eight at most. The figures do not depend
on it. The 140 rows hold about 100 minutes of simulation; the longest single row takes 17 to 25.
"""
import argparse
import json
import os
import random
import re
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from knc_model import ENGINE_VERSION, cardcases as cc, cardlayout as cl, functional, jobs, multicore, timing  # noqa: E402
from knc_model.profile import load_profile  # noqa: E402
from knc_model.util import resource_path  # noqa: E402

STATES = {
    "A": dict(overlays=[], page=4096, text="Turbo off (1.238 GHz), ECC on, 4 KiB pages"),
    "B": dict(overlays=["state-turbo-on"], page=2097152, text="Turbo on (1.333 GHz), ECC on, 2 MiB pages"),
    "C": dict(overlays=["state-ecc-off"], page=2097152, text="Turbo off (1.238 GHz), ECC off, 2 MiB pages"),
    "D": dict(overlays=["state-turbo-on", "state-ecc-off"], page=2097152, text="Turbo on (1.333 GHz), ECC off, 2 MiB pages"),
}
SOURCES = {
    "map": "S15-68 bandwidth probe, map phase (2048 MiB, 0.4 s x 5, median)",
    "affine": "S15-68 bandwidth probe, affine phase",
    "latency": "S15-68 bandwidth probe, latency phase (pointer chase on one core beside the workers)",
    "pool": "S15-68 bandwidth probe, pool phase (one core, 512 MiB)",
    "fronts": "S15-68 bandwidth probe, fronts phase (one core, 512 MiB)",
    "fixed": "S15-68 bandwidth probe, fixed phase, time-boxed rows",
    "wrongmap": "S15-68 bandwidth probe, fixed phase, wrong-map controls (--shuffle-map, --phase 31), time-boxed rows",
    "s18-115": "S18-115 read-ceiling probe on the card (docs/research/S18-115-phi-read-ceiling.md)",
    "s18-135": "S18-135 power demo, per-card results",
}
CASES = []


def case(cid, state, kind, measured, unit, src, role="validation", note="", **kw):
    CASES.append(dict(id=cid, state=state, kind=kind, measured=measured, unit=unit, source=SOURCES[src], role=role, note=note, **kw))


def probe(state, spec, gbs, src, role="validation", note="", cores=60, tag=None, **kw):
    cid = "%s.%s%s" % (state, tag or ("c%d." % cores if cores != 60 else ""), spec)
    case(cid, state, "probe", gbs, "GB/s", src, role, note, spec=spec, cores=cores, **kw)


# ---- one core (state B) ----------------------------------------------------------------------------
# The three class walks decided which loads wait after a scalar store: with the 0.4.0 rule (every load) the twin
# read them 17.4%, 5.9% and 3.1% low. A row that chose a rule is a calibration row.
CHOSE = ("chose which loads wait after a scalar store (store.load_after_store_interlock_scope): %s with the 0.4.0 rule, "
         "where every load waits")
for spec, gbs, src in (("block@1", 5.331, "pool"), ("block", 5.330, "pool"), ("conc1@1", 3.567, "fronts"),
                       ("conc2", 4.798, "fronts"), ("conc1", 4.900, "fronts"), ("wblock@1", 5.625, "pool")):
    chose = {"conc1@1": "-17.4%", "conc2": "-5.9%", "conc1": "-3.1%"}.get(spec)
    probe("B", spec, gbs, src, cores=1, tag="1core.", role="calibration" if chose else "validation", note=CHOSE % chose if chose else "")
probe("B", "wblock", 5.860, "pool", cores=1, tag="1core.", role="calibration",
      note="fixed memory.write_accept_ns")
for spec, gbs in (("block@1~0,64", 2.918), ("block@1~8,0", 1.980), ("block@1~0,0", 2.091), ("block~0,64", 4.968),
                  ("block~8,0", 1.989), ("block~0,0", 3.371), ("block@1~8,32", 5.057), ("block@1~16,128", 5.369)):
    probe("B", spec, gbs, "pool", cores=1, tag="1core.", note="hint distances near,far in lines (0: no hint)")

# ---- the card, Turbo on, ECC on (state B) and Turbo off, ECC off (state C) ----------------------------
MAP = {  # case: (state B, state C)
    "block": (203.489, 199.613), "block@60": (197.717, 194.230), "block@16": (79.997, 76.045), "block@8": (42.035, 39.974),
    "conc1@2": (7.009, 6.458), "conc1@4": (13.502, 12.206), "conc1@8": (15.443, 17.125), "conc1@16": (13.504, 16.058),
    "conc1@32": (13.469, 16.518), "conc1@60": (13.190, 16.592), "conc1@120": (11.474, 13.574),
    "conc2@16": (30.061, 33.299), "conc2x@16": (31.009, 33.825), "conc4@32": (60.119, 66.624),
    "conc8@60": (128.192, 138.139), "conc8@120": (116.749, 133.971), "comb@60": (200.221, 185.990), "comb": (217.298, 206.376),
    "wblock@60": (171.980, 175.885), "wconc1@4": (13.084, 13.927), "wconc1@8": (12.658, 15.039), "wconc1@16": (11.592, 14.807),
    "wconc2@16": (25.333, 29.963), "wcomb@60": (171.804, 177.764),
}
CAL = {("B", "conc1@8"): "fixed memory.channel_read_service_ns (ECC on)", ("B", "wconc1@8"): "fixed memory.channel_write_service_ns (ECC on)",
       ("C", "conc1@8"): "fixed memory.channel_read_service_ns (ECC off)", ("C", "wconc1@8"): "fixed memory.channel_write_service_ns (ECC off)",
       ("B", "comb"): "fixed td.entries and td.lookup_cycles (with the 48-core row and the shuffled-map row)"}
MANY = "many readers on one channel: with ECC on the card loses about 13% from 16 readers up, which the model does not have"
for spec, (b, c) in MAP.items():
    for state, gbs in (("B", b), ("C", c)):
        note = CAL.get((state, spec), "")
        if spec in ("conc1@16", "conc1@32", "conc1@60", "conc1@120", "wconc1@16") and not note:
            note = MANY if state == "B" or spec.endswith("@120") else ""
        probe(state, spec, gbs, "map", role="calibration" if (state, spec) in CAL else "validation", note=note)
for spec, gbs in (("grp0", 222.202), ("grp8", 222.521), ("wblock@15", 73.381), ("wblock@30", 126.287), ("wblock@45", 153.046),
                  ("rhalf@60", 134.658), ("whalf@60", 126.132), ("rset@60", 91.623), ("wset@60", 86.246)):
    probe("B", spec, gbs, "affine")
for spec, gbs, rd, wr in (("rwmix@60", 165.787, 59.39, 106.32), ("rwseg@60", 172.620, 87.26, 85.38), ("rwsegx@60", 173.363, 87.42, 85.95)):
    probe("B", spec, gbs, "affine", parts=dict(read=rd, write=wr))
for spec, gbs in (("block", 184.113), ("comb", 205.666), ("grp0", 206.160)):
    probe("B", spec, gbs, "affine", cores=48, role="calibration" if spec == "comb" else "validation",
          note="fixed td.entries and td.lookup_cycles (with the 60-core row and the shuffled-map row)" if spec == "comb" else "")
probe("C", "grp0", 209.598, "fixed")
for spec, gbs in (("block", 183.264), ("comb", 194.243), ("grp0", 194.750)):
    probe("C", spec, gbs, "fixed", cores=48)
for spec, gbs in (("block", 194.966), ("comb", 201.223)):
    probe("C", spec, gbs, "fixed", cores=56)
# ---- the probe's wrong-map controls: the same class cases with a map that is not the card's ----------
SHUFFLE = "every 62-line run on a channel of its own at random: the channels are loaded unevenly from moment to moment"
PHASE = "run boundaries 31 lines off the channel boundaries: every run is half on one channel, half on the next"
for state, rows in (("B", ((60, "comb", 193.60), (60, "grp0", 193.43), (48, "comb", 174.85), (48, "grp0", 174.52))),
                    ("C", ((60, "comb", 194.27), (60, "grp0", 194.16), (48, "comb", 173.51), (48, "grp0", 173.71)))):
    for cores, spec, gbs in rows:
        cal = (state, cores, spec) == ("B", 60, "comb")
        probe(state, spec, gbs, "wrongmap", cores=cores, tag="shuffle." + ("c48." if cores == 48 else ""), shuffle=True,
              role="calibration" if cal else "validation",
              note="fixed td.entries and td.lookup_cycles (with the two right-map rows); " + SHUFFLE if cal else SHUFFLE)
for state, rows in (("B", (("comb", 208.43), ("grp0", 214.74))), ("C", (("comb", 201.99), ("grp0", 206.06)))):
    for spec, gbs in rows:
        probe(state, spec, gbs, "wrongmap", tag="phase31.", note=PHASE, phase=31)

# ---- Turbo on, ECC off (state D) -------------------------------------------------------------------
probe("D", "block", 205.0, "s18-115", note="204.8 and 205.2 GB/s around the grouped arm; transparent huge pages")
probe("D", "qgrp0", 211.6, "s18-115", note="the probe's queue-claimed grouped case; the twin runs the same classes without the claim")

# ---- pointer chase beside the workers (state B; 59 worker cores, chase on core 59) ------------------
def chase(cid, spec, ns, gbs=None, role="validation", note="", core=59, classes=None, state="B"):
    case("%s.chase.%s" % (state, cid), state, "chase", ns, "ns", "latency", role, note, spec=spec, cores=59,
         chase_core=core, chase_classes=classes, also=dict(gbs=gbs) if gbs else None)


# The ring geometry (ring.positions, ring.controller_stops, ring.hop_cycles) is the least-squares fit to the
# sixteen idle latencies on channels 0 to 7 from cores 59 and 29: all sixteen are calibration rows. A fit
# without core 29's controllers 2, 3, 5 and 6 gives the same stops and predicts those four within 1.1%
# (tests/test_v05_card.py, TestLatencyEvidence). The rows on channels 8 to 15 are the second channel of
# each controller: the same ring path as a fitted row, so they test that the two channels of a controller
# answer alike (the measured channel map), not the geometry.
LEFT_OUT = "in the fit of the ring geometry; a fit without this row and three others gives the same stops and predicts it within 1.1%"
chase("idle.all", "idle", 280.09, role="calibration", note="with the per-controller rows below: fixed the ring stops and latency.memory at Turbo on")
for k, ns in enumerate((256.39, 288.95, 290.10, 280.14, 284.53, 267.76, 271.89, 261.81)):
    chase("idle.c%d" % k, "idle", ns, role="calibration", classes=[k], note="fixed the ring stop of controller %d" % k)
for k, ns in enumerate((255.86, 289.88, 290.55, 280.22, 284.71, 267.82, 271.83, 262.25), 8):
    chase("idle.c%d" % k, "idle", ns, classes=[k], note="the other channel of controller %d: the same ring path as its calibration row" % (k - 8))
for k, ns in enumerate((295.94, 252.68, 258.16, 260.48, 263.18, 277.47, 279.89, 282.58, 295.19, 252.17, 257.81, 260.13, 263.00, 277.48, 279.97, 282.77)):
    if k < 8:
        chase("idle.core29.c%d" % k, "idle", ns, role="calibration", classes=[k], core=29,
              note="fixed the ring geometry (second chase core)" if k in (0, 1, 4, 7) else LEFT_OUT)
    else:
        chase("idle.core29.c%d" % k, "idle", ns, classes=[k], core=29,
              note="second chase core, the other channel of controller %d: the same ring path as its calibration row" % (k - 8))
chase("block", "block", 455.42, gbs=201.578)
chase("comb", "comb", 419.07, gbs=216.823)
chase("conc1@16.c0", "conc1@16", 1394.4, gbs=13.512, classes=[0], note="chase on the channel 16 cores are reading")
chase("conc1@16.c1", "conc1@16", 289.52, gbs=13.550, classes=[1], note="chase on the next channel: other controller")
chase("conc1@16.c8", "conc1@16", 256.61, gbs=13.557, classes=[8], note="chase on the other channel of the loaded controller")
chase("wblock@59", "wblock@59", 966.32, gbs=172.255, note="read latency beside 59 writing cores")

# ---- S18-135 power demo (state D; 240 workers, four per core) --------------------------------------
case("D.demo.memory", "D", "demo", 176.0, "GB/s", "s18-135", note="176.394 and 175.557 GB/s on the two cards; plain loads, no software hints", arm="memory")
case("D.demo.fma", "D", "demo", 2397.4, "GFLOP/s", "s18-135", note="single precision fused multiply-add, no memory traffic", arm="fma")
case("D.demo.mixed", "D", "demo", 174.3, "GB/s", "s18-135", note="174.460 and 174.203 GB/s with 1395.7 and 1393.6 GFLOP/s; 16 arithmetic batches per 64 KiB read",
     arm="mixed", also=dict(gflops=1394.6))


# ---- what the report says beside the tables ----------------------------------------------------------
NOT_REPRODUCED = [
    "### Measurements on file that were not compared",
    "",
    "- **Turbo off, ECC on, 4 KiB pages (the card's state until 2026-11-19)**: the first S15-68 table (188.24 GB/s with 60 cores and "
    "two threads each, and its curve from 1 to 60 cores) and the S11-06/S11-09 rows (read 186.14 GB/s, no-read stores 169.74 GB/s). "
    "The channel service time of that state was not measured and those loops are not rebuilt here.",
    "- **183 GB/s in the inference kernels** (S18-103, quoted in the S18-115 note): the kernels' memory traffic is not a rebuilt program. "
    "The nearest rebuilt case is the power demo's memory arm (plain loads, four threads per core), which is outside the scope.",
    "- **Queue-claimed probe cases** (qcomb, qgrp): the probe hands out runs through a shared counter with a locked add per run. The twin "
    "runs the same channels without the claim; D.qgrp0 is such a row.",
    "- **One thread of no-read stores at 10.0 ns per line** (S8-01 C1: 12.43 ticks at 1.238 GHz, Turbo off, 4 KiB pages, the stored values "
    "held in registers, 16 MiB written again every round; 10.1 ns per line for the core with four threads) against 11.4 ns in the probe's "
    "one-thread row and 10.9 ns in its two-thread row: the probe is 13% and 8% slower, not reconciled (LEAD-REQUEST.md request 9).",
    "- **A line fetched from another core's cache**: 190.6 to 195.0 ns (S8-10 C11) and about 275 ns in the literature (R08). No program that "
    "moves lines between cores was rebuilt; shared lines have no validated scope.",
    "- **One core at 5.19 GB/s** (S16-102): another program in a card state that was not recorded; the probe's one-core rows are used instead.",
    "",
    "Never measured: a read latency from a core other than 29 and 59. The ring geometry is a fit to the sixteen core-to-controller "
    "paths of those two cores, so the engine calls a latency from any other core an estimate (LEAD-REQUEST.md request 4).",
]


def notes(rows):
    """Text for the report: what the card's rows show that the model does not have."""
    by = {r["id"]: r for r in rows}

    def per_line(cid, cores, entries):
        r = by.get(cid)
        if not r or "twin" not in r.get("ring", {}):
            return None
        return entries * 64.0 / (r["measured"] / cores), entries * 64.0 / (r["ring"]["twin"] / cores)

    table = []
    reads = [("1", "B.1core.block@1", 1), ("8", "B.block@8", 8), ("16", "B.block@16", 16), ("30", "B.rhalf@60", 30), ("60", "B.block@60", 60)]
    stores = [("1", "B.1core.wblock@1", 1), ("15", "B.wblock@15", 15), ("30", "B.wblock@30", 30), ("45", "B.wblock@45", 45), ("60", "B.wblock@60", 60)]
    for kind, entries, series in (("reads", 24, reads), ("no-read stores", 12, stores)):
        base = per_line(series[0][1], 1, entries)
        for label, cid, cores in series:
            v = per_line(cid, cores, entries)
            if v and base:
                table.append("| %s | %s | %.0f ns | %+.0f ns | %.0f ns | %+.0f ns |" % (kind, label, v[0], v[0] - base[0], v[1], v[1] - base[1]))
    out = ["## What the card shows that the model does not have",
           "",
           "### The time of a line grows with the number of cores that walk the buffer",
           "",
           "A core that reads or stores its own contiguous range keeps a fixed number of lines on their way (24 read requests, 12 "
           "write-out entries), so its rate gives the time one line takes: entries x 64 bytes / rate. State B, one thread per core:",
           "",
           "| walk | cores | card: time of a line | above one core | twin: time of a line | above one core |",
           "|---|---|---|---|---|---|"] + table + [
           "",
           "On the card the time grows with every core added, by nearly the same amount for reads and for stores (the probe spreads the "
           "cores of such a case evenly over the card; neighbouring cores were not measured: LEAD-REQUEST.md request 1). In the twin "
           "the cores of such a walk settle one channel run apart within a few channel periods, no channel then serves more than two of "
           "them, and the time of a line stays near the one-core value until the card-wide limit is reached. That is why the twin reads "
           "high on sequential walks between 16 and 59 cores and on every multi-core store walk.",
           "",
           "A closed queueing network of 16 channels, each serving the cores on it at the smaller of their demand and its capacity, with "
           "the cores spread over the channels as chance has it (product form), uses only the measured one-core rate and one-channel "
           "capacity and lands within 7% of the card on the read walks (8, 16, 30 and 60 cores, states B and C) and within 10% on the "
           "store walks (15 to 60 cores). So the card's walks behave as if the channels were occupied at random. What keeps the card's "
           "cores from settling as the twin's do is not known: a fixed or a scattered physical page order, the order of service at a "
           "channel, jitter of the service time and in-order release of a core's request window were each tried in a separate queueing "
           "study and none of them prevents the settling. LEAD-REQUEST.md requests 1 and 5 measure it on the card.",
           "",
           "### The card-wide read limit follows the core clock",
           "",
           "With two threads per core, class walks over all 60 cores read 2.55 to 2.65 lines per core cycle in state B (1.333 GHz) and in "
           "state C (1.238 GHz), 2.41 to 2.46 with 48 cores, although the channels could deliver about 15% more. The model reproduces the "
           "limit with a bound on the transactions each tag directory has in hand (td.entries, td.lookup_cycles); that the directories are "
           "the cause is not established. From 48 to 60 cores the card gains 5.6% and the twin 1.1%.",
           "",
           "### Sixty cores of no-read stores reach the same rate whatever the channels can take",
           "",
           "Sequential and class walks, ECC on and off: 171.8 to 177.8 GB/s in all four cases, although one channel takes 12.66 GB/s with "
           "ECC on and 15.04 with ECC off. The model has no card-wide store limit of that kind.",
           "",
           "### A channel delivers less when more than eight cores read it",
           "",
           "ECC on: 15.44 GB/s with 8 readers, 13.50 with 16, 13.47 with 32, 13.19 with 60, and 11.47 with 120 threads on 60 cores. ECC off: "
           "17.13, 16.06, 16.52, 16.59 and 13.57. The model's channel takes one line per service time however many cores wait."]
    return out


# ---------------------------------------------------------------------------------------------------
EXTRA_OVERLAYS = []     # --overlay: what-if runs and calibration scans


def profile_for(state):
    overlays = [resource_path("profiles", "ring-7120.json")] + [resource_path("profiles", o + ".json") for o in STATES[state]["overlays"]]
    return load_profile("card-7120-measured", overlays + EXTRA_OVERLAYS)


def _lines(c, threads, cores, clock):
    """Lines per worker. The measured rate only sets the length of the run: about 150,000 core cycles for
    a many-core case and 400,000 for eight cores or fewer (cheap, and a block walk should pass every
    channel several times), between 4 channel runs and 16 channel periods. With mirror cores the run is
    at least 16 channel runs (992 lines), twice the longest lag a mirror starts with."""
    gbs = c["measured"] if c["unit"] == "GB/s" else (c.get("also") or {}).get("gbs") or 60.0
    if c["role"] == "prediction":       # no measured rate to size the run by
        gbs = min(200.0, 4.0 * cores)
    cycles = 400000 if cores <= 8 else 150000
    least = 4 * cc.RUN if cores <= 8 else 16 * cc.RUN
    return int(max(least, min(16 * cc.PERIOD, gbs * 1e9 / 64 / clock * cycles / max(1, threads))))


def _chase_lines(classes, count, rnd):
    """Random lines of the given channel classes, far from every worker."""
    out = []
    while len(out) < count:
        run = (1 << 26) + rnd.randrange(0, 1 << 20)
        if classes is None or run % cc.CHANNELS in classes:
            out.append(run * cc.RUN + rnd.randrange(0, cc.RUN))
    return out


def _demo(c, mode, lines):
    """The power demo: 240 workers, four on each of 60 cores, each on its own 1 MiB stripe.

    The demo's progress counters are locked adds, one per 64 KiB read and one per 32,768 floating-point
    operations. The twin has no measured cost for a locked instruction and does not simulate one at
    --scale unit|ring, so the counters are plain adds here (less than 0.5% of the work either way).

    In the mixed arm a worker reads 64 KiB and then computes 16 batches, again and again. The demo runs
    for seconds, so its 240 workers are at every point of that round at any moment; workers that all
    began a round together would read together and compute together, which no long run does. Each worker
    therefore starts part of the way through a round: half of them inside a read, half inside the
    arithmetic, at a point drawn evenly."""
    arm = c["arm"]
    masters = list(range(60)) if mode == "full" else [0, 7, 15, 22, 30, 37, 45, 52]
    b = cc.Builder(c["id"], page_bytes=STATES[c["state"]]["page"])
    stripe = (1 << 20) // 64
    fma = "".join("    vfmadd231ps %%zmm0, %%zmm0, %%zmm%d\n" % r for r in range(1, 9)) * 4
    chunks = max(1, lines // 1024) if arm != "fma" else 0
    batches = {"memory": 0, "fma": 4, "mixed": 16}[arm]
    rnd = random.Random(5)
    lead_flops = 0
    for core in masters:
        for ctx in range(4):
            worker = ctx * 60 + core
            start = cl.BUFFER_OFFSET + worker * stripe
            first = rnd.randrange(0, 16) * 1024 if arm != "fma" else 0     # where in its stripe the worker is
            text, lead_lines, lead_batches = [], 0, 0
            if arm == "mixed":      # the rest of the round the worker is in
                if rnd.random() < 0.5:
                    lead_lines = 8 * rnd.randrange(1, 128)
                    text += ["    leaq %d(%%r14), %%rsi" % (lead_lines * 64), ".Lleadread:"]
                    text += ["    vmovaps %s(%%r14), %%zmm0" % (str(off) if off else "") for off in range(0, 512, 64)]
                    text += ["    addq $512, %r14", "    cmpq %rsi, %r14", "    jne .Lleadread",
                             "    cmpq %r15, %r14", "    jb .Lleadkeep", "    movq %r13, %r14", ".Lleadkeep:"]
                    lead_batches = batches
                else:
                    lead_batches = rnd.randrange(1, batches + 1)
                text += ["    movl $%d, %%r11d" % lead_batches, ".Lleadbatch:", "    movl $32, %ecx", "    vmovaps (%r10), %zmm0"]
                text += ["    vmovaps %%zmm0, %%zmm%d" % r for r in range(1, 9)]
                text += [".Lleadfma:"] + fma.rstrip("\n").split("\n") + ["    decl %ecx", "    jnz .Lleadfma",
                         "    addq $32768, 8(%rbx)", "    decl %r11d", "    jnz .Lleadbatch"]
                lead_flops += lead_batches * 1024 * 32
            text += ["    movq $%d, %%r12" % max(1, chunks), ".Lround:"]
            if arm != "fma":
                text += ["    movq %r14, %rdi", "    leaq 65536(%rdi), %rsi", ".Lread:"]
                text += ["    vmovaps %s(%%rdi), %%zmm0" % (str(off) if off else "") for off in range(0, 512, 64)]
                text += ["    addq $512, %rdi", "    cmpq %rsi, %rdi", "    jne .Lread",
                         "    addq $65536, %r14", "    cmpq %r15, %r14", "    jb .Lkeep", "    movq %r13, %r14", ".Lkeep:",
                         "    addq $65536, (%rbx)"]
            if batches:
                text += ["    movl $%d, %%r11d" % batches, ".Lbatch:", "    movl $32, %ecx", "    vmovaps (%r10), %zmm0"]
                text += ["    vmovaps %%zmm0, %%zmm%d" % r for r in range(1, 9)]
                text += [".Lfma:"] + fma.rstrip("\n").split("\n") + ["    decl %ecx", "    jnz .Lfma",
                         "    addq $32768, 8(%rbx)", "    decl %r11d", "    jnz .Lbatch"]
            text += ["    decq %r12", "    jnz .Lround"]
            base = cc.SCRATCH + len(b.streams) * cc.SCRATCH_STEP
            data = cc.DATA + start * 64
            b.thread(core, ctx, "\n".join(text) + "\n",
                     registers={"r13": data, "r14": data + (first + (1024 - lead_lines if lead_lines else 0)) * 64,     # a lead read ends its 64 KiB chunk
                                "r15": data + stripe * 64, "rbx": base + 0x9000, "r10": base + 0xA000},
                     memory=[{"addr": base + 0xA000, "f32": [1.0] * 16}], lines=chunks * 1024 + lead_lines)
    scenario = {"detailed_cores_limit": 60, "background": {"enabled": False}}
    if mode != "full" and arm != "fma":
        mirrors, k = [], 0
        for core in range(60):
            if core not in masters:
                m = masters[k % len(masters)]
                k += 1
                mirrors.append({"core": core, "of": m, "offset_bytes": (core - m) * stripe * 64})
        scenario["background"] = {"enabled": True, "mirrors": mirrors}
    flops_per_round = batches * 1024 * 32
    return b, scenario, "ring", dict(flops=flops_per_round * max(1, chunks) * 4 * len(masters) + lead_flops, cores=len(masters))


def run_case(c, mode, seed=1, lines=None):
    prof = profile_for(c["state"])
    clock = prof.get("card.clock_hz")
    page = c.get("page_bytes") or STATES[c["state"]]["page"]
    t0 = time.time()
    out = dict(id=c["id"], mode=mode, state=c["state"], measured=c["measured"], unit=c["unit"], role=c["role"], engine=ENGINE_VERSION)
    record, info = False, {}
    if c["kind"] == "demo":
        b, scenario, scale, info = _demo(c, mode, lines or 2048)
    else:
        excluded = (c["chase_core"],) if c["kind"] == "chase" else ()
        args = dict(ncores=c["cores"], siblings=c.get("siblings", 2), granted=c.get("granted", cl.GRANTED), excluded=excluded,
                    buffer_lines=cl.BUFFER_LINES // 4 if c["cores"] == 1 else cl.BUFFER_LINES,   # 512 MiB on one core
                    phase=c.get("phase", 0), shuffle=c.get("shuffle", False))
        ws = cl.layout(c["spec"], **args) if c["spec"] != "idle" else []
        n = lines or _lines(c, len(ws), len({w["core"] for w in ws}), clock)
        extra = None
        if c["kind"] == "chase":
            loads = 200 if c["spec"] == "idle" else 260
            chain = _chase_lines(c["chase_classes"], loads, random.Random(seed + 11))
            extra = lambda b, by_core: b.chase(c["chase_core"], 0, chain)   # noqa: E731
            record = {c["chase_core"]}
        if c["spec"] == "idle":
            b = cc.Builder(c["id"], page_bytes=page)
            extra(b, {})
            scenario, scale = {"detailed_cores_limit": 60, "background": {"enabled": False}}, "unit"
        else:
            b, scenario, scale = cl.build(c["spec"], lines=n, mode=mode, detailed=7 if c["kind"] == "chase" else 8,
                                          seed=seed, page_bytes=page, layout_args=args, extra=extra)
        out["lines_per_worker"] = n
    kernel = b.kernel(scenario)
    interp, steps, check = functional.run_functional(kernel)
    if c["kind"] == "demo" and c["arm"] == "fma" :
        # no memory traffic: one core in the core model, times the cores
        sub = {s.context: interp.traces[s.context] for s in kernel.streams if s.core == 0}
        sim = timing.CoreSim(kernel, prof, sub)
        res = sim.run()
        flops = info["flops"] / info["cores"]
        value = flops / res["issue_span_cycles"] * clock * 60 / 1e9
        out.update(twin=value, detail=dict(core_cycles=res["issue_span_cycles"], flops_per_core=flops, scale="core x 60"))
    else:
        # the probe reports the bytes of its buffer that its workers read or stored: count those lines,
        # not the stack and run-list lines a short run also moves
        seen = []
        def on_line(now, core, address, operation, background):
            if address >= cc.DATA:
                seen.append((now, operation != "read"))
        pred, assumptions, secs, log = multicore.simulate(kernel, prof, interp.traces, scale, None, None,
                                                          record_issue=record, on_line=on_line)
        ss = pred["steady_state"]
        lo, hi = ss["from_cycle"], ss["to_cycle"]
        to_gbs = 64 * clock / 1e9 / max(1, hi - lo)
        read_gbs = sum(1 for t, w in seen if lo <= t < hi and not w) * to_gbs
        write_gbs = sum(1 for t, w in seen if lo <= t < hi and w) * to_gbs
        buffer_gbs = read_gbs + write_gbs
        out["detail"] = dict(scale=scale, detailed_cores=len(pred["cores"]), mirror_cores=pred["background"]["cores"],
                             buffer_gbs=buffer_gbs, read_gbs=read_gbs, write_gbs=write_gbs,
                             card_gbs=ss["card_gbs"], detailed_gbs=ss["detailed_gbs"], mean_fill_ns=ss.get("mean_fill_ns"),
                             window=[lo, hi], backlog_peak=pred["background"]["backlog_peak"],
                             result_class=pred["result_class"])
        if c["kind"] == "chase":
            lo, hi = (ss["from_cycle"], ss["to_cycle"]) if c["spec"] != "idle" else (0, 1 << 62)
            at = sorted(e["cycle"] for e in log if e["core"] == c["chase_core"] and lo <= e["cycle"] <= hi)
            gaps = [b - a for a, b in zip(at, at[1:])]
            out["twin"] = statistics.mean(gaps) / clock * 1e9 if gaps else None
            out["detail"]["chase_loads"] = len(gaps)
            if gaps:        # the spread of the single loads: one value for a quiet card, two groups beside a loaded channel
                srt = sorted(gaps)
                out["detail"]["chase_ns"] = {"p%d" % q: round(srt[min(len(srt) - 1, len(srt) * q // 100)] / clock * 1e9, 1) for q in (10, 50, 90)}
            if c.get("also"):
                out["also"] = dict(measured_gbs=c["also"]["gbs"], twin_gbs=buffer_gbs)
            elif c["role"] == "prediction":
                out["also"] = dict(twin_gbs=buffer_gbs)
        elif c["kind"] == "demo" and c["arm"] == "mixed":
            out["twin"] = buffer_gbs
            done = [(p["core"], p["issue_span_cycles"]) for p in pred["cores"]]
            span = statistics.mean(s for _, s in done)
            gf = info["flops"] / info["cores"] / span * clock * 60 / 1e9
            out["also"] = dict(measured_gflops=c["also"]["gflops"], twin_gflops=gf)
        else:
            out["twin"] = buffer_gbs
            if c.get("parts"):
                out["detail"]["measured_parts"] = c["parts"]
    if out.get("twin") is not None and c["measured"] is not None:
        out["error_percent"] = 100.0 * (out["twin"] - c["measured"]) / c["measured"]
    out["seconds"] = round(time.time() - t0, 1)
    return out


def _case_task(task):
    """One measured case in one process: run it, write its result file, return the line to print."""
    c, m, seed, lines, path, overlays = task
    EXTRA_OVERLAYS[:] = overlays
    try:
        res = run_case(c, m, seed=seed, lines=lines)
    except Exception as e:      # a case that cannot run is reported, not hidden
        res = dict(id=c["id"], mode=m, state=c["state"], measured=c["measured"], unit=c["unit"], role=c["role"],
                   error="%s: %s" % (type(e).__name__, e))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    return "%-28s %-5s measured %9.3f twin %s  %s  (%ss)" % (
        c["id"], m, c["measured"], "%9.3f" % res["twin"] if res.get("twin") is not None else "    -    ",
        "%+6.1f%%" % res["error_percent"] if "error_percent" in res else res.get("error", ""), res.get("seconds", ""))


def _predict_task(task):
    """One case nobody measured, in one process: (result or None, the line to print)."""
    c, mode, seed, lines, state, chase_core, overlays = task
    EXTRA_OVERLAYS[:] = overlays
    tag = c["id"]
    try:
        res = run_case(c, mode, seed=seed, lines=lines)
    except Exception as e:      # a case that cannot run is reported, not hidden
        return None, "%-34s cannot run: %s: %s" % (tag, type(e).__name__, e)
    rc = res["detail"]["result_class"]
    also = " workers %.1f GB/s" % res["also"]["twin_gbs"] if res.get("also") and c["spec"] != "idle" else ""
    if c["kind"] == "chase":        # a latency is held to the latency scope: its states and the cores it was measured from
        rc = multicore.latency_class(multicore.validation_block(profile_for(state)), rc, core=chase_core)
        res["detail"]["latency_class"] = rc
    if res["detail"].get("chase_ns"):
        also += " (single loads p10 %(p10)s p50 %(p50)s p90 %(p90)s ns)" % res["detail"]["chase_ns"]
    return res, "%-34s twin %9.3f %s%s  %s%s  (%ss)" % (
        tag, res["twin"], c["unit"], also, rc["class"],
        " within %s%%" % rc["tolerance_percent"] if rc["class"] == "calibrated_forecast" else "", res["seconds"])


def predict(args):
    """The twin's figure for probe cases nobody has measured yet."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        if args.clock_hz:
            path = os.path.join(tmp, "clock.json")
            with open(path, "w") as f:
                json.dump({"schema": "knc-twin.profile/1", "id": "clock", "version": "1", "kind": "overlay", "description": "core clock given on the command line",
                           "parameters": {"card.clock_hz": {"value": args.clock_hz, "unit": "Hz", "status": "assumed", "source": "--clock-hz"}}}, f)
            EXTRA_OVERLAYS.append(path)
        if args.out:
            os.makedirs(args.out, exist_ok=True)
        tasks = []
        for name in args.predict:
            tag = "%s.%s%s%s%s%s%s%s" % (args.state, "c%d." % args.cores if args.cores != 60 else "", "s%d." % args.siblings if args.siblings != 2 else "",
                                         "g%d." % args.granted if args.granted != cl.GRANTED else "", "small." if args.page_bytes == 4096 else "",
                                         "shuffle." if args.shuffle_map else "",
                                         "chase%d." % args.chase_core if args.chase_core is not None else "", name)
            spec, classes = name, None
            if "/" in name:             # the probe's chase cases: LOAD/all or LOAD/cK (the channel class the chase reads)
                spec, target = name.split("/")
                classes = None if target == "all" else [int(target[1:])]
                if args.chase_core is None:
                    print("%-34s cannot run: a case with /TARGET needs --chase-core" % tag)
                    continue
            c = dict(id=tag, state=args.state, kind="chase" if args.chase_core is not None else "probe", measured=None,
                     unit="ns" if args.chase_core is not None else "GB/s", role="prediction", spec=spec, cores=args.cores,
                     siblings=args.siblings, chase_core=args.chase_core, chase_classes=classes, source="prediction", note="",
                     granted=args.granted, page_bytes=args.page_bytes, shuffle=args.shuffle_map)
            tasks.append((c, args.mode if args.mode != "both" else "ring", args.seed, args.lines, args.state, args.chase_core, list(EXTRA_OVERLAYS)))
        # the cases are independent simulations: several of them run on several host processors
        for task, (res, line) in zip(tasks, jobs.run(_predict_task, tasks, args.jobs)):
            print(line)
            sys.stdout.flush()
            if args.out and res is not None:
                with open(os.path.join(args.out, "%s.json" % re.sub(r"[^A-Za-z0-9_.-]", "_", task[0]["id"])), "w", encoding="utf-8") as f:
                    json.dump(res, f, indent=1)
    return 0


def active_cores(c):
    """Cores of a case that do any work."""
    if c["kind"] == "demo":
        return 60
    if c["spec"] == "idle":
        return 1
    chase = c["kind"] == "chase"
    return len({w["core"] for w in cl.layout(c["spec"], ncores=c["cores"], excluded=(c["chase_core"],) if chase else ())}) + (1 if chase else 0)


# the rows the record repeats with every active core in detail (--mode check): reads and no-read stores,
# 16 to 60 cores, block and same-channel placement
MIRROR_CHECK = ("B.block@16", "B.conc2@16", "B.conc4@32", "B.wconc2@16", "B.wblock@30", "B.rhalf@60")


def modes_for(c, mode):
    if mode == "check":
        return ["full"] if c["id"] in MIRROR_CHECK else []
    if c["kind"] == "demo" and c["arm"] == "fma":
        return ["ring"]
    small = c["kind"] != "demo" and (c["spec"] == "idle" or len({w["core"] for w in cl.layout(c["spec"], ncores=c["cores"], excluded=(c.get("chase_core"),) if c["kind"] == "chase" else ())}) <= (7 if c["kind"] == "chase" else 8))
    if small:
        return ["ring"]         # eight cores or fewer: every core is detailed anyway
    return ["ring", "full"] if mode == "both" else [mode]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="directory for one result file per case and mode")
    ap.add_argument("--only", default=None, help="regex on case ids")
    ap.add_argument("--mode", default="ring", choices=("ring", "check", "full", "both"),
                    help="check: the six rows of the record with every active core in detail; full: every row with more than eight cores that way")
    ap.add_argument("--shard", default=None, help="K/N: run the K-th of N parts of the selected cases")
    ap.add_argument("--lines", type=int, default=None, help="lines per worker (default: sized per case)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--report", help="print the table from the results in this directory")
    ap.add_argument("--write-doc", action="store_true", help="with --report: rewrite references/card-validation.md and .json")
    ap.add_argument("--redo", action="store_true", help="run cases whose result file already exists")
    ap.add_argument("--overlay", action="append", default=[], help="extra profile overlay applied last (what-if runs; not for the validation table)")
    ap.add_argument("--predict", nargs="+", metavar="CASE", help="probe cases without a measurement: print the twin's figure for each")
    ap.add_argument("--state", default="D", choices=sorted(STATES), help="with --predict: the card state (default D)")
    ap.add_argument("--cores", type=int, default=60, help="with --predict: the probe's --cores")
    ap.add_argument("--siblings", type=int, default=2, help="with --predict: the probe's --siblings (threads per core)")
    ap.add_argument("--chase-core", type=int, default=None, help="with --predict: add the pointer chase on this core and print its latency")
    ap.add_argument("--clock-hz", type=float, default=None, help="with --predict: core clock, when it is not the state's")
    ap.add_argument("--granted", type=int, default=cl.GRANTED, help="with --predict: the job was granted cores 0..N-1 (default %d)" % cl.GRANTED)
    ap.add_argument("--page-bytes", type=int, default=None, choices=(4096, 2097152), help="with --predict: page size, when it is not the state's")
    ap.add_argument("--shuffle-map", action="store_true", help="with --predict: the probe's wrong-map control")
    ap.add_argument("--jobs", default=None, help="worker processes for independent cases: a number, 'auto' (the host's processors, at most %d; "
                    "the default) or 'max'; KNC_TWIN_JOBS sets the default. The results do not depend on it" % jobs.AUTO_LIMIT)
    args = ap.parse_args(argv)
    EXTRA_OVERLAYS.extend(args.overlay)
    if args.predict:
        return predict(args)
    if args.report:
        import card_report
        return card_report.report(args.report, CASES, STATES, args.write_doc, layout_cores=active_cores,
                                  extra=lambda rows: dict(notes=["\n".join(notes(rows))], not_reproduced=NOT_REPRODUCED))
    todo = [(c, m) for c in CASES if not args.only or re.search(args.only, c["id"]) for m in modes_for(c, args.mode)]
    if args.list:
        for c, m in todo:
            print("%-28s %-5s %-11s %10.3f %s" % (c["id"], m, c["role"], c["measured"], c["unit"]))
        return 0
    if not args.out:
        ap.error("--out is required")
    os.makedirs(args.out, exist_ok=True)
    if args.shard:
        k, n = [int(x) for x in args.shard.split("/")]
        todo = [t for i, t in enumerate(todo) if i % n == k - 1]
    tasks, first = [], []
    for c, m in todo:
        path = os.path.join(args.out, "%s.%s.json" % (re.sub(r"[^A-Za-z0-9_.-]", "_", c["id"]), m))
        if os.path.exists(path) and not args.redo:
            continue
        tasks.append((c, m, args.seed, args.lines, path, list(EXTRA_OVERLAYS)))
        first.append(1 if c["kind"] == "demo" or m == "full" else 0)       # the longest runs: start them first
    # the cases are independent simulations: several of them run on several host processors
    for line in jobs.run(_case_task, tasks, args.jobs, priority=first):
        print(line)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
