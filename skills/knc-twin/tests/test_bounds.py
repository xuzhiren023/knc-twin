"""Bounds on cases with independently known answers."""
import json
from pathlib import Path
import unittest

import helpers
from helpers import kernel, profile, simulate
from knc_model import bounds, functional, timing
from knc_model.kernel import load_kernel
from knc_model.errors import MissingParameter, Unsupported
from knc_model.trace import static_trace


def assume_list():
    out = []
    return out, (lambda t: out.append(t) if t not in out else None)


class TestLoopBounds(unittest.TestCase):
    def test_recurrence_one_accumulator(self):
        k = load_kernel(helpers.fixture("reduce_1acc.json"))
        notes, assume = assume_list()
        res = bounds.loop_bounds(k, profile(), assume)
        # one vaddps per iteration feeding itself: RecMII = 4/1; body 4 instrs -> 2 issue events -> ResMII 4
        self.assertEqual(res["rec_mii"], "4")
        self.assertEqual(res["res_mii"], 4)
        self.assertEqual(res["mii_cycles_per_iteration"], 4)
        self.assertEqual(res["iteration_critical_path_cycles"], 4)
        recs = res["per_context"]["0"]["recurrences"]
        self.assertTrue(any(r["from"] == "ld" and r["to"] == "ld" and r["latency"] == 4 and r["distance"] == 1 for r in recs))

    def test_two_accumulators_are_resource_bound(self):
        k = load_kernel(helpers.fixture("reduce_2acc.json"))
        notes, assume = assume_list()
        res = bounds.loop_bounds(k, profile(), assume)
        self.assertEqual(res["rec_mii"], "4", "each chain still has a 4-cycle recurrence per iteration")
        self.assertEqual(res["res_mii"], 6, "5 instructions, 3 V-eligible -> 3 issue events x 2-cycle spacing")
        self.assertEqual(res["binding"], "resources")
        # per vector: 3 cycles vs 4 for one accumulator
        self.assertLess(res["mii_cycles_per_iteration"] / 2.0, 4)

    def test_simulation_never_beats_bound(self):
        for name in ("reduce_1acc.json", "reduce_2acc.json", "saxpy_loop.json"):
            k = load_kernel(helpers.fixture(name))
            notes, assume = assume_list()
            lb = bounds.loop_bounds(k, profile(), assume)
            res, _, _ = simulate(k)
            trips = k.loop["trip_count"]
            self.assertGreaterEqual(res["completion_cycles"], lb["mii_cycles_per_iteration"] * trips, name)

    def test_critical_path_vs_ii(self):
        k = load_kernel(helpers.fixture("saxpy_loop.json"))
        notes, assume = assume_list()
        res = bounds.loop_bounds(k, profile(), assume)
        self.assertEqual(res["iteration_critical_path_cycles"], 5 + 4 + 1, "plain load 5 -> fma 4 -> store")
        self.assertEqual(res["rec_mii_ceiling"], 1, "only the induction variables are loop-carried")
        self.assertEqual(res["mii_cycles_per_iteration"], 8)


