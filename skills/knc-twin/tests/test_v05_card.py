"""Tests for the 0.5.0 card-scale work (CHANGELOG.md): the load-after-store rule (K18), the fabric
rules added with the measured ring profile, mirror cores, and the builder that reproduces the
S15-68 bandwidth probe.

Model tests on small kernels. They are not hardware validation: the comparison with the card is
scripts/validate_card.py and references/card-validation.md.
"""
import contextlib
import io
import json
import os
import tempfile
import unittest

import helpers
from helpers import kernel, profile, simulate

from knc_model import cardcases as cc, cardlayout as cl, functional, multicore
from knc_model.errors import InvalidInput
from knc_model.profile import load_profile
from knc_model.util import resource_path

RING = resource_path("profiles", "ring-7120.json")
TURBO = resource_path("profiles", "state-turbo-on.json")
ECC_OFF = resource_path("profiles", "state-ecc-off.json")


def overlay(tmp, **params):
    """A profile overlay file with the given parameter values."""
    path = os.path.join(tmp, "overlay-%d.json" % len(os.listdir(tmp)))
    body = {"schema": "knc-twin.profile/1", "id": "test-overlay", "version": "1", "kind": "overlay",
            "description": "test", "parameters": {k: {"value": v, "unit": "test", "status": "synthetic", "source": "test"}
                                                  for k, v in params.items()}}
    with open(path, "w") as f:
        json.dump(body, f)
    return path


class TestLoadAfterStoreInterlock(unittest.TestCase):
    """K18: after a scalar store the wait of a load applies when the load reads a line the thread has
    just stored to. 0.4.0 applied it to every load, which made a loop that spills to one line and
    reads another (the S15-68 probe's bookkeeping) about 9 to 18% slow at one core. The rule for
    stores from vector registers is in test_v05_fixes.TestLoadAfterStore."""

    def gap(self, load_base, overlays=None):
        k = kernel([
            {"id": "s", "op": "mov", "ops": [{"base": "rdi", "disp": 0}, "rax"]},
            {"id": "l", "op": "mov", "ops": ["rbx", {"base": "rsi", "disp": 0}]},
        ], init={"registers": {"rdi": 0x10000, "rsi": load_base, "rax": 7}}, memory_default=0)
        res, sim, check = simulate(k, profile(overlays=overlays))
        at = helpers.issue_cycles(sim)
        return at[(0, "l", 0)] - at[(0, "s", 0)]

    def test_load_from_another_line_does_not_wait(self):
        wait = profile().get("store.load_after_store_interlock_cycles")
        self.assertLess(self.gap(0x20000), wait)

    def test_load_from_the_stored_line_waits(self):
        wait = profile().get("store.load_after_store_interlock_cycles")
        self.assertGreaterEqual(self.gap(0x10000), wait)
        self.assertGreaterEqual(self.gap(0x10020), wait)      # another byte of the same line

    def test_the_old_rule_is_an_alternative(self):
        wait = profile().get("store.load_after_store_interlock_cycles")
        with tempfile.TemporaryDirectory() as tmp:
            every = overlay(tmp, **{"store.load_after_store_interlock_scope": "any"})
            self.assertGreaterEqual(self.gap(0x20000, [every]), wait)


