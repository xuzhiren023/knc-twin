"""Red-then-green tests for the 0.5.0 fixes (CHANGELOG.md, issues K01-K07, A01).

Model tests on synthetic kernels; they are not hardware validation. The measured figures quoted in
comments come from the project's card notes and are only used to state which way a fix must move.
"""
import contextlib
import io
import json
import os
import tempfile
import unittest

import helpers
from helpers import kernel, profile, simulate


class TestScheduleResultClass(unittest.TestCase):
    """K01: schedule must write the same result_class dictionary as simulate."""

    def test_schedule_writes_result_class_dictionary(self):
        from knc_model.cli import main
        k = kernel([
            {"id": "a", "op": "vaddps", "ops": ["zmm0", "zmm1", "zmm2"]},
            {"id": "b", "op": "vaddps", "ops": ["zmm3", "zmm0", "zmm2"]},
            {"id": "c", "op": "vaddps", "ops": ["zmm4", "zmm5", "zmm6"]},
        ], expected={"registers": {"0": {"zmm3": {"f32_broadcast": 0.0}}}})
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            path = os.path.join(tmp, "input.json")
            with open(path, "w") as f:
                json.dump(k.raw, f)
            out = os.path.join(tmp, "schedule")
            self.assertEqual(main(["schedule", path, "--out", out]), 0)
            with open(os.path.join(out, "result.json")) as f:
                result = json.load(f)
        for holder in (result, result["prediction"], result["candidate"]):
            self.assertIsInstance(holder["result_class"], dict)
            self.assertIn(holder["result_class"]["class"],
                          ("unvalidated_scenario_estimate", "calibrated_forecast"))
            self.assertIn("reasons", holder["result_class"])


COLD = {"memory": {"type": "line_tracking", "cold_level": "memory", "tlb": "off"}}
BASE = 0x4000000


def cold(**over):
    sc = {"memory": dict(COLD["memory"])}
    sc["memory"].update(over)
    return sc