class TestTraceBounds(unittest.TestCase):
    def test_issue_and_spacing_terms(self):
        k = kernel([{"op": "vaddps", "ops": ["zmm%d" % i, "zmm20", "zmm21"]} for i in range(6)])
        interp, _, _ = functional.run_functional(k)
        notes, assume = assume_list()
        res = bounds.trace_bounds(k, profile(), interp.traces, assume)
        self.assertEqual(res["terms"]["core_issue_events"], 6)
        self.assertEqual(res["terms"]["per_context_issue_spacing"], 11)
        self.assertEqual(res["lower_bound_cycles"], 11)
        sim, _, _ = simulate(k)
        self.assertEqual(sim["issue_span_cycles"], 11, "independent ops meet the spacing bound exactly")

    def test_critical_path_term(self):
        k = kernel([{"op": "vaddps", "ops": ["zmm0", "zmm1", "zmm2"]}, {"op": "vaddps", "ops": ["zmm3", "zmm0", "zmm2"]}, {"op": "vaddps", "ops": ["zmm4", "zmm3", "zmm2"]}])
        interp, _, _ = functional.run_functional(k)
        notes, assume = assume_list()
        res = bounds.trace_bounds(k, profile(), interp.traces, assume)
        self.assertEqual(res["terms"]["dependency_critical_path"], 12)
        self.assertEqual(res["binding_term"], "dependency_critical_path")

    def test_rslf_horner_stack_dependencies(self):
        # Instruction sequence from real_k0/block_patched; zero coefficients
        # suffice for this straight-line dependency regression. No field data
        # or adapter provenance is needed in the portable test.
        instructions = [
            {'op': 'flds', 'ops': [{'base': 'rdi'}]},
            {'op': 'flds', 'ops': [{'disp': 7296, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7360, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7424, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7488, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7552, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7616, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7680, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7744, 'symbol': '.rodata'}]},
            {'op': 'fmulp', 'ops': ['st(2)', 'st']},
            {'op': 'flds', 'ops': [{'disp': 8320, 'symbol': '.rodata'}]},
            {'op': 'fmul', 'ops': ['st', 'st(1)']},
            {'op': 'fxch', 'ops': ['st(2)']},
            {'op': 'fadds', 'ops': [{'disp': 7808, 'symbol': '.rodata'}]},
            {'op': 'fxch', 'ops': ['st(2)']},
            {'op': 'fcom', 'ops': ['st(2)']},
            {'op': 'fnstsw', 'ops': ['ax']},
            {'op': 'test', 'ops': ['ah', {'imm': 5}]},
        ]
        k = kernel(instructions, init={"registers": {"rdi": "0x100000", "x87": [22.0]},
                                       "symbols": {".rodata": "0x200000"}}, memory_default=0)
        interp, _, _ = functional.run_functional(k)
        notes, assume = assume_list()
        lb = bounds.trace_bounds(k, profile(), interp.traces, assume)
        sim = timing.CoreSim(k, profile(), interp.traces).run()
        self.assertLessEqual(lb["lower_bound_cycles"], sim["completion_cycles"])

    def test_cold_scenario_can_exceed_overlapping_fills(self):
        # Both prefetches start before the dependent demand loads. The cold
        # scenario charges two full misses along the chain, while simulation
        # waits for fills already in flight.
        k = kernel([
            {"op": "vprefetch0", "ops": [{"base": "rax"}]},
            {"op": "vprefetch0", "ops": [{"base": "rax", "disp": 64}]},
            {"op": "vmovaps", "ops": ["zmm0", {"base": "rax"}]},
            {"op": "vaddps", "ops": ["zmm1", "zmm0", {"base": "rax", "disp": 64}]},
        ], init={"registers": {"rax": "0x100000"}}, memory_default=0,
            scenario={"memory": {"type": "line_tracking", "cold_level": "memory",
                                 "tlb": "off", "hardware_prefetcher": "off",
                                 "memory_service": "unlimited"},
                      "branch": {"type": "all_predicted"}})
        interp, _, _ = functional.run_functional(k)
        notes, assume = assume_list()
        lb = bounds.trace_bounds(k, profile(), interp.traces, assume)
        res = timing.CoreSim(k, profile(), interp.traces).run()
        self.assertEqual(res["memory"]["stats"]["prefetches"], 2)
        self.assertGreater(res["memory"]["stats"]["inflight_waits"], 0)
        self.assertGreater(lb["scenario_terms"]["dependency_critical_path_cold"],
                           res["completion_cycles"])
        self.assertNotIn("dependency_critical_path_cold", lb["terms"])
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])

    def test_bound_never_above_simulation(self):
        # Selftest discovers this test. Compare each fixture under one profile,
        # scenario and trace; negative fixtures have no valid predicted cycles.
        prof = profile()
        paths = list(Path(helpers.FIXTURES).glob("*.json"))
        # Field inputs stay outside git. Include both whole calls and Horner
        # blocks whenever the ticket's shared reproducer is available.
        shared = Path(helpers.ROOT).parent / "_shared/field/phiweather-rslf/cases"
        paths.extend(shared.glob("*/k_*.json"))
        paths.extend(shared.glob("*/block_*.json"))
        for path in sorted(paths):
            if json.loads(path.read_text(encoding="utf-8")).get("schema") != helpers.SCHEMA:
                continue
            with self.subTest(fixture=str(path.relative_to(shared)) if shared in path.parents else path.name):
                if path.name == "unknown_insn.json":
                    with self.assertRaises(Unsupported):
                        load_kernel(str(path))
                    continue
                k = load_kernel(str(path))
                if path.name == "fence_unknown_param.json":
                    traces = {s.context: static_trace(k, s)[0] for s in k.streams}
                    with self.assertRaises(MissingParameter):
                        timing.CoreSim(k, prof, traces).run()
                    continue
                interp, _, check = functional.run_functional(k)
                if path.name == "saxpy_bad_candidate.json":
                    self.assertEqual(check["status"], "mismatch")
                    continue
                is_shared = shared in path.parents
                if not is_shared:
                    self.assertIn(check["status"], ("ok", "not_specified"))
                elif check["status"] == "mismatch":
                    print("rslf stored-expectation mismatch: %s; comparing the same dynamic trace" %
                          path.relative_to(shared))
                with self.subTest(functional_status=check["status"],
                                  note="shared rslf trace timing only" if is_shared else "fixture"):
                    notes, assume = assume_list()
                    lb = bounds.trace_bounds(k, prof, interp.traces, assume)
                    res = timing.CoreSim(k, prof, interp.traces).run()
                    self.assertNotIn("dependency_critical_path_cold", lb["terms"])
                    self.assertEqual(lb["lower_bound_cycles"], max(lb["terms"].values()))
                    self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"],
                                         "%s: bound %d > simulate %d" %
                                         (path.name, lb["lower_bound_cycles"], res["completion_cycles"]))
                    if is_shared:
                        print("rslf %s: bound=%d simulate=%d functional=%s" %
                              (path.relative_to(shared), lb["lower_bound_cycles"],
                               res["completion_cycles"], check["status"]))