def data_lines(trace, ops):
    """Line numbers (from the start of the model's data area) touched by the given instructions."""
    return [(ev.lines[0] - cc.DATA) // cc.LINE for ev in trace if ev.insn.op in ops and ev.lines and ev.lines[0] >= cc.DATA]


class TestProbeBuilder(unittest.TestCase):
    """cardcases.Builder runs the S15-68 probe's own worker loop and kernels over a list of runs."""

    def run_worker(self, role, runs, **kw):
        b = cc.Builder("t")
        count = b.worker(0, 0, role, runs, **kw)
        k = b.kernel({"background": {"enabled": False}})
        interp, steps, check = functional.run_functional(k)
        return count, interp.traces[0]

    def test_reader_loads_each_line_of_its_runs_once_in_order(self):
        runs = cc.class_runs(3, 5, 150)
        count, trace = self.run_worker("read", runs)
        want = [start + i for start, n in runs for i in range(n)]
        self.assertEqual(count, 150)
        self.assertEqual(data_lines(trace, ("vmovaps",)), want)
        self.assertEqual({(l // cc.RUN) % cc.CHANNELS for l in want}, {3})

    def test_hints_stay_on_the_workers_own_runs(self):
        runs = cc.class_runs(3, 5, 150)
        count, trace = self.run_worker("read", runs)
        own = {start + i for start, n in runs for i in range(n)}
        far = data_lines(trace, ("vprefetch1",))
        near = data_lines(trace, ("vprefetch0",))
        self.assertEqual(len(far), 150)
        self.assertEqual(len(near), 150)
        self.assertLessEqual(set(far) | set(near), own)
        # the far hint is 64 lines ahead in the worker's run list, which is another run of its class
        ordered = [start + i for start, n in runs for i in range(n)]
        self.assertEqual(far[0], ordered[64])
        self.assertEqual(near[0], ordered[8])

    def test_hint_distances_and_absence(self):
        runs = cc.block_runs(992, 300)
        count, trace = self.run_worker("read", runs, far=0, near=0)
        self.assertEqual(data_lines(trace, ("vprefetch0", "vprefetch1")), [])
        count, trace = self.run_worker("read", runs, far=128, near=16)
        self.assertEqual(data_lines(trace, ("vprefetch1",))[0], 992 + 128)
        self.assertEqual(data_lines(trace, ("vprefetch0",))[0], 992 + 16)

    def test_writer_stores_each_line_once_with_no_read_stores(self):
        runs = cc.block_runs(992, 300)
        count, trace = self.run_worker("write", runs)
        self.assertEqual(data_lines(trace, ("vmovnrngoaps",)), list(range(992, 1292)))
        self.assertEqual(data_lines(trace, ("vmovaps",)), [])     # the source is the pattern table, not the data

    def test_block_runs_are_4096_lines(self):
        self.assertEqual(cc.block_runs(10, 9000), [(10, 4096), (4106, 4096), (8202, 808)])

    def test_the_writer_takes_its_pattern_line_from_the_table_at_every_buffer_line(self):
        """The writer's source line is line number mod 251 of the pattern table. The twin's kernel
        computed the quotient with a wrong constant (0.0014% high): from line 71,283 on some loads, and
        far into the buffer most of them, read below the table, cold lines that the real program never
        touches."""
        table = range(cc.PATTERN, cc.PATTERN + cc.PATTERN_LINES * cc.LINE, cc.LINE)
        for start in (0, 250, 71000, 8 * 1024 * 1024, 65 * 1000 * 1000, (1 << 27) - 600):
            count, trace = self.run_worker("write", cc.block_runs(start, 520))
            loads = [ev.lines[0] for ev in trace if ev.insn.op == "vmovaps" and ev.lines]
            want = [cc.PATTERN + ((start + i) % cc.PATTERN_LINES) * cc.LINE for i in range(520)]
            self.assertEqual(loads, want, "first line %d" % start)
            self.assertTrue(set(loads) <= set(table))

    def test_the_writers_pattern_table_is_resident_when_the_run_starts(self):
        """The probe's writers copy from one 251-line table that is read-only while they run: on the
        card every core has it in its first-level cache for the whole measurement. A twin run is a few
        thousand lines long; started with the table in memory, each core spent its first 251 lines
        waiting for table lines, and those reads were counted as traffic (16-writer rows read up to
        20% high)."""
        b = cc.Builder("t")
        for core in (0, 1):
            b.worker(core, 0, "write", cc.block_runs(992 + core * 8192, 400))
        k = b.kernel({"background": {"enabled": False}})
        interp, steps, check = functional.run_functional(k)
        pred = multicore.simulate(k, profile(overlays=[RING, TURBO]), interp.traces, "unit", None, None, record_issue=False)[0]
        sources = pred["memory"]["source_counts"]
        self.assertEqual(sources["no_read"], 800)
        reads = sum(n for name, n in sources.items() if name in ("memory", "remote_l2", "merged_read"))
        self.assertLess(reads, 40)      # each thread's stack, run list and the probe's globals; not 251 table lines per core
        # one table for every core, as in the probe
        tables = {ev.lines[0] for t in interp.traces.values() for ev in t if ev.insn.op == "vmovaps" and ev.lines}
        self.assertLessEqual(len(tables), cc.PATTERN_LINES)


class TestProbeLayout(unittest.TestCase):
    """cardlayout.layout hands out cores, threads and lines as the probe does (bwprobe.c give_block,
    give_class and its case table)."""

    def by_core(self, name, **kw):
        out = {}
        for w in cl.layout(name, **kw):
            out.setdefault(w["core"], []).append(w)
        return out

    def test_the_probe_spreads_its_cores_over_the_sixty_it_was_granted(self):
        # the cores of the 48-core rows as the probe printed them (thread_core, S15-68 fixed phase): the
        # card job is granted 60 cores, and core 59 is not among the 48
        card = [0, 1, 2, 3, 5, 6, 7, 8, 10, 11, 12, 13, 15, 16, 17, 18, 20, 21, 22, 23, 25, 26, 27, 28, 30, 31, 32, 33,
                35, 36, 37, 38, 40, 41, 42, 43, 45, 46, 47, 48, 50, 51, 52, 53, 55, 56, 57, 58]
        self.assertEqual(sorted({w["core"] for w in cl.layout("block", ncores=48)}), card)
        self.assertEqual(cl.core_ids(60), list(range(60)))
        # a pointer chase takes its core away from the workers
        self.assertEqual(cl.core_ids(59, excluded=(59,)), list(range(59)))
        self.assertNotIn(58, cl.core_ids(58, excluded=(59,)))

    def test_comb_puts_two_classes_twelve_apart_on_a_core(self):
        cores = self.by_core("comb")
        self.assertEqual(len(cores), 60)
        for c, ws in cores.items():
            self.assertEqual([w["classes"] for w in ws], [(c % 16,), ((c + 12) % 16,)])

    def test_grouped_case_keeps_a_core_on_one_class(self):
        for c, ws in self.by_core("grp0").items():
            self.assertEqual([w["classes"] for w in ws], [(c * 16 // 60,)] * 2)

    def test_conc_cases(self):
        self.assertEqual({w["classes"] for w in cl.layout("conc2x@16")}, {(0,), (8,)})
        cores = self.by_core("conc8@120")
        for c, ws in cores.items():
            self.assertEqual([w["classes"] for w in ws], [(c % 8,), ((c + 4) % 8,)])
        eight = cl.layout("conc1@8")
        self.assertEqual([w["core"] for w in eight], [0, 7, 15, 22, 30, 37, 45, 52])
        self.assertEqual({w["context"] for w in eight}, {0})

    def test_block_shares_are_equal_and_contiguous(self):
        ws = sorted(cl.layout("block"), key=lambda w: w["start"])
        self.assertEqual(len(ws), 120)
        self.assertEqual(ws[0]["start"], 0)
        for a, b in zip(ws, ws[1:]):
            self.assertEqual(a["start"] + a["lines"], b["start"])
        self.assertEqual(ws[-1]["start"] + ws[-1]["lines"], cl.BUFFER_LINES)
        self.assertEqual({w["lines"] for w in ws}, {279620, 279621})
        # the second thread of a core has the share 60 further on
        core0 = sorted((w for w in ws if w["core"] == 0), key=lambda w: w["context"])
        self.assertEqual(core0[1]["order"] - core0[0]["order"], 60)

    def test_read_write_teams(self):
        ws = cl.layout("rwmix@60")
        self.assertEqual({w["role"] for w in ws if w["core"] % 2 == 0}, {"read"})
        self.assertEqual({w["role"] for w in ws if w["core"] % 2 == 1}, {"write"})
        self.assertTrue(all(w["start"] + w["lines"] <= cl.BUFFER_LINES // 2 for w in ws if w["role"] == "read"))
        self.assertTrue(all(w["start"] >= cl.BUFFER_LINES // 2 for w in ws if w["role"] == "write"))
        seg = cl.layout("rwseg@60")
        self.assertEqual({w["classes"] for w in seg if w["role"] == "read"}, {tuple(range(8))})
        self.assertEqual({w["classes"] for w in seg if w["role"] == "write"}, {tuple(range(8, 16))})

    def test_hint_distances_come_from_the_case_name(self):
        self.assertEqual({(w["near"], w["far"]) for w in cl.layout("block@1~16,128", ncores=1)}, {(16, 128)})
        self.assertEqual({(w["near"], w["far"]) for w in cl.layout("block", ncores=1)}, {(8, 64)})

    def test_runs_follow_the_measured_channel_map(self):
        runs = cl.class_run_list((5,), 1 << 20)
        # every run is on channel 5; runs are 62 lines except where a 2 MiB page ends
        for start, n in runs:
            line = cl.BUFFER_OFFSET + start
            self.assertEqual((line // cc.RUN) % cc.CHANNELS, 5)
            self.assertEqual(((line + n - 1) // cc.RUN) % cc.CHANNELS, 5)
        short = [(s, n) for s, n in runs if n != cc.RUN]
        self.assertTrue(short)
        for s, n in short:
            self.assertTrue((s + n) % cl.PAGE_LINES == 0 or s % cl.PAGE_LINES == 0)
        self.assertEqual(sum(n for s, n in cl.class_run_list(tuple(range(16)), 1 << 16)), 1 << 16)

    def test_one_core_case_starts_as_the_probe_deals_it(self):
        b, sc, scale = cl.build("conc2", lines=124, layout_args=dict(ncores=1, buffer_lines=cl.BUFFER_LINES // 4))
        self.assertEqual(scale, "unit")
        self.assertFalse(sc["background"]["enabled"])
        k = b.kernel(sc)
        interp, steps, check = functional.run_functional(k)
        first = {c: data_lines(t, ("vmovaps",))[0] for c, t in interp.traces.items()}
        # both threads start on a whole run of their class: 0 and 1, next to each other
        self.assertEqual(sorted(first.values()), [992, 1054])


class TestEightDetailedCores(unittest.TestCase):
    """cardlayout.build in ring mode: eight detailed cores, every other active core a listed mirror."""

    def test_mirrors_are_listed_with_their_core_and_class_shift(self):
        b, sc, scale = cl.build("comb", lines=124)
        self.assertEqual(scale, "ring")
        detailed = sorted({s["core"] for s in b.streams})
        mirrors = sc["background"]["mirrors"]
        self.assertEqual(len(detailed), 8)
        self.assertEqual(len(mirrors), 52)
        self.assertEqual(sorted(detailed + [m["core"] for m in mirrors]), list(range(60)))
        for m in mirrors:
            self.assertIn(m["of"], detailed)
            lines = m["offset_bytes"] // cc.LINE
            shift = (lines // cc.RUN) % cc.CHANNELS
            self.assertEqual(lines % cc.RUN, 0)
            # the mirror's first thread is on class core % 16, its detailed core's on of % 16
            self.assertEqual((m["of"] + shift) % 16, m["core"] % 16)

    def test_block_mirrors_work_in_their_own_share(self):
        b, sc, scale = cl.build("block", lines=124)
        share = cl.BUFFER_LINES // 120
        for m in sc["background"]["mirrors"]:
            lines = m["offset_bytes"] // cc.LINE
            away = (m["core"] - m["of"]) * cl.BUFFER_LINES // 120
            self.assertLess(abs(lines - away), cc.PERIOD + 2)
            self.assertGreater(abs(lines), share // 2)

    def test_eight_cores_or_fewer_are_all_detailed(self):
        b, sc, scale = cl.build("conc1@8", lines=124)
        self.assertEqual(len({s["core"] for s in b.streams}), 8)
        self.assertEqual(scale, "unit")
        self.assertFalse(sc["background"]["enabled"])

    def test_full_mode_has_no_mirrors(self):
        b, sc, scale = cl.build("block@16", lines=62, mode="full")
        self.assertEqual(len({s["core"] for s in b.streams}), 16)
        self.assertFalse(sc["background"]["enabled"])

    def test_readers_and_writers_get_mirrors_of_their_own_kind(self):
        b, sc, scale = cl.build("rwmix@60", lines=124)
        role = {w["core"]: w["role"] for w in cl.layout("rwmix@60")}
        for m in sc["background"]["mirrors"]:
            self.assertEqual(role[m["core"]], role[m["of"]])



class TestCardReport(unittest.TestCase):
    """scripts/card_report.py does not decide what is validated: it holds every run to the result class
    the engine gave it."""

    OBSERVED = {"active_cores": 60, "threads_per_core": 2, "cores_per_channel": 3.75, "software_hints": True, "steady_cycles": 150000,
                "instructions_per_line": 5.8}
    FORECAST = {"class": "calibrated_forecast", "shape": "stream_read", "tolerance_percent": 11, "evidence": "e", "conditions": "c",
                "observed": OBSERVED}
    OUTSIDE = {"class": "unvalidated_scenario_estimate", "shape": "stream_write", "observed": OBSERVED,
               "reasons": ["no-read stores by several cores: outside the validated scope of the ring model. measured error text"]}

    def rows(self, results, cases=None):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import card_report
        cases = cases or [dict(id="X.%s" % k, state="B", kind="probe", measured=100.0, unit="GB/s", role=role, note="", source="s",
                               spec="block@8", cores=60) for k, role in (("in", "validation"), ("far", "validation"), ("out", "validation"),
                                                                           ("cal", "calibration"), ("gone", "validation"))]
        with tempfile.TemporaryDirectory() as tmp:
            for cid, (twin, rc) in results.items():
                with open(os.path.join(tmp, "%s.ring.json" % cid), "w") as f:
                    json.dump({"id": cid, "twin": twin, "error_percent": twin - 100.0, "engine": "0.5.0", "detail": {"result_class": rc}}, f)
            rows, block = card_report.collect(tmp, cases, lambda c: 8)
            with contextlib.redirect_stdout(io.StringIO()) as said:
                status = card_report.report(tmp, cases, {"B": {"text": "state"}}, write_doc=False, layout_cores=lambda c: 8)
        return {r["id"]: r for r in rows}, status, said.getvalue()

    def test_a_stored_reason_quotes_the_measured_errors_as_the_profile_states_them_today(self):
        """A result file quotes `validation.known_errors` as the profile stated it when the run was made. That
        text is written from the outcome of this very comparison, so a stored quote is one comparison old as
        soon as a figure moves: the record then stated two different error ranges for the same rows."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import card_report
        from knc_model import multicore
        block = card_report._validation()
        known, scopes = block["known_errors"], block["scopes"]
        crowded = dict(self.OBSERVED, cores_per_channel=15.0, card_state="B", page_bytes=2097152)
        failed = multicore.scope_failures(scopes["stream_read"]["requires"], crowded, block.get("states"))
        self.assertTrue(failed)
        results = {
            "X.out": (125.0, dict(self.OUTSIDE, reasons=["no-read stores by several cores: outside the validated scope of the ring model. "
                                                          "15 rows: -1.0% to +2.0%, as an earlier comparison gave it"])),
            "X.far": (140.0, {"class": "unvalidated_scenario_estimate", "shape": "stream_read", "observed": crowded,
                              "reasons": failed + ["a range of errors that an earlier comparison gave"]}),
            "X.in": (108.0, self.FORECAST), "X.cal": (99.0, self.FORECAST), "X.gone": (101.0, self.FORECAST)}
        rows, status, said = self.rows(results)
        stored = rows["X.out"]["ring"]["detail"]["result_class"]["reasons"]
        self.assertEqual(stored, ["no-read stores by several cores: outside the validated scope of the ring model. " + known["stream_write"]])
        stored = rows["X.far"]["ring"]["detail"]["result_class"]["reasons"]
        self.assertEqual(stored, failed + [known["stream_read"]])
        self.assertNotIn("earlier comparison", json.dumps(rows))
        self.assertEqual(rows["X.out"]["why"], "no-read stores by several cores: no validated scope")
        self.assertEqual(rows["X.far"]["why"], "; ".join(failed))
        # a reason that quotes nothing is kept word for word
        plain = dict(self.OUTSIDE, shape="stream_read", observed=crowded, reasons=["the scenario has no memory map", failed[0]])
        rows, status, said = self.rows(dict(results, **{"X.far": (140.0, plain)}))
        self.assertEqual(rows["X.far"]["ring"]["detail"]["result_class"]["reasons"], ["the scenario has no memory map", failed[0]])

    def test_the_description_of_a_case_reads_as_a_sentence(self):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import card_report
        case = lambda spec: dict(kind="probe", spec=spec, cores=60)
        self.assertIn("each stores to its own contiguous share", card_report.describe(case("wblock@30")))
        self.assertIn("each reads its own contiguous share", card_report.describe(case("block@30")))
        self.assertIn("each core stores to two channels", card_report.describe(case("wcomb")))
        self.assertIn("each core reads two channels", card_report.describe(case("comb")))
        self.assertIn("all store to 2 channels", card_report.describe(case("wconc2@16")))
        self.assertIn("all read 1 channel", card_report.describe(case("conc1@8")))

    def test_a_row_is_what_the_engine_and_its_tolerance_make_it(self):
        rows, status, said = self.rows({"X.in": (108.0, self.FORECAST), "X.far": (115.0, self.FORECAST), "X.out": (125.0, self.OUTSIDE),
                                        "X.cal": (100.0, self.FORECAST)})
        self.assertEqual(rows["X.in"]["status"], "validated")         # a forecast inside the tolerance the engine states
        self.assertEqual(rows["X.far"]["status"], "undeclared")       # a forecast outside it
        self.assertEqual(rows["X.out"]["status"], "outside")          # the engine called it an unvalidated estimate
        self.assertEqual(rows["X.cal"]["status"], "calibration")      # agreement by construction
        self.assertEqual(rows["X.gone"]["status"], "missing")
        self.assertEqual(rows["X.out"]["why"], "no-read stores by several cores: no validated scope")

    def test_a_forecast_outside_its_tolerance_fails_the_report(self):
        rows, status, said = self.rows({"X.in": (108.0, self.FORECAST), "X.far": (115.0, self.FORECAST), "X.out": (125.0, self.OUTSIDE),
                                        "X.cal": (100.0, self.FORECAST), "X.gone": (101.0, self.FORECAST)})
        self.assertEqual(status, 1)
        self.assertIn("X.far", said)

    def test_agreement_outside_the_scope_counts_for_nothing(self):
        rows, status, said = self.rows({"X.in": (108.0, self.FORECAST), "X.far": (101.0, self.FORECAST), "X.out": (100.5, self.OUTSIDE),
                                        "X.cal": (100.0, self.FORECAST), "X.gone": (101.0, self.FORECAST)})
        self.assertEqual(status, 0)
        self.assertEqual(rows["X.out"]["status"], "outside")
        self.assertIn("scope stream_read", said)
        line = [l for l in said.splitlines() if l.startswith("scope stream_read")][0]
        self.assertIn("rows inside  3", line)       # X.in, X.far and X.gone; not the row outside the scope, not the calibration row

    def test_a_latency_is_held_to_the_latency_tolerance(self):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import card_report
        tol = card_report._validation()["scopes"]["latency"]["tolerance_percent"]
        cases = [dict(id="X.chase", state="B", kind="chase", measured=100.0, unit="ns", role="validation", note="", source="s",
                      spec="block", cores=59, chase_core=59, chase_classes=None)]
        one = dict(self.FORECAST, shape="one_core", tolerance_percent=10, observed=dict(self.OBSERVED, active_cores=1, threads_per_core=1))
        for twin, want in ((100.0 + tol - 0.5, "validated"), (100.0 + tol + 0.5, "undeclared")):
            rows, status, said = self.rows({"X.chase": (twin, one)}, cases)
            self.assertEqual(rows["X.chase"]["status"], want)
            self.assertEqual(rows["X.chase"]["feature"], "latency")

    def test_a_latency_in_a_state_it_was_not_measured_in_is_outside(self):
        cases = [dict(id="X.chase", state="D", kind="chase", measured=100.0, unit="ns", role="validation", note="", source="s",
                      spec="block", cores=59, chase_core=59, chase_classes=None)]
        rows, status, said = self.rows({"X.chase": (101.0, self.FORECAST)}, cases)      # 60 cores reading with ECC off: a forecast
        self.assertEqual(rows["X.chase"]["status"], "outside")                          # its read latency is not
        self.assertIn("read latency", rows["X.chase"]["why"])
        self.assertEqual(status, 0)

    def test_a_verdict_the_profile_no_longer_gives_is_stale(self):
        """A result file keeps the verdict of the engine that wrote it. When the scopes in the profile
        have changed since, the row must be computed again: the report fails."""
        few = dict(self.FORECAST, observed=dict(self.OBSERVED, active_cores=30))         # 30 cores are outside the read scope
        cases = [dict(id="X.old", state="B", kind="probe", measured=100.0, unit="GB/s", role="validation", note="", source="s",
                      spec="rhalf@60", cores=60)]
        rows, status, said = self.rows({"X.old": (101.0, few)}, cases)
        self.assertEqual(rows["X.old"]["status"], "stale")
        self.assertEqual(status, 1)
        self.assertIn("X.old", said)
        one = dict(self.FORECAST, shape="one_core", tolerance_percent=10, observed=dict(self.OBSERVED, active_cores=1))
        cases[0].update(state="D", spec="block", cores=1)                                 # one core with ECC off: not compared
        rows, status, said = self.rows({"X.old": (101.0, one)}, cases)
        self.assertEqual(rows["X.old"]["status"], "stale")


class TestMirrorCheckRows(unittest.TestCase):
    """The record repeats six rows with every active core in detail: the check on the mirror cores. Plain
    `--mode full` repeats every row that way, which takes hours and adds rows to the record (K34), so the
    six have a name."""

    def listed(self, *argv):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import validate_card
        with contextlib.redirect_stdout(io.StringIO()) as said:
            status = validate_card.main(["--list"] + list(argv))
        return status, [line.split()[:2] for line in said.getvalue().splitlines() if line.strip()]

    def recorded(self):
        with open(resource_path("references", "card-validation.json"), encoding="utf-8") as f:
            return sorted(r["id"] for r in json.load(f)["rows"] if r.get("full"))

    def test_mode_check_selects_the_rows_the_record_holds(self):
        status, rows = self.listed("--mode", "check")
        self.assertEqual(status, 0)
        self.assertEqual(sorted(cid for cid, mode in rows), self.recorded())
        self.assertEqual({mode for cid, mode in rows}, {"full"})
        self.assertEqual(len(rows), 6)

    def test_mode_check_takes_a_narrower_choice(self):
        status, rows = self.listed("--mode", "check", "--only", "wblock")
        self.assertEqual(status, 0)
        self.assertEqual(rows, [["B.wblock@30", "full"]])

    def test_the_document_gives_the_command(self):
        with open(resource_path("references", "card-validation.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("--mode check", text)


class TestPredictCommand(unittest.TestCase):
    """scripts/validate_card.py --predict: the twin's figure and class for a probe case nobody measured."""

    def predict(self, *argv):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import validate_card
        with contextlib.redirect_stdout(io.StringIO()) as said:
            status = validate_card.main(["--predict"] + list(argv))
        return status, said.getvalue()

    def test_one_core_is_a_forecast_in_the_state_it_was_compared_in(self):
        status, said = self.predict("block@1", "--state", "B", "--cores", "1", "--lines", "4960")
        self.assertEqual(status, 0)
        self.assertIn("B.c1.block@1", said)
        self.assertIn("GB/s", said)
        self.assertIn("calibrated_forecast within 10%", said)
        figure = float(said.split("twin")[1].split()[0])
        self.assertTrue(4.0 < figure < 6.0, said)                 # the card reads 4.88 GB/s on this row

    def test_the_same_case_in_another_state_is_an_estimate(self):
        status, said = self.predict("block@1", "--state", "D", "--cores", "1", "--lines", "4960")
        self.assertEqual(status, 0)
        self.assertIn("unvalidated_scenario_estimate", said)
        self.assertNotIn("within", said)

    def test_a_run_cut_short_is_an_estimate(self):
        status, said = self.predict("block@1", "--state", "B", "--cores", "1", "--lines", "992")
        self.assertEqual(status, 0)
        self.assertIn("unvalidated_scenario_estimate", said)

    def test_a_chase_target_needs_the_chase_core(self):
        status, said = self.predict("block@1/all", "--state", "B", "--cores", "1", "--lines", "4960")
        self.assertEqual(status, 0)
        self.assertIn("cannot run", said)
        self.assertNotIn("GB/s", said)

    def test_the_result_file_holds_the_class_and_what_the_run_did(self):
        with tempfile.TemporaryDirectory() as tmp:
            status, said = self.predict("block@1", "--state", "B", "--cores", "1", "--lines", "4960", "--out", tmp)
            files = os.listdir(tmp)
            self.assertEqual(len(files), 1)
            with open(os.path.join(tmp, files[0])) as f:
                res = json.load(f)
        rc = res["detail"]["result_class"]
        self.assertEqual(rc["class"], "calibrated_forecast")
        self.assertEqual(rc["shape"], "one_core")
        self.assertEqual(rc["observed"]["active_cores"], 1)
        self.assertEqual(rc["observed"]["card_state"], "B")
        self.assertEqual(res["role"], "prediction")


class TestLatencyEvidence(unittest.TestCase):
    """K22: the ring geometry (ring size, controller stops, time of one stop) was fitted to all sixteen
    core-to-controller idle latencies on file: cores 59 and 29, channels 0 to 7. Four of them were
    listed as validation rows, and a latency from any core was called a forecast although no third
    core was measured."""

    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
        import validate_card
        cls.vc = validate_card
        cls.cases = {c["id"]: c for c in validate_card.CASES}
        cls.block = multicore.validation_block(validate_card.profile_for("B"))

    FORECAST = {"class": "calibrated_forecast", "shape": "one_core", "tolerance_percent": 10, "evidence": "e", "conditions": "c",
                "observed": {"active_cores": 1, "threads_per_core": 1, "cores_per_channel": 0.1, "software_hints": False,
                             "steady_cycles": 150000, "card_state": "B", "page_bytes": 2097152}}

    def test_every_latency_of_the_ring_fit_is_a_calibration_row(self):
        fitted = ["B.chase.idle.all"] + ["B.chase.idle.c%d" % k for k in range(8)] + ["B.chase.idle.core29.c%d" % k for k in range(8)]
        self.assertEqual([self.cases[i]["role"] for i in fitted], ["calibration"] * 17)

    def test_a_second_channel_row_says_what_it_shares(self):
        rows = ["B.chase.idle.c%d" % k for k in range(8, 16)] + ["B.chase.idle.core29.c%d" % k for k in range(8, 16)]
        for i in rows:
            self.assertEqual(self.cases[i]["role"], "validation", i)
            self.assertIn("same ring path", self.cases[i]["note"], i)

    def test_the_fit_holds_without_four_of_its_rows(self):
        """With the profile's stops, the time of one ring stop and one constant per core fitted to twelve
        of the latencies (core 59: all eight controllers; core 29: controllers 0, 1, 4, 7) give the
        profile's hop time within 0.5% and predict the four left out within 1.5%."""
        prof = self.vc.profile_for("B")
        stops, ctl, n = prof.get("ring.core_stops"), prof.get("ring.controller_stops"), prof.get("ring.positions")
        dist = lambda core, k: min(abs(stops[core] - ctl[k]), n - abs(stops[core] - ctl[k]))
        ns = {(core, k): self.cases["B.chase.idle.%sc%d" % ("core29." if core == 29 else "", k)]["measured"]
              for core in (59, 29) for k in range(8)}
        used = [(59, k) for k in range(8)] + [(29, k) for k in (0, 1, 4, 7)]
        mean = lambda xs: sum(xs) / float(len(xs))
        mx = {c: mean([dist(cc_, k) for cc_, k in used if cc_ == c]) for c in (59, 29)}
        my = {c: mean([ns[(cc_, k)] for cc_, k in used if cc_ == c]) for c in (59, 29)}
        hop = (sum((dist(c, k) - mx[c]) * (ns[(c, k)] - my[c]) for c, k in used) /
               sum((dist(c, k) - mx[c]) ** 2 for c, k in used))
        clock = prof.get("card.clock_hz")
        self.assertAlmostEqual(hop * 1e-9 * clock, prof.get("ring.hop_cycles"), delta=0.005 * prof.get("ring.hop_cycles"))
        for k in (2, 3, 5, 6):
            predicted = my[29] + hop * (dist(29, k) - mx[29])
            self.assertLess(abs(predicted / ns[(29, k)] - 1), 0.015, (k, predicted, ns[(29, k)]))

    def test_the_scope_names_the_cores_it_was_measured_from(self):
        scope = self.block["scopes"]["latency"]
        self.assertEqual(scope["requires"]["load_cores"], [29, 59])
        self.assertIn("core 29 or 59", scope["conditions"])
        self.assertIn("16 idle latencies", scope["evidence"])
        self.assertIn("17 idle latencies are calibration rows", scope["evidence"])
        self.assertNotIn("not fitted on", scope["evidence"])

    def test_a_latency_from_a_measured_core_is_a_forecast(self):
        for core in (29, 59):
            rc = multicore.latency_class(self.block, self.FORECAST, core=core)
            self.assertEqual(rc["class"], "calibrated_forecast")
            self.assertEqual(rc["shape"], "latency")
            self.assertEqual(rc["tolerance_percent"], self.block["scopes"]["latency"]["tolerance_percent"])

    def test_a_latency_from_another_core_is_an_estimate(self):
        rc = multicore.latency_class(self.block, self.FORECAST, core=12)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate")
        self.assertEqual(len(rc["reasons"]), 1)
        self.assertIn("core 12", rc["reasons"][0])
        self.assertIn("cores 29 and 59", rc["reasons"][0])
        self.assertNotIn("tolerance_percent", rc)

    def test_a_latency_whose_core_is_not_stated_is_an_estimate(self):
        rc = multicore.latency_class(self.block, self.FORECAST)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate")
        self.assertIn("cores 29 and 59", rc["reasons"][0])

    def test_the_rows_that_chose_a_rule_are_calibration_rows(self):
        """Three one-core class walks decided which loads wait after a scalar store
        (store.load_after_store_interlock_scope): -17.4%, -5.9% and -3.1% with the 0.4.0 rule, -8.1%,
        +0.7% and -0.2% with the chosen one. A row that chose a rule counts for nothing."""
        for i in ("B.1core.conc1@1", "B.1core.conc2", "B.1core.conc1"):
            self.assertEqual(self.cases[i]["role"], "calibration", i)
            self.assertIn("store.load_after_store_interlock_scope", self.cases[i]["note"], i)
        scope = self.block["scopes"]["one_core"]
        self.assertIn("11 rows", scope["evidence"])
        self.assertIn("three class walks chose", scope["evidence"])

    def test_the_counts_in_the_profile_are_those_of_the_cases(self):
        """The statement in the ring profile against the roles in scripts/validate_card.py."""
        roles = [c["role"] for c in self.vc.CASES]
        self.assertEqual(len(roles), 140)
        self.assertEqual(roles.count("calibration"), 28)
        statement = load_profile("card-7120-measured", [RING]).chain[-1]["calibration"]["statement"]
        self.assertIn("140 card measurements", statement)
        self.assertIn("28 calibration rows", statement)
        self.assertIn("76 rows inside a stated scope", statement)
        self.assertIn("in-sample", statement)


class TestScopeConditions(unittest.TestCase):
    """multicore.scope_failures: the conditions of a validated scope against what a run did."""

    REQ = {"core_ranges": [[2, 16], [48, 60]], "max_threads_per_core": 2, "max_cores_per_channel": 8, "software_hints": True}

    def fails(self, **observed):
        base = dict(active_cores=8, threads_per_core=2, cores_per_channel=1.0, software_hints=True)
        base.update(observed)
        return multicore.scope_failures(self.REQ, base)

    def test_a_run_inside_every_condition_has_no_failure(self):
        self.assertEqual(self.fails(), [])
        self.assertEqual(self.fails(active_cores=60, cores_per_channel=7.5), [])

    def test_each_condition_is_named_when_it_fails(self):
        self.assertIn("30 active cores", " ".join(self.fails(active_cores=30)))
        self.assertTrue(self.fails(threads_per_core=4))
        self.assertTrue(self.fails(cores_per_channel=16.0))
        self.assertTrue(self.fails(software_hints=False))
        self.assertEqual(len(self.fails(active_cores=30, threads_per_core=4, cores_per_channel=16.0, software_hints=False)), 4)

    def test_a_channel_may_be_five_percent_over_its_share(self):
        self.assertEqual(self.fails(cores_per_channel=8.3), [])
        self.assertTrue(self.fails(cores_per_channel=8.5))


if __name__ == "__main__":
    unittest.main()