def stream_kernel(lines, near=8, far=64, far_op="vprefetch1", store=None, contexts=1):
    """One line per iteration, unrolled: far hint, near hint, then the access (bwprobe read shape)."""
    streams = []
    for c in range(contexts):
        base = BASE + c * 0x1000000
        ins = []
        for i in range(lines):
            if far:
                ins.append({"id": "f%d" % i, "op": far_op, "ops": [{"base": "rax", "disp": 64 * (i + far)}]})
            if near:
                ins.append({"id": "n%d" % i, "op": "vprefetch0", "ops": [{"base": "rax", "disp": 64 * (i + near)}]})
            if store:
                ins.append({"id": "s%d" % i, "op": store, "ops": [{"base": "rax", "disp": 64 * i}, "zmm1"]})
            else:
                ins.append({"id": "l%d" % i, "op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 64 * i}]})
        streams.append({"context": c, "init": {"registers": {"rax": base}}, "instructions": ins})
    return kernel(None, streams=streams, scenario=cold(), memory_default=0)


def steady_cycles_per_line(sim, lines, tag, contexts=1):
    """Issue-to-issue spacing of the accesses over the middle half of the run, per core."""
    at = helpers.issue_cycles(sim)
    lo, hi = lines // 4, 3 * lines // 4
    span = max(at[(c, "%s%d" % (tag, hi), 0)] for c in range(contexts)) - min(at[(c, "%s%d" % (tag, lo), 0)] for c in range(contexts))
    return span / float((hi - lo) * contexts)


class TestHintClasses(unittest.TestCase):
    """K03: vprefetchnta/vprefetchenta are first-level hints (R01 p.164; S15-68 pool probe)."""

    def test_nta_hints_fill_the_first_level_cache(self):
        from knc_model import isa
        for op in ("vprefetch0", "vprefetche0", "vprefetchnta", "vprefetchenta"):
            self.assertEqual(isa.lookup(op)["class"], "prefetch_l1", op)
        for op in ("vprefetch1", "vprefetch2", "vprefetche1", "vprefetche2"):
            self.assertEqual(isa.lookup(op)["class"], "prefetch_l2", op)
        ins = [{"id": "pf", "op": "vprefetchnta", "ops": [{"base": "rax", "disp": 0}]}]
        ins += [{"id": "w%d" % i, "op": "vaddps", "ops": ["zmm2", "zmm2", "zmm3"]} for i in range(120)]
        ins += [{"id": "ld", "op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 0}]}]
        k = kernel(ins, init={"registers": {"rax": BASE}}, scenario=cold(), memory_default=0)
        res, sim, _ = simulate(k)
        self.assertEqual(sim.mem.stats["l1_hits"], 1)
        self.assertEqual(sim.mem.stats["l2_hits"], 0)


class TestRequestWindows(unittest.TestCase):
    """K04/K06: eight first-level fill slots, a separate second-level request window, no spacing of
    software-started fills (S15-68 pool probe: 8 hints land after one latency, the ninth after two;
    second-level hints do not use the first-level slots)."""

    def burst(self, op, count):
        ins = [{"id": "p%d" % i, "op": op, "ops": [{"base": "rax", "disp": 4096 * i}]} for i in range(count)]
        k = kernel(ins, init={"registers": {"rax": BASE}}, scenario=cold(hardware_prefetcher="off"), memory_default=0)
        res, sim, _ = simulate(k)
        return helpers.issue_cycles(sim), sim

    def test_second_level_hints_do_not_use_first_level_slots(self):
        prof = profile()
        window = prof.get("l2.outstanding_read_requests_per_core")
        self.assertEqual(window, 24)
        at, sim = self.burst("vprefetch1", window + 1)
        latency = prof.get("latency.memory")
        self.assertLess(at[(0, "p%d" % (window - 1), 0)], latency, "hints inside the window must not wait")
        self.assertGreaterEqual(at[(0, "p%d" % window, 0)], latency, "the hint beyond the window waits for a returned line")

    def test_first_level_hints_wait_for_one_of_eight_slots(self):
        prof = profile()
        latency = prof.get("latency.memory")
        at, sim = self.burst("vprefetch0", 9)
        self.assertLess(at[(0, "p7", 0)], 64)
        self.assertGreaterEqual(at[(0, "p8", 0)], latency)

    def test_eight_first_level_fills_arrive_after_one_latency(self):
        prof = profile()
        latency = prof.get("latency.memory")
        ins = [{"id": "p%d" % i, "op": "vprefetch0", "ops": [{"base": "rax", "disp": 4096 * i}]} for i in range(8)]
        ins += [{"id": "ld", "op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 4096 * 7}]}]
        k = kernel(ins, init={"registers": {"rax": BASE}}, scenario=cold(hardware_prefetcher="off"), memory_default=0)
        res, sim, _ = simulate(k)
        # S15-68 pool: 362 ns for eight hints against 285 ns for one; never a 20-cycle step per fill.
        self.assertLess(res["completion_cycles"], latency + 60)

    def test_hinted_stream_holds_the_window_in_flight(self):
        prof = profile()
        lines = 400
        res, sim, _ = simulate(stream_kernel(lines))
        per_line = steady_cycles_per_line(sim, lines, "l")
        law = prof.get("latency.memory") / float(prof.get("l2.outstanding_read_requests_per_core"))
        # B = n x 64 / L with n = 24 lines in flight (S15-68: 24.0 alone, 24.1-24.3 at full load).
        self.assertAlmostEqual(per_line, law, delta=0.06 * law)

    def test_sibling_threads_share_the_window(self):
        prof = profile()
        lines = 300
        res, sim, _ = simulate(stream_kernel(lines, contexts=2))
        per_line = steady_cycles_per_line(sim, lines, "l", contexts=2)
        law = prof.get("latency.memory") / float(prof.get("l2.outstanding_read_requests_per_core"))
        # S15-68: 5.331 GB/s with one thread and 5.330 with two on the same core.
        self.assertAlmostEqual(per_line, law, delta=0.08 * law)


class TestPrefetcherTraining(unittest.TestCase):
    """K05: the L2 hardware prefetcher follows demand accesses that reach the L2, not first-level hits."""

    def test_near_hinted_stream_gets_no_hardware_prefetch(self):
        lines = 200
        res, sim, _ = simulate(stream_kernel(lines, near=8, far=0))
        # the first eight lines have no hint and start the prefetcher; once the loads hit the L1 it stops
        longer = simulate(stream_kernel(2 * lines, near=8, far=0))[1]
        self.assertEqual(longer.mem.stats["hw_prefetches"], sim.mem.stats["hw_prefetches"])
        self.assertLessEqual(sim.mem.stats["hw_prefetches"], 24)
        prof = profile()
        per_line = steady_cycles_per_line(sim, lines, "l")
        slots = prof.get("l1.outstanding_demand_misses_per_core")
        # S15-68: near hints alone hold about 8.9 lines (1.98 GB/s against 5.33 with both hints).
        self.assertGreater(per_line, 0.85 * prof.get("latency.memory") / slots)

    def test_hint_recipes_rank_as_measured(self):
        lines = 400
        rate = {}
        for name, near, far in (("none", 0, 0), ("near", 8, 0), ("far", 0, 64), ("both", 8, 64)):
            res, sim, _ = simulate(stream_kernel(lines, near=near, far=far))
            rate[name] = 1.0 / steady_cycles_per_line(sim, lines, "l")
        # S15-68 one thread: near 1.98 < none 2.09 < far 2.92 < both 5.33 GB/s.
        self.assertLess(rate["near"], rate["none"])
        self.assertLess(rate["none"], rate["far"])
        self.assertLess(rate["far"], rate["both"])


class TestPrefetcherStreams(unittest.TestCase):
    """K17: the prefetcher keeps streams, not pages (R01 p.19: 16 streams, each inside a 4 KiB page),
    and a new stream asks for the next line at once (S15-68 pool probe: the second sequential line of
    a fresh block is ready 26 ns after the first, 299 against 273 ns)."""

    def test_streams_in_one_page_are_followed_separately(self):
        ins = []
        for i in range(16):
            for s in range(3):   # three ascending streams 20 lines apart, read in turn
                ins.append({"id": "l%d_%d" % (s, i), "op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 64 * (20 * s + i)}]})
                ins += [{"id": "w%d_%d_%d" % (s, i, j), "op": "vaddps", "ops": ["zmm2", "zmm2", "zmm3"]} for j in range(40)]
        res, sim, _ = simulate(kernel(ins, init={"registers": {"rax": BASE}}, scenario=cold(), memory_default=0))
        self.assertLessEqual(sim.mem.stats["memory"], 3, "only the first line of each stream is a demand fill from memory")
        self.assertGreater(sim.mem.stats["hw_prefetches"], 40)

    def test_new_stream_fetches_the_next_line(self):
        ins = [{"id": "l%d" % i, "op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 64 * i}]} for i in range(2)]
        res, sim, _ = simulate(kernel(ins, init={"registers": {"rax": BASE}}, scenario=cold(), memory_default=0))
        log = {e["id"]: e for e in sim.issue_log}
        self.assertLess(log["l1"]["done"] - log["l0"]["done"], 60, "the second line arrives with the first")

    def test_stream_table_holds_sixteen_streams(self):
        prof = profile()
        entries = prof.get("l2.hw_prefetch_streams")
        def run_streams(streams):
            ins = []
            for i in range(12):
                for s in range(streams):   # one stream per page, read in turn
                    ins.append({"id": "l%d_%d" % (s, i), "op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 8192 * s + 64 * i}]})
                    ins += [{"id": "w%d_%d_%d" % (s, i, j), "op": "vaddps", "ops": ["zmm2", "zmm2", "zmm3"]} for j in range(30)]
            res, sim, _ = simulate(kernel(ins, init={"registers": {"rax": BASE}}, scenario=cold(), memory_default=0))
            return sim.mem
        fits = run_streams(entries)
        self.assertEqual(fits.stats["memory"], entries, "every stream fits: one demand fill each")
        self.assertGreater(fits.stats["hw_prefetches"], 12 * entries, "confirmed streams run well ahead")
        over = run_streams(entries + 8)
        self.assertEqual(len(over.hwp_table), entries)
        # each access finds its entry gone and starts a new one, which only asks for the next line
        self.assertLessEqual(over.stats["hw_prefetches"], 12 * (entries + 8))


class TestStreamingStores(unittest.TestCase):
    """K02: vmovnrngo* is not the ordered no-read store (S8-01 C1: 12.43 against 156.41 ticks per line)."""

    def per_line(self, op, contexts=1):
        lines = 120
        res, sim, _ = simulate(stream_kernel(lines, near=0, far=0, store=op, contexts=contexts))
        return steady_cycles_per_line(sim, lines, "s", contexts=contexts)

    def test_ngo_store_stream_matches_one_core_rate(self):
        self.assertAlmostEqual(self.per_line("vmovnrngoaps"), 12.43, delta=0.7)
        self.assertAlmostEqual(self.per_line("vmovnrngoapd"), 12.43, delta=0.7)

    def test_ngo_rate_is_a_core_limit_not_a_thread_limit(self):
        # C1: 50.0 ticks per line per thread at four threads, 12.5 per core.
        self.assertAlmostEqual(self.per_line("vmovnrngoaps", contexts=4), 12.5, delta=0.8)

    def test_ordered_no_read_store_keeps_its_measured_stall(self):
        self.assertAlmostEqual(self.per_line("vmovnraps"), 157, delta=3)


class TestLoadAfterStore(unittest.TestCase):
    """The wait of a load after a store depends on the kind of store (0.5.0).

    S8-12 C9 memory chains: with two and four independent load-add-store chains on neighbouring
    lines one update costs 8.56 and 8.30 ticks (two issues plus the four-cycle wait), so a load
    waits after a vector store to another line as well. The S15-68 one-core rows, whose worker
    loop stores and reloads scalars around every kernel call, fit only when a load of another
    line does not wait after a scalar store."""

    WARM = {"memory": {"type": "line_tracking", "cold_level": "l1"}}

    def spacing(self, ins, tag, per=1, iterations=40):
        k = kernel(ins, init={"registers": {"rsi": BASE}}, scenario=self.WARM, memory_default=0)
        res, sim, _ = simulate(k)
        at = helpers.issue_cycles(sim)
        lo, hi = iterations // 4, 3 * iterations // 4
        return (at[(0, "%s%d" % (tag, hi), 0)] - at[(0, "%s%d" % (tag, lo), 0)]) / float((hi - lo) * per)

    def chains(self, unroll, store="vmovaps", iterations=40):
        ins = []
        for it in range(iterations):
            for i in range(unroll):
                ins.append({"id": "a%d" % it if i == 0 else "a%d_%d" % (it, i), "op": "vaddps",
                            "ops": ["zmm%d" % i, "zmm31", {"base": "rsi", "disp": 64 * i}]})
                ins.append({"id": "s%d_%d" % (it, i), "op": store, "ops": [{"base": "rsi", "disp": 64 * i}, "zmm%d" % i]})
        return self.spacing(ins, "a", unroll, iterations)

    def scalar_pairs(self, load_disp, iterations=40):
        ins = []
        for it in range(iterations):
            ins.append({"id": "s%d" % it, "op": "mov", "ops": [{"base": "rsi", "disp": 0, "size": 8}, "rax"]})
            ins.append({"id": "a%d" % it, "op": "mov", "ops": ["rdx", {"base": "rsi", "disp": load_disp, "size": 8}]})
        return self.spacing(ins, "a", 1, iterations)

    def test_one_chain_is_bound_by_the_store_to_load_path(self):
        self.assertAlmostEqual(self.chains(1), 11.0, delta=0.3)       # measured 11.07

    def test_a_load_waits_after_a_vector_store_to_another_line(self):
        self.assertAlmostEqual(self.chains(2), 8.0, delta=0.3)        # measured 8.56
        self.assertAlmostEqual(self.chains(4), 8.0, delta=0.3)        # measured 8.30

    def test_a_load_of_another_line_does_not_wait_after_a_scalar_store(self):
        self.assertAlmostEqual(self.scalar_pairs(0), 4.0, delta=0.3)      # the line just stored: waits
        self.assertAlmostEqual(self.scalar_pairs(128), 2.0, delta=0.3)    # another line: does not

    def test_the_profile_names_the_rule_and_its_evidence(self):
        entry = profile().params["store.load_after_store_interlock_scope"]
        self.assertEqual(entry.value, "vector_store_any_line")
        for word in ("c9.memory.u2", "8.56", "S15-68"):
            self.assertIn(word, entry.source)

    def test_the_two_other_rules_are_alternatives_and_a_fourth_is_refused(self):
        from knc_model.errors import InvalidInput

        def with_rule(rule, tmp):
            path = os.path.join(tmp, "%s.json" % rule)
            with open(path, "w") as f:
                json.dump({"schema": "knc-twin.profile/1", "id": "rule", "version": "1", "kind": "overlay", "description": "test",
                           "parameters": {"store.load_after_store_interlock_scope": {"value": rule, "unit": "rule", "status": "synthetic",
                                                                                     "source": "test"}}}, f)
            return profile(overlays=[path])

        ins = []
        for it in range(40):
            for i in range(2):
                ins.append({"id": "a%d" % it if i == 0 else "a%d_%d" % (it, i), "op": "vaddps",
                            "ops": ["zmm%d" % i, "zmm31", {"base": "rsi", "disp": 64 * i}]})
                ins.append({"id": "s%d_%d" % (it, i), "op": "vmovaps", "ops": [{"base": "rsi", "disp": 64 * i}, "zmm%d" % i]})
        per_update = {}
        with tempfile.TemporaryDirectory() as tmp:
            for rule in ("same_line", "any"):
                k = kernel(ins, init={"registers": {"rsi": BASE}}, scenario=self.WARM, memory_default=0)
                res, sim, _ = simulate(k, with_rule(rule, tmp))
                at = helpers.issue_cycles(sim)
                per_update[rule] = (at[(0, "a30", 0)] - at[(0, "a10", 0)]) / 40.0
            k = kernel(ins, init={"registers": {"rsi": BASE}}, scenario=self.WARM, memory_default=0)
            with self.assertRaises(InvalidInput):
                simulate(k, with_rule("stored_page", tmp))
        self.assertAlmostEqual(per_update["same_line"], 6.0, delta=0.3)   # only the stored line waits: far below the card's 8.56
        self.assertAlmostEqual(per_update["any"], 8.0, delta=0.3)


class TestMemoryLatency(unittest.TestCase):
    """K11 (core part): one idle line fill costs the same with and without a first-level TLB miss."""

    def chase(self, **memory):
        hops = 6
        ins = [{"id": "h%d" % i, "op": "mov", "ops": ["r11", {"base": "r11", "size": 8}]} for i in range(hops)]
        addr = [BASE + 0x200000 * i + 64 * (5 * i) for i in range(hops + 1)]
        mem = [{"addr": addr[i], "u64": [addr[i + 1]]} for i in range(hops)]
        k = kernel(ins, init={"registers": {"r11": addr[0]}, "memory": mem}, scenario=cold(**memory))
        res, sim, _ = simulate(k)
        at = helpers.issue_cycles(sim)
        return (at[(0, "h%d" % (hops - 1), 0)] - at[(0, "h1", 0)]) / float(hops - 2)

    def test_idle_fill_latency_does_not_depend_on_the_tlb_miss(self):
        prof = profile()
        latency = prof.get("latency.memory")
        # S6-03 (4 KiB pages, a TLB miss per hop) 356.5 ticks = 289 ns; S15-29 (2 MiB pages) 292 ns.
        self.assertEqual(latency, 357)
        self.assertAlmostEqual(self.chase(tlb="modeled"), latency, delta=2)
        self.assertAlmostEqual(self.chase(tlb="off"), latency, delta=2)

    def test_two_mib_pages_have_a_documented_first_level_tlb(self):
        self.assertEqual(profile().get("tlb.l1_entries_2m"), 8)   # R01 p.22
        self.assertAlmostEqual(self.chase(tlb="modeled", page_bytes=2097152), profile().get("latency.memory"), delta=2)



class TestAdapterUnit(unittest.TestCase):
    """A01: an adapter cannot know the caller's unit of work. It must say so in words, and a
    prediction made with that default must carry the statement."""

    def converted(self):
        import from_gcc_s
        kd, rows, summary = from_gcc_s.convert(os.path.join(helpers.FIXTURES, "gcc", "x87test.s"), "f", profile=profile())
        return kd

    def test_the_adapter_names_its_default_unit(self):
        from knc_model.kernel import ADAPTER_DEFAULT_UNIT
        unit = self.converted()["unit_of_work"]
        self.assertNotIn("TODO", unit["description"])
        self.assertEqual(unit["description"], ADAPTER_DEFAULT_UNIT)
        self.assertEqual(unit["count"], 1)

    def test_both_adapters_use_the_same_words(self):
        for name in ("from_gcc_s.py", "from_binary.py"):
            with open(os.path.join(helpers.SCRIPTS, name)) as f:
                text = f.read()
            self.assertNotIn("TODO: define the unit", text, name)
            self.assertIn("ADAPTER_DEFAULT_UNIT", text, name)

    def test_a_prediction_says_the_unit_is_the_adapter_default(self):
        from knc_model.cli import main
        from knc_model.kernel import ADAPTER_DEFAULT_UNIT
        k = kernel([{"id": "a", "op": "vaddps", "ops": ["zmm0", "zmm1", "zmm2"]}],
                   unit_of_work={"description": ADAPTER_DEFAULT_UNIT, "count": 1})
        named = kernel([{"id": "a", "op": "vaddps", "ops": ["zmm0", "zmm1", "zmm2"]}])
        said = []
        for kern in (k, named):
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
                path = os.path.join(tmp, "input.json")
                with open(path, "w") as f:
                    json.dump(kern.raw, f)
                out = os.path.join(tmp, "run")
                self.assertEqual(main(["simulate", path, "--out", out]), 0)
                with open(os.path.join(out, "result.json")) as f:
                    result = json.load(f)
            said.append([a for a in result["assumptions"] if "unit of work" in a and "adapter" in a])
        self.assertEqual(len(said[0]), 1, said[0])
        self.assertEqual(said[1], [])


class TestCardBoundFromOneCoreStream(unittest.TestCase):
    """K07: the analytical card scale fed with the twin's own one-core hinted stream. While that stream
    held 8 lines in flight (K04) sixty of them could not reach the card's bandwidth: the estimate was
    compute-bound at 106 GB/s against 188.2 measured."""

    def test_sixty_hinted_streams_are_bound_by_memory(self):
        from knc_model import analytic
        lines = 600
        res, sim, check = simulate(stream_kernel(lines))
        per_line = steady_cycles_per_line(sim, lines, "l")
        est = analytic.card_estimate(profile(), {"units": 60 * 10 ** 6, "bytes_per_unit": 64, "cores": 60,
                                                 "per_core_cycles_per_unit": per_line, "traffic_type": "read_only"})
        row = est["scenarios"][0]
        self.assertEqual(row["binding"], "memory", row)
        self.assertAlmostEqual(row["achieved_bandwidth_gbs_if_total"], 188.2, delta=0.05 * 188.2)


class TestHeldoutCasesWithLocalTables(unittest.TestCase):
    """K19: the w11-div10 kernels divide through vrcp23ps with words captured on the card. The capture
    is a local file that is not part of the skill. Without it the case stopped the whole held-out
    record with an error; its sibling w11-rcp23 was skipped, and recording then overwrote the earlier
    record with the word "skipped"."""

    CASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_native")

    def setUp(self):
        from knc_model import reciprocal_tables
        with open(os.path.join(self.CASES, "w11-div10", "kernels", "n10_t1.json")) as f:
            tables = json.load(f)["numerical_policy"]["reciprocal_tables"]
        if all(os.path.isfile(reciprocal_tables.table_path(d["file"])) for d in tables.values()):
            self.skipTest("the local captures are present: the case runs")

    def test_a_case_without_its_local_tables_is_skipped_with_the_reason(self):
        import validate_heldout
        pred = validate_heldout.predict_case(os.path.join(self.CASES, "w11-div10"))
        self.assertEqual({v["status"] for v in pred["variants"]}, {"skipped"})
        self.assertIn("reciprocal table", pred["variants"][0]["message"])

    def test_recording_keeps_the_record_made_with_the_tables(self):
        import shutil
        import validate_heldout
        for name in ("w11-div10", "w11-rcp23"):
            with tempfile.TemporaryDirectory() as tmp:
                shutil.copytree(os.path.join(self.CASES, name), os.path.join(tmp, name))
                path = os.path.join(tmp, name, "prediction.json")
                with open(path, "rb") as f:
                    before = f.read()
                self.assertIn(b'"ok"', before)
                with contextlib.redirect_stdout(io.StringIO()) as said:
                    rows, card, groups = validate_heldout.compiled_rows(tmp, "card-7120-measured", record=True)
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), before, name)
                self.assertIn("kept", said.getvalue())
                # a skipped variant has no prediction of this engine
                self.assertTrue(rows and all(r["status"] == "skipped" and not r["predicted"] for r in rows), name)

class TestShapeBookkeeping(unittest.TestCase):
    """What the profile calls a validated shape is what the recorded held-out validation shows: the
    figures are those of the record, a shape needs held-out rows, and a kernel of a shape that was
    measured and found outside the bar is told so."""

    RECORD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "heldout_native", "characterization-run", "validation.json")

    def setUp(self):
        self.prof = profile()
        self.cal = self.prof.calibration
        with open(self.RECORD, encoding="utf-8") as f:
            self.record = json.load(f)

    def errors(self, entry):
        """Held-out errors of the rows a shape entry names (rows: characterization rows; case: a compiled case)."""
        out = []
        for r in self.record["rows"]:
            mine = r["name"] in entry.get("rows", ()) or (entry.get("case") and r.get("case") == entry["case"])
            if not mine or r["class"] != "held_out":
                continue
            for t, m in r["measured"].items():
                p = (r.get("predicted") or {}).get("A", {}).get(t)
                if t.startswith("threads_") and m is not None and p is not None:
                    out.append(100.0 * (p / m - 1))
        return out

    def test_the_record_is_of_this_profile(self):
        self.assertEqual(self.record["profile"]["hash"], self.prof.hash)
        self.assertIn(self.prof.hash[:8], self.cal["statement"])

    def test_the_shape_figures_are_those_of_the_record(self):
        import statistics
        shapes = dict(self.cal["validated_shapes"])
        shapes.update(self.cal["not_validated_shapes"])
        self.assertGreaterEqual(len(shapes), 9)
        for name, entry in shapes.items():
            errs = self.errors(entry)
            self.assertEqual(len(errs), entry["points"], name)
            if errs:
                self.assertAlmostEqual(statistics.median(abs(e) for e in errs), entry["median_abs_error_pct"], delta=0.051, msg=name)
                self.assertAlmostEqual(max(abs(e) for e in errs), entry["worst_abs_error_pct"], delta=0.051, msg=name)

    def test_a_validated_shape_has_held_out_rows_inside_the_bar(self):
        for name, entry in self.cal["validated_shapes"].items():
            self.assertGreater(entry["points"], 0, name)
            self.assertLessEqual(entry["median_abs_error_pct"], 10.0, name)
        self.assertNotIn("x87_sparse_rows_memory_stream", self.cal["validated_shapes"])     # its eight rows calibrate since 0.5.0
        self.assertEqual(self.cal["not_validated_shapes"]["x87_sparse_rows_memory_stream"]["points"], 0)

    def test_the_headline_counts_are_those_of_the_record(self):
        bar = self.record["decision_bar"]
        held = [r for r in self.record["rows"] if r["class"] == "held_out" and r["status"] == "ok" and r.get("suite") in ("characterization", "compiled")]
        self.assertEqual(self.cal["held_out_validation_cases"], len(held))
        for figure in ("%d held-out compiled rows" % bar["held_out_compiled_rows"], "median error %.1f%%" % bar["median_abs_error_pct"],
                       "%d of %d" % (bar["right_winner"], bar["pairs_over_5pct"])):
            self.assertIn(figure, self.cal["statement"])

    def test_a_kernel_of_a_measured_but_not_validated_shape_is_told_what_was_found(self):
        from knc_model.cli import memory_result_class
        for shape, word in (("x87_sparse_rows_l1", "17.9"), ("x87_sparse_rows_memory_stream", "calibration")):
            k = kernel([{"id": "n", "op": "add", "ops": ["rax", "rax"]}], provenance={"shape": shape})
            rc = memory_result_class("simulate", k, self.prof)
            self.assertEqual(rc["class"], "unvalidated_scenario_estimate")
            self.assertEqual(rc["shape"], shape)
            self.assertTrue(any(word in r for r in rc["reasons"]), rc["reasons"])
        k = kernel([{"id": "n", "op": "add", "ops": ["rax", "rax"]}], provenance={"shape": "never_measured"})
        rc = memory_result_class("simulate", k, self.prof)
        self.assertTrue(any("no held-out validation" in r for r in rc["reasons"]), rc["reasons"])


class TestNoHostPaths(unittest.TestCase):
    """K23: two files named a file by its place in one user's home directory: a test looked for the
    project's lint tool there (and failed on any other machine that has the K1OM compiler), and the
    object-file fixture carried the build path of its source in a string constant. A skill file names
    nothing outside the skill except through an environment variable or a path relative to itself."""

    HOME = (rb"[A-Za-z]:[\\/]+Users[\\/]", rb"/cygdrive/[a-z]/Users/", rb"/home/[A-Za-z0-9_.-]+/", rb"/Users/[A-Za-z0-9_.-]+/")

    def test_no_file_of_the_skill_names_a_home_directory(self):
        import re
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pattern = re.compile(b"|".join(self.HOME))
        found = []
        for folder, folders, files in os.walk(root):
            folders[:] = [d for d in folders if d not in ("__pycache__", ".git", "knc-twin-runs")]
            for name in files:
                path = os.path.join(folder, name)
                with open(path, "rb") as f:
                    m = pattern.search(f.read())
                if m:
                    found.append("%s: %r" % (os.path.relpath(path, root), m.group(0)))
        self.assertEqual(found, [])

    def test_the_object_fixture_still_converts(self):
        import from_binary
        obj = helpers.fixture(os.path.join("binary", "knc_spmv.o"))
        with open(helpers.fixture(os.path.join("binary", "knc_spmv.dis"))) as f:
            k, rows, summary = from_binary.Converter(obj, f.read()).convert("knc_spmv", profile=profile())
        self.assertTrue(all(summary["complete"][c] for c in ("parser", "isa", "functional", "timing")))
        text = b"".join(bytes.fromhex(m["hex"]) for m in k["init"]["memory"] if "hex" in m)
        self.assertIn(b"ComputeSPMV_ref.cpp", text)        # the assert's file name is still a string of the object


class TestDataDirectiveSeparator(unittest.TestCase):
    """K24 (found by the gcc_knc ticket S15-13): the assembly adapter read a data directive only when a
    space followed its name. GCC writes a tab (".long<TAB>1065353216"), so every constant of a compiler
    file came out empty and a rip-relative load of it read zero."""

    SOURCE = "\n".join([
        "\t.text", "\t.globl\tf", "\t.type\tf, @function", "f:",
        "\tvbroadcastss\t.LC0(%rip), %zmm0", "\tret", "\t.size\tf, .-f",
        "\t.section\t.rodata.cst4,\"aM\",@progbits,4", "\t.align 4", ".LC0:", "\t.long\t1065353216",
        "\t.section\t.rodata", ".LC1:", "\t.quad\t4607182418800017408", "\t.value\t7", "\t.byte\t9, 10",
        "\t.string\t\"ab\"", "\t.zero\t2", "\t.double\t0.5", ".LC2:", "\t.long 3",
        "table:", "\t.quad\tf", "\t.long\t.L4-.L5", "\t.quad\t5", ""])

    def setUp(self):
        import from_gcc_s
        self.adapter = from_gcc_s
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "tabs.s")
        with open(self.path, "w", newline="\n") as f:
            f.write(self.SOURCE)

    def tearDown(self):
        self.dir.cleanup()

    def test_a_directive_followed_by_a_tab_is_read(self):
        import struct
        functions, order, data, raw = self.adapter.parse_file(self.path)
        self.assertEqual(bytes(data[".LC0"]), struct.pack("<I", 1065353216))
        self.assertEqual(bytes(data[".LC1"]), struct.pack("<QHBB", 4607182418800017408, 7, 9, 10) + b"ab\0" + bytes(2) + struct.pack("<d", 0.5))
        self.assertEqual(bytes(data[".LC2"]), struct.pack("<I", 3))       # a space still works
        # an address or a difference of labels has no value here: zero bytes of the right width, and it is recorded
        self.assertEqual(bytes(data["table"]), struct.pack("<QIQ", 0, 0, 5))
        self.assertEqual(data.symbolic, {"table": ["f", ".L4-.L5"]})

    def test_a_rip_relative_constant_of_a_compiler_file_has_its_value(self):
        from knc_model.kernel import Kernel
        from knc_model import functional
        kd, rows, summary = self.adapter.convert(self.path, "f", profile=profile())
        self.assertEqual(kd["provenance"]["unresolved_symbols"], [])
        self.assertTrue(kd["init"]["memory"], "the constant's bytes are placed in memory")
        kd["expected"] = {"registers": {"0": {"zmm0": {"f32": [1.0] * 16}}}}
        interp, steps, check = functional.run_functional(Kernel(kd, None))
        self.assertEqual(check["status"], "ok", check["mismatches"][:1])


class TestEightLaneCompletionMask(unittest.TestCase):
    """K25 (found by the gcc_knc ticket S15-13): the eight-lane gathers and scatters (vgatherdpd,
    vpgatherdq, vscatterdpd, vpscatterdq) use mask bits 7:0 and zero bits 15:8 when they finish (ISA
    reference pp.298, 487, 596, 533). The twin cleared only the completed lanes, so a mask set by kxnor
    (all sixteen bits) never reached zero and the jknzd loop ran until the step budget."""

    def _loop(self, op, operands, init, expected):
        from knc_model import functional
        text = "kxnor %%k1, %%k1\n1:\n%s %s\njknzd 1b, %%k1" % (op, operands)
        k = kernel(None, init=init, streams=[{"context": 0, "asm": text}], expected=expected, max_steps=64)
        interp, steps, check = functional.run_functional(k)
        return interp, check

    def test_gathers_of_eight_lanes_end_their_loop(self):
        idx = [0, 1, 2, 3, 8, 9, 10, 11] + [0x7FFFFFF] * 8          # two lines; the upper eight indices are never used
        for op, key in (("vgatherdpd", "u64"), ("vpgatherdq", "u64")):
            interp, check = self._loop(op, "(%rsi,%zmm30,8), %zmm0{%k1}",
                                       {"registers": {"rsi": "0x4000", "zmm30": {"u32": idx}},
                                        "memory": [{"addr": "0x4000", "u64": list(range(100, 116))}]},
                                       {"registers": {"0": {"k1": 0}}})
            self.assertEqual(check["status"], "ok", (op, check))
            cx = interp.contexts[0]
            self.assertEqual(cx.k["k1"], 0, op)
            got = [cx.zmm["zmm0"][2 * i] | (cx.zmm["zmm0"][2 * i + 1] << 32) for i in range(8)]
            self.assertEqual(got, [100, 101, 102, 103, 108, 109, 110, 111], op)
            self.assertEqual(len([ev for ev in interp.traces[0] if ev.insn.op == op]), 2, op)   # one execution per line

    def test_scatters_of_eight_lanes_end_their_loop(self):
        idx = [0, 1, 2, 3, 8, 9, 10, 11] + [0x7FFFFFF] * 8
        for op in ("vscatterdpd", "vpscatterdq"):
            interp, check = self._loop(op, "%zmm0, (%rsi,%zmm30,8){%k1}",
                                       {"registers": {"rsi": "0x4000", "zmm30": {"u32": idx}, "zmm0": {"u32": [v for i in range(1, 9) for v in (i, 0)]}},
                                        "memory": [{"addr": "0x4000", "u64": [0] * 16}]},
                                       {"registers": {"0": {"k1": 0}},
                                        "memory": [{"addr": "0x4000", "u64": [1, 2, 3, 4, 0, 0, 0, 0, 5, 6, 7, 8, 0, 0, 0, 0]}]})
            self.assertEqual(check["status"], "ok", (op, check))
            self.assertEqual(interp.contexts[0].k["k1"], 0, op)

    def test_sixteen_lane_forms_keep_every_pending_bit(self):
        idx = [0, 1, 2, 3] + [16, 17, 18, 19] * 3
        from knc_model import functional
        k = kernel(None, init={"registers": {"k1": 0xFFFF, "rsi": "0x4000", "zmm30": {"u32": idx}}, "memory": [{"addr": "0x4000", "u32": list(range(64))}]},
                   streams=[{"context": 0, "asm": "vgatherdps (%rsi,%zmm30,4), %zmm0{%k1}"}])
        interp, steps, check = functional.run_functional(k)
        self.assertEqual(interp.contexts[0].k["k1"], 0xFFF0)        # one line done, twelve lanes pending


class TestExpectedMemoryOfSixteenQuadwords(unittest.TestCase):
    """K26 (found while testing K25): the comparison of expected values guessed from the length of a list
    whether it held the sixteen 32-bit lanes of a register. An expected memory block of exactly sixteen
    64-bit values was therefore paired up a second time: a correct result was reported as a mismatch, and
    the upper eight values were never compared."""

    def _check(self, key, values, expected):
        from knc_model import functional
        k = kernel([{"id": "n", "op": "add", "ops": ["rax", "rax"]}],
                   init={"memory": [{"addr": "0x4000", key: values}]}, expected={"memory": [{"addr": "0x4000", key: expected}]})
        return functional.run_functional(k)[2]

    def test_sixteen_values_that_are_right_match(self):
        self.assertEqual(self._check("u64", list(range(1, 17)), list(range(1, 17)))["status"], "ok")
        doubles = [float(i) + 0.5 for i in range(16)]
        self.assertEqual(self._check("f64", doubles, doubles)["status"], "ok")

    def test_a_wrong_value_in_the_upper_half_is_found(self):
        wrong = list(range(1, 17))
        wrong[12] = 99
        check = self._check("u64", list(range(1, 17)), wrong)
        self.assertEqual([m["where"] for m in check["mismatches"]], ["mem[0x4000][12]"])
        doubles = [float(i) for i in range(16)]
        check = self._check("f64", doubles, doubles[:15] + [-1.0])
        self.assertEqual([m["where"] for m in check["mismatches"]], ["mem[0x4000][15]"])

    def test_a_register_is_still_compared_as_eight_quadwords(self):
        from knc_model import functional
        k = kernel([{"id": "n", "op": "add", "ops": ["rax", "rax"]}],
                   init={"registers": {"zmm3": {"u32": [v for i in range(1, 9) for v in (i, 0)]}}},
                   expected={"registers": {"0": {"zmm3": {"u64": list(range(1, 9))}}}})
        self.assertEqual(functional.run_functional(k)[2]["status"], "ok")


class TestIntegerMultiplyIsNotPipelined(unittest.TestCase):
    """K27 (recorded against 0.4.0 in the project's notes, not in the skill): a scalar imul had its
    documented latency of 10 and no limit on how many could be in flight. The Xeon Phi 7120 measured
    9.06 to 9.08 timer ticks per multiply for one dependent chain and the same for eight independent
    chains (S12-21 phase 1: 64 unrolled imul per iteration, one context, siblings idle, three samples
    all between 9.057 and 9.094). The twin gave 10.00 for the chain and 2.03 for the eight chains."""

    # ticks per multiply: (bits, operand, chains) -> median of three samples
    MEASURED = {(32, "register", 1): 9.062066, (32, "register", 8): 9.073468, (32, "memory", 1): 9.063495, (32, "memory", 8): 9.070754,
                (64, "register", 1): 9.074920, (64, "register", 8): 9.068290, (64, "memory", 1): 9.080660, (64, "memory", 8): 9.068793}

    def per_multiply(self, bits, operand, chains, contexts=1, iterations=6):
        regs = ["r8", "r9", "r10", "r11", "r12", "r13", "rax", "rcx"] if bits == 64 else ["r8d", "r9d", "r10d", "r11d", "r12d", "r13d", "eax", "ecx"]
        source = ("%rdx" if bits == 64 else "%edx") if operand == "register" else "(%rsi)"
        lines = ["1:"] + ["imul%s %s, %%%s" % ("q" if bits == 64 else "l", source, regs[i % chains]) for i in range(64)] + ["decq %rdi", "jnz 1b"]
        init = {"registers": dict({"rdi": iterations, "rdx": 3, "rsi": "0x8000"}, **{r: 1 for r in ("r8", "r9", "r10", "r11", "r12", "r13", "rax", "rcx")}),
                "memory": [{"addr": "0x8000", "u64": [3]}]}
        streams = [{"context": c, "asm": "\n".join(lines)} for c in range(contexts)]
        scenario = {"memory": {"type": "fixed_level", "level": "l1"}, "branch": {"type": "all_predicted"}}
        short = simulate(kernel(None, streams=streams, init=init, scenario=scenario))[0]
        init["registers"]["rdi"] = 2 * iterations
        long = simulate(kernel(None, streams=streams, init=init, scenario=scenario))[0]
        return (long["completion_cycles"] - short["completion_cycles"]) / float(64 * iterations * contexts)

    def test_the_eight_measured_rows(self):
        for (bits, operand, chains), ticks in sorted(self.MEASURED.items()):
            twin = self.per_multiply(bits, operand, chains)
            self.assertLess(abs(twin - ticks) / ticks, 0.02, "%d-bit %s, %d chain(s): twin %.3f, card %.3f" % (bits, operand, chains, twin, ticks))

    def test_independent_chains_gain_nothing(self):
        one, eight = self.per_multiply(32, "register", 1), self.per_multiply(32, "register", 8)
        self.assertLess(abs(eight - one) / one, 0.01)

    def test_the_parameters_say_where_they_come_from(self):
        prof = profile()
        for name in ("latency.scalar_imul", "occupancy.scalar_imul"):
            p = prof.param(name)
            self.assertEqual((p.value, p.status), (9, "measured"), name)
            self.assertIn("S12-21", p.source)
        self.assertIn("sibling", prof.param("occupancy.scalar_imul").note)
        self.assertEqual((prof.param("imul.stalls_context").value, prof.param("imul.stalls_context").status), (True, "assumed"))
        common = profile("knc-common")      # the documented profile keeps the documented 10 and says what it assumes
        self.assertEqual((common.param("latency.scalar_imul").value, common.param("latency.scalar_imul").status), (10, "documented"))
        self.assertEqual((common.param("occupancy.scalar_imul").value, common.param("occupancy.scalar_imul").status), (10, "assumed"))

    def test_what_else_the_context_does_meanwhile_is_a_stated_assumption_with_a_switch(self):
        adds = "\n".join("addl $1, %%%s" % r for r in ("r8d", "r9d", "r10d", "r11d", "r12d", "r13d", "r14d", "r15d"))
        k = kernel(None, streams=[{"context": 0, "asm": "imull %edx, %eax\n" + adds}], init={"registers": {"rax": 1, "rdx": 3}},
                   scenario={"memory": {"type": "fixed_level", "level": "l1"}})
        res, sim, _ = simulate(k)
        self.assertGreaterEqual(res["completion_cycles"], 9 + 4)          # the eight adds wait for the multiply
        self.assertTrue(any("imul.stalls_context: assumed, not measured" in a for a in sim.assumptions), sim.assumptions)
        d = tempfile.mkdtemp(prefix="knc-twin-imul-")
        overlay = os.path.join(d, "overlay.json")
        with open(overlay, "w") as f:
            json.dump({"schema": "knc-twin.profile/1", "id": "overlay-imul-overlaps", "version": "0.5.0", "kind": "overlay", "synthetic": False,
                       "description": "sensitivity: the other instructions of a context issue while its multiply runs", "native_measurement_ids": [],
                       "parameters": {"imul.stalls_context": {"value": False, "unit": "boolean", "status": "assumed", "source": "sensitivity"}}}, f)
        res2, sim2, _ = simulate(k, profile(overlays=[overlay]))
        self.assertLessEqual(res2["completion_cycles"], 10)               # the adds issue while the multiply runs
        self.assertTrue(any("imul.stalls_context is off" in a for a in sim2.assumptions), sim2.assumptions)

    def test_two_contexts_share_the_multiplier_and_the_result_says_it_is_assumed(self):
        k = kernel(None, streams=[{"context": c, "asm": "imull %edx, %eax\nimull %edx, %ecx"} for c in (0, 1)],
                   init={"registers": {"rax": 1, "rcx": 1, "rdx": 3}}, scenario={"memory": {"type": "fixed_level", "level": "l1"}})
        res, sim, _ = simulate(k)
        self.assertTrue(any("sibling contexts" in a and "not measured" in a for a in sim.assumptions), sim.assumptions)
        self.assertLess(abs(self.per_multiply(32, "register", 8, contexts=2) - 9.0), 0.2)      # per multiply of the core: no gain

    def test_the_lower_bound_knows_the_multiplier(self):
        from knc_model import bounds, functional
        k = kernel(None, streams=[{"context": 0, "asm": "\n".join("imull %%edx, %%%s" % r for r in ("eax", "ecx", "r8d", "r9d") * 4)}],
                   init={"registers": {"rax": 1, "rcx": 1, "r8": 1, "r9": 1, "rdx": 3}}, scenario={"memory": {"type": "fixed_level", "level": "l1"}})
        res, sim, _ = simulate(k)
        b = bounds.trace_bounds(k, profile(), functional.run_functional(k)[0].traces, lambda t: None)
        self.assertGreaterEqual(b["lower_bound_cycles"], 16 * 9 - 9)
        self.assertLessEqual(b["lower_bound_cycles"], res["completion_cycles"])


class TestWarmLinesThatDoNotFit(unittest.TestCase):
    """K28 (recorded against 0.4.0 in the project's notes, S15-52: "warm ranges do not stop store misses on
    the scatter target"). The declarations were honoured, but the lines could not stay: the kernel's 1024
    buckets start 32 KiB apart, which puts their first lines into one first-level set and two second-level
    sets, and a set holds eight lines. The twin dropped the rest without a word and charged a memory miss
    per key (365.8 cycles per key against 75 on the card, whose pointers are spread after the first keys)."""

    def stores(self, stride, lines=64, level="l2", ranges=None):
        base = 0x48000000
        warm = ranges or [{"start": "0x%x" % (base + i * stride), "end": "0x%x" % (base + i * stride + 64), "level": level} for i in range(lines)]
        k = kernel(None, streams=[{"context": 0, "asm": "1:\nmovl %%ecx, (%%rdi)\naddq $%d, %%rdi\ndecq %%rsi\njnz 1b" % stride}],
                   init={"registers": {"rdi": "0x%x" % base, "rsi": lines, "rcx": 7}},
                   scenario={"memory": {"type": "line_tracking", "cold_level": "memory", "warm": warm}, "branch": {"type": "all_predicted"}},
                   memory_default=0)
        res, sim, _ = simulate(k)
        return res["memory"], [a for a in sim.assumptions if "declared warm" in a]

    def test_lines_that_fit_are_counted_and_nothing_is_said(self):
        memory, said = self.stores(64)
        self.assertEqual(memory["warm_lines"], {"declared": 64, "in_l1": 0, "in_l2_only": 64, "not_resident": 0})
        self.assertEqual(memory["stats"]["memory"], 0)
        self.assertEqual(said, [])

    def test_lines_that_share_a_set_are_reported(self):
        memory, said = self.stores(32768)                 # two second-level sets, eight lines each
        self.assertEqual(memory["warm_lines"], {"declared": 64, "in_l1": 0, "in_l2_only": 16, "not_resident": 48})
        self.assertGreaterEqual(memory["stats"]["memory"], 48)     # and each fill pushes out a line that had stayed
        self.assertEqual(len(said), 1)
        self.assertIn("48 of the 64 lines declared warm", said[0])
        self.assertIn("set", said[0])
        self.assertIn("start in memory", said[0])

    def test_more_first_level_lines_than_the_first_level_holds(self):
        base = 0x48000000
        memory, said = self.stores(64, lines=600, ranges=[{"start": "0x%x" % base, "end": "0x%x" % (base + 600 * 64), "level": "l1"}])
        self.assertEqual(memory["warm_lines"], {"declared": 600, "in_l1": 512, "in_l2_only": 88, "not_resident": 0})
        self.assertEqual(len(said), 1)
        self.assertIn("88 of the 600 lines declared warm in the first-level cache", said[0])
        self.assertIn("second level", said[0])

    def test_a_line_named_twice_counts_once(self):
        base = 0x48000000
        memory, said = self.stores(64, lines=4, ranges=[{"start": "0x%x" % base, "end": "0x%x" % (base + 256), "level": "l2"},
                                                         {"start": "0x%x" % (base + 4), "end": "0x%x" % (base + 8), "level": "l2"}])
        self.assertEqual(memory["warm_lines"]["declared"], 4)


class TestAStoreToALineFromMemorySaysWhatItAssumes(unittest.TestCase):
    """K29 (found while tracing K28): a store to a line outside the first level holds its thread until
    the line has arrived. The card measured that for lines in the second-level cache (S6-03
    l2.store_normal, 23.39 ticks per store). The twin applies the same rule to a line that comes from
    memory, where it costs the whole memory latency per store and was never measured, and it said
    nothing about that."""

    SAID = "for a line that comes from memory this is an extension"

    def said(self, warm_level=None, overlays=None, scale="core"):
        base, stride = 0x48000000, 4096
        memory = {"type": "line_tracking", "cold_level": "memory", "page_bytes": 2097152}
        if warm_level:
            memory["warm"] = [{"start": "0x%x" % base, "end": "0x%x" % (base + 8 * stride), "level": warm_level}]
        stream = {"context": 0, "asm": "1:\nmovl %%ecx, (%%rdi)\naddq $%d, %%rdi\ndecq %%rsi\njnz 1b" % stride}
        if scale != "core":
            stream["core"] = 0
        k = kernel(None, streams=[stream], init={"registers": {"rdi": "0x%x" % base, "rsi": 8, "rcx": 7}},
                   scenario={"memory": memory, "branch": {"type": "all_predicted"}}, memory_default=0)
        if scale == "core":
            res, sim, _ = simulate(k, profile(overlays=overlays or []))
            return res, [a for a in sim.assumptions if self.SAID in a]
        from knc_model import functional, multicore
        from knc_model.util import resource_path
        prof = profile(overlays=[resource_path("profiles", "ring-7120.json"), resource_path("profiles", "state-turbo-on.json")] + (overlays or []))
        interp, _, _ = functional.run_functional(k)
        pred, assumptions, _, _ = multicore.simulate(k, prof, interp.traces, scale, None, None)
        return pred, [a for a in assumptions if self.SAID in a]

    def test_a_store_to_a_line_from_memory_states_the_extension(self):
        res, said = self.said()
        self.assertEqual(len(said), 1, said)
        self.assertIn("l1.store_miss_stalls_context", said[0])
        self.assertIn("not measured", said[0])
        self.assertGreater(res["completion_cycles"], 8 * 300)          # eight fills, one after the other

    def test_a_store_to_a_second_level_line_is_the_measured_case(self):
        res, said = self.said(warm_level="l2")
        self.assertEqual(said, [])
        self.assertLess(res["completion_cycles"], 8 * 40)

    def test_nothing_is_said_when_stores_do_not_wait(self):
        d = tempfile.mkdtemp(prefix="knc-twin-store-")
        path = os.path.join(d, "overlay.json")
        with open(path, "w") as f:
            json.dump({"schema": "knc-twin.profile/1", "id": "overlay-stores-do-not-wait", "version": "0.5.0", "kind": "overlay", "synthetic": False,
                       "description": "sensitivity: a store does not wait for its line", "native_measurement_ids": [],
                       "parameters": {"l1.store_miss_stalls_context": {"value": False, "unit": "boolean", "status": "assumed", "source": "sensitivity"}}}, f)
        res, said = self.said(overlays=[path])
        self.assertEqual(said, [])
        self.assertLess(res["completion_cycles"], 8 * 300)

    def test_the_same_is_said_on_several_cores(self):
        pred, said = self.said(scale="unit")
        self.assertEqual(len(said), 1, said)


class TestOneVersionStatement(unittest.TestCase):
    """D01: the documents stated four different engine versions (SKILL.md 0.4.0, README.md 0.3.0,
    TEST_RESULTS.md 0.3.1 with 154 tests, CAPABILITY_REPORT.md 0.3). Every document that says which
    engine it describes must name the engine that is installed with it."""

    VERSION = r"(\d+(?:\.\d+)+)"
    STATEMENTS = [("SKILL.md", r"^Engine version: %s\.$"),
                  ("README.md", r"^Status: engine %s\. "),
                  ("CAPABILITY_REPORT.md", r"^# Capability and acceptance-gap report, knc-twin %s$"),
                  ("TEST_RESULTS.md", r"^# Test results, knc-twin %s$"),
                  ("references/handoff-prompt.md", r"^# Prompt for an agent that is handed knc-twin %s$"),
                  ("references/handoff-prompt.md", r"^You have the `knc-twin` skill, version %s "),
                  ("references/validation.md", r"^\*\*Status \(%s,"),
                  ("references/multicore-design.md", r"^Engine %s\. "),
                  ("references/card-validation.md", r"\(engine %s\)")]

    def test_every_document_names_the_installed_engine(self):
        import re
        from knc_model import ENGINE_VERSION
        from knc_model.util import resource_path
        stated = {}
        for name, pattern in self.STATEMENTS:
            with open(resource_path(*name.split("/")), encoding="utf-8") as f:
                found = re.findall(pattern % self.VERSION, f.read(), re.M)
            self.assertEqual(len(found), 1, "%s: %r found %d times" % (name, pattern, len(found)))
            stated["%s: %s" % (name, pattern)] = found[0]
        self.assertEqual(stated, {k: ENGINE_VERSION for k in stated})

    def test_the_test_results_state_the_tests_the_suite_has(self):
        import collections
        import re
        from knc_model.util import resource_path
        with open(resource_path("TEST_RESULTS.md"), encoding="utf-8") as f:
            text = f.read()
        suite = unittest.defaultTestLoader.discover(os.path.dirname(os.path.abspath(__file__)), pattern="test_*.py")
        modules = collections.Counter()

        def count(tests):
            for t in tests:
                if isinstance(t, unittest.TestSuite):
                    count(t)
                else:
                    modules[type(t).__module__] += 1
        count(suite)
        self.assertEqual(re.findall(r"selftest`: (\d+) tests", text), [str(sum(modules.values()))])
        listed = re.search(r"Per module: (.*?)\.\s*\n- ", text, re.S)
        self.assertTrue(listed, "TEST_RESULTS.md lists the tests per module")
        self.assertEqual({m: int(n) for m, n in re.findall(r"(test_\w+) (\d+)", listed.group(1))}, dict(modules))


class TestWhatAPublicCopyNeeds(unittest.TestCase):
    """The skill is published under the Apache License 2.0, as the project's README states. A copy that
    leaves the project carries the licence and the notices of the outside work it holds in compiled form,
    and holds nothing whose licence does not fit."""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding="utf-8") as f:
            return f.read()

    def test_the_licence_and_the_notices_travel_with_the_skill(self):
        head = self.read("LICENSE")[:400]
        self.assertIn("Apache License", head)
        self.assertIn("Version 2.0", head)
        # HPCG's reference kernels are here in compiled form: its licence asks for its notice beside them
        self.assertIn("HPCG", self.read("THIRD-PARTY.md"))
        self.assertIn("Redistribution", self.read("licenses", "HPCG-3.1-COPYRIGHT.txt"))
        # claude.ai refuses a skill whose SKILL.md front matter holds any key outside this set
        front = self.read("SKILL.md").split("---")[1]
        keys = {line.split(":")[0] for line in front.strip().splitlines() if line[:1].strip()}
        self.assertLessEqual(keys, {"name", "description", "license", "compatibility", "metadata", "allowed-tools"})
        self.assertIn("license", keys)

    def test_no_record_compiled_from_gpl_code(self):
        """`fixtures/boinc_gravity_region.json` was a region of the MilkyWay@home N-body client as built for
        the card: GPL-3.0-or-later code, which a copy under the Apache licence does not carry."""
        found = []
        for top in ("fixtures", os.path.join("tests", "heldout_native"), os.path.join("tests", "trial")):
            for folder, folders, files in os.walk(os.path.join(self.ROOT, top)):
                for name in files:
                    path = os.path.join(folder, name)
                    with open(path, "rb") as f:
                        data = f.read().lower()
                    if b"milkyway" in data or b"nbgravity" in data:
                        found.append(os.path.relpath(path, self.ROOT))
        self.assertEqual(found, [])


class TestClockCalls(unittest.TestCase):
    """K30: four places took the time with datetime.utcnow(), which Python 3.12 reports as deprecated on
    every run (a warning on stderr of every command) and a later Python removes."""

    def test_no_script_uses_the_deprecated_call(self):
        from knc_model.util import resource_path
        found = []
        for folder in ("scripts", os.path.join("scripts", "knc_model"), "examples", "tests"):
            d = resource_path(folder)
            for name in sorted(os.listdir(d)):
                if name.endswith(".py") and name != os.path.basename(__file__):
                    with open(os.path.join(d, name), encoding="utf-8") as f:
                        if "utcnow(" in f.read():
                            found.append(os.path.join(folder, name))
        self.assertEqual(found, [])

    def test_the_stamps_keep_their_form_and_raise_no_warning(self):
        import re
        import warnings
        from knc_model import util
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            iso, stamp = util.utc_now_iso(), util.utc_stamp()
        self.assertRegex(iso, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertRegex(stamp, r"^\d{8}T\d{6}Z$")
        self.assertEqual(re.sub(r"[-:]", "", iso)[:11], stamp[:11])     # the same clock, to the hour


if __name__ == "__main__":
    unittest.main()