class TestSearch(unittest.TestCase):
    def test_exhaustive_search_finds_known_optimum(self):
        # a: chain of two dependent ops then an independent op placed last; best order hides latency: a, c, b
        k = kernel([{"op": "vaddps", "ops": ["zmm0", "zmm1", "zmm2"], "id": "a"},
                    {"op": "vaddps", "ops": ["zmm3", "zmm0", "zmm2"], "id": "b"},
                    {"op": "vaddps", "ops": ["zmm4", "zmm5", "zmm6"], "id": "c"}])
        interp, _, _ = functional.run_functional(k)
        prof = profile()

        def factory(tr):
            return timing.CoreSim(k, prof, tr, record_issue=False)
        res = bounds.search_optimal_order(k, prof, interp.traces, 0, 1000, None, factory)
        self.assertTrue(res["space_exhausted"])
        self.assertEqual(res["orders_evaluated"], 3, "a<b, c anywhere: 3 legal orders")
        self.assertEqual(res["best_cycles"], 8)
        self.assertEqual(res["original_order_cycles"], 10)
        self.assertEqual(res["best_order_ids"][0], "a")
        self.assertEqual(res["best_order_ids"][2], "b")

    def test_budget_not_exhausted_reported(self):
        k = kernel([{"op": "vaddps", "ops": ["zmm%d" % i, "zmm20", "zmm21"], "id": "i%d" % i} for i in range(6)])
        interp, _, _ = functional.run_functional(k)
        prof = profile()
        res = bounds.search_optimal_order(k, prof, interp.traces, 0, 5, None, lambda tr: timing.CoreSim(k, prof, tr, record_issue=False))
        self.assertFalse(res["space_exhausted"])
        self.assertEqual(res["orders_evaluated"], 6)


if __name__ == "__main__":
    unittest.main()
