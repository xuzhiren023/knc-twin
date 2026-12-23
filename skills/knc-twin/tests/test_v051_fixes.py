"""0.5.1: what the recheck of 0.5.0 on real kernels found (one class per finding)."""
import contextlib
import io
import json
import os
import tempfile
import unittest

import helpers
from helpers import kernel, profile
from knc_model import bounds, cli, functional, timing

BASE = 0x10000000


def scenario(hardware_prefetcher="auto", memory_service="auto", cold="memory", warm=None, tlb="auto"):
    mem = {"type": "line_tracking", "cold_level": cold, "page_bytes": 2097152}
    for key, value in (("hardware_prefetcher", hardware_prefetcher), ("memory_service", memory_service), ("tlb", tlb)):
        if value != "auto":
            mem[key] = value
    if warm:
        mem["warm"] = warm
    return {"memory": mem, "branch": {"type": "all_predicted"}}


def stream(lines, far=0, near=0, contexts=1, **memory):
    """Each context reads its own run of cold lines once, a line a turn: an optional second-level hint
    `far` lines ahead, an optional first-level hint `near` lines ahead, the load, one add."""
    streams = []
    for c in range(contexts):
        ins = []
        for i in range(lines):
            if far:
                ins.append({"op": "vprefetch1", "ops": [{"base": "rax", "disp": 64 * (i + far)}]})
            if near:
                ins.append({"op": "vprefetch0", "ops": [{"base": "rax", "disp": 64 * (i + near)}]})
            ins.append({"op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 64 * i}]})
            ins.append({"op": "vaddps", "ops": ["zmm1", "zmm1", "zmm0"]})
        streams.append({"context": c, "instructions": ins, "init": {"registers": {"rax": hex(BASE + c * 0x1000000)}}})
    return kernel(None, streams=streams, memory_default=0, scenario=scenario(**memory))


def one(instructions, registers=None, **memory):
    init = {"registers": dict({"rax": hex(BASE)}, **(registers or {}))}
    return kernel(instructions, init=init, memory_default=0, scenario=scenario(**memory))


def both(k, prof=None):
    """(bound, simulation, assumptions of the bound) of one kernel on one trace."""
    prof = prof or profile()
    interp, _, _ = functional.run_functional(k)
    notes = []
    lb = bounds.trace_bounds(k, prof, interp.traces, lambda t: notes.append(t) if t not in notes else None)
    sim = timing.CoreSim(k, prof, interp.traces)
    return lb, sim.run(), notes


class TestBoundNeverAboveSimulationOnColdLines(unittest.TestCase):
    """Recheck item 1: `bounds` gave 79,387 cycles for a one-row cold kernel that `simulate` ran in 43,401.
    The memory term still divided by the eight first-level fill slots of 0.4.0, while 0.5.0 lets hinted and
    prefetched lines use the read window as well. A lower bound that the same engine beats is not one."""

    SHAPES = (
        ("both hints, one thread", dict(lines=600, far=48, near=8)),
        ("both hints, four threads", dict(lines=300, far=48, near=8, contexts=4)),
        ("second-level hint only", dict(lines=600, far=48)),
        ("first-level hint only", dict(lines=600, near=8)),
        ("no hints, one thread", dict(lines=600)),
        ("no hints, four threads", dict(lines=300, contexts=4)),
        ("both hints, prefetcher off", dict(lines=600, far=48, near=8, hardware_prefetcher="off")),
        ("both hints, prefetcher without its own limit", dict(lines=600, far=48, near=8, memory_service="unlimited")),
        ("no hints, prefetcher without its own limit", dict(lines=600, memory_service="unlimited")),
        ("no hints, prefetcher off", dict(lines=600, hardware_prefetcher="off")),
        ("cold lines in the second-level cache", dict(lines=600, far=48, near=8, cold="l2")),
        ("cold lines in the second-level cache, no hints", dict(lines=600, cold="l2")),
    )

    def test_no_shape_of_cold_stream_beats_its_bound(self):
        for name, shape in self.SHAPES:
            with self.subTest(shape=name):
                lb, res, _ = both(stream(**shape))
                self.assertIn("memory_concurrency", lb["terms"])
                self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"],
                                     "%s: bound %d (%s) above simulation %d" % (
                                         name, lb["lower_bound_cycles"], lb["binding_term"], res["completion_cycles"]))

    def test_the_bound_is_still_exact_where_only_demand_misses_fetch(self):
        # no hint and no hardware prefetcher: every line is a demand miss in one of the eight fill slots
        lb, res, _ = both(stream(lines=600, hardware_prefetcher="off"))
        p = profile()
        self.assertEqual(lb["terms"]["memory_concurrency"], -(-600 * p.get("latency.memory") // p.get("l1.outstanding_demand_misses_per_core")))
        self.assertEqual(lb["binding_term"], "memory_concurrency")
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])

    def test_the_bound_stays_useful_with_hints(self):
        # with hints the model can hold the window, the fill slots and the prefetcher's lines at once; the bound must
        # still be a memory figure of the right size, not a token: within a factor of three of the simulation
        lb, res, _ = both(stream(lines=600, far=48, near=8))
        self.assertEqual(lb["binding_term"], "memory_concurrency")
        self.assertGreater(3 * lb["lower_bound_cycles"], res["completion_cycles"])
        lb, res, _ = both(stream(lines=600, far=48, near=8, hardware_prefetcher="off"))
        self.assertGreater(2 * lb["lower_bound_cycles"], res["completion_cycles"])

    def test_the_bound_says_how_many_lines_it_let_fly_at_once(self):
        lb, _, notes = both(stream(lines=600, far=48, near=8))
        p = profile()
        most = (p.get("l1.outstanding_demand_misses_per_core") + p.get("l2.outstanding_read_requests_per_core")
                + p.get("l2.hw_prefetch_outstanding_per_core"))
        detail = lb["memory_concurrency"]
        self.assertEqual(detail["lines_from_memory"], 600)
        self.assertEqual(detail["most_lines_on_their_way"], most)
        self.assertEqual(detail["from_memory_cycles"], -(-600 // most) * p.get("latency.memory"))
        self.assertTrue(any("%d lines on their way" % most in n for n in notes), notes)
        # without hints nothing uses the window but the hardware prefetcher, inside its own limit
        lb, _, _ = both(stream(lines=600))
        self.assertEqual(lb["memory_concurrency"]["most_lines_on_their_way"],
                         p.get("l1.outstanding_demand_misses_per_core") + p.get("l2.hw_prefetch_outstanding_per_core"))

    def test_one_cold_line_costs_one_fill(self):
        lb, res, _ = both(one([{"op": "vmovaps", "ops": ["zmm0", {"base": "rax"}]}], hardware_prefetcher="off"))
        self.assertEqual(lb["terms"]["memory_concurrency"], profile().get("latency.memory"))
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])

    def test_a_line_a_no_read_store_wrote_needs_no_fill_from_memory(self):
        # the store leaves the line in the second-level cache; the load after it is a second-level hit
        ins = []
        for i in range(64):
            ins.append({"op": "vmovnrngoaps", "ops": [{"base": "rax", "disp": 64 * i}, "zmm2"]})
        for i in range(64):
            ins.append({"op": "vmovaps", "ops": ["zmm0", {"base": "rax", "disp": 64 * i}]})
        lb, res, _ = both(one(ins, hardware_prefetcher="off"))
        self.assertEqual(lb["memory_concurrency"]["lines_from_memory"], 0)
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])

    def test_lines_a_costed_call_touches_are_not_counted(self):
        # a memcpy stub touches its lines all at once, outside the fill slots
        text = "call memcpy\n" + "\n".join("vmovaps %d(%%rsi), %%zmm0" % (64 * i) for i in range(64))
        k = kernel(None, streams=[{"context": 0, "asm": text}], memory_default=0,
                   calls={"memcpy": {"model": "memcpy", "cycles": 10, "cycles_per_byte": 0.01}},
                   init={"registers": {"rdi": hex(BASE + 0x100000), "rsi": hex(BASE), "rdx": 4096}},
                   scenario=scenario(hardware_prefetcher="off"))
        lb, res, _ = both(k)
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"],
                             "bound %d (%s) above simulation %d" % (lb["lower_bound_cycles"], lb["binding_term"], res["completion_cycles"]))

    def test_a_warm_range_that_starts_inside_a_line_warms_the_whole_line(self):
        warm = [{"start": BASE + 8, "end": BASE + 64 * 64, "level": "l1"}]
        ins = [{"op": "vmovaps", "ops": ["zmm%d" % (i % 8), {"base": "rax", "disp": 64 * i}]} for i in range(64)]
        lb, res, _ = both(one(ins, hardware_prefetcher="off", warm=warm))
        self.assertNotIn("memory_concurrency", lb["terms"])
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])

    def test_a_line_declared_warm_at_both_levels_is_in_the_first(self):
        warm = [{"start": BASE, "end": BASE + 64 * 64, "level": "l2"}, {"start": BASE, "end": BASE + 64 * 64, "level": "l1"}]
        ins = [{"op": "vmovaps", "ops": ["zmm%d" % (i % 8), {"base": "rax", "disp": 64 * i}]} for i in range(64)]
        lb, res, _ = both(one(ins, hardware_prefetcher="off", warm=warm))
        self.assertNotIn("memory_concurrency", lb["terms"])
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])

    def test_a_read_the_model_does_not_hold_for_its_line_is_not_counted(self):
        # a control-word load is costed by its occupancy alone (as a locked read-modify-write is)
        k = kernel(None, streams=[{"context": 0, "asm": "fldcw (%rax)"}], memory_default=0,
                   init={"registers": {"rax": hex(BASE)}, "memory": [{"addr": hex(BASE), "u32": [0x37f]}]},
                   scenario=scenario(hardware_prefetcher="off"))
        lb, res, _ = both(k)
        self.assertNotIn("memory_concurrency", lb["terms"])
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"],
                             "bound %d (%s) above simulation %d" % (lb["lower_bound_cycles"], lb["binding_term"], res["completion_cycles"]))
        self.assertIn("x87_control", bounds.NOT_HELD_FOR_A_LINE)
        self.assertIn("locked_rmw", bounds.NOT_HELD_FOR_A_LINE)


class TestAReadWaitsForItsLine(unittest.TestCase):
    """Found while proving the bound: at one-core scale a vector instruction with a memory operand took the
    first-level latency for a line that a first-level hint (or another thread's miss) still had on its way,
    and finished before the line arrived. The several-core engine already made it wait."""

    HINT = {"op": "vprefetch0", "ops": [{"base": "rax"}]}
    FOLDED = {"op": "vaddps", "ops": ["zmm1", "zmm2", {"base": "rax"}]}

    def completion(self, instructions, **memory):
        memory.setdefault("hardware_prefetcher", "off")
        memory.setdefault("tlb", "off")
        return both(one(instructions, **memory))[1]["completion_cycles"]

    def test_a_memory_operand_waits_for_a_line_a_first_level_hint_has_on_its_way(self):
        p = profile()
        fill = p.get("latency.memory")
        # the hint issues in cycle 0, its line arrives `fill` cycles later, and the add then takes its own latency,
        # as it does after a line from the second-level cache
        self.assertEqual(self.completion([self.HINT, self.FOLDED]), fill + p.get("latency.vector_arith"))
        # the same work with a plain load in front differs by that load's first-level latency and no more
        plain = self.completion([self.HINT, {"op": "vmovaps", "ops": ["zmm0", {"base": "rax"}]},
                                 {"op": "vaddps", "ops": ["zmm1", "zmm2", "zmm0"]}])
        self.assertLessEqual(abs(self.completion([self.HINT, self.FOLDED]) - plain), p.get("latency.vector_load_l1"))

    def test_a_memory_operand_waits_for_a_line_another_thread_is_fetching(self):
        streams = [{"context": 0, "instructions": [{"op": "vmovaps", "ops": ["zmm0", {"base": "rax"}]}]},
                   {"context": 1, "instructions": [{"op": "add", "ops": ["rbx", 1]}, {"op": "add", "ops": ["rbx", 1]}, dict(self.FOLDED)]}]
        k = kernel(None, streams=streams, init={"registers": {"rax": hex(BASE)}}, memory_default=0,
                   scenario=scenario(hardware_prefetcher="off", tlb="off"))
        _, res, _ = both(k)
        self.assertGreaterEqual(res["per_context"]["1"]["completion"], profile().get("latency.memory"))

    def test_a_first_level_hit_costs_what_it_did(self):
        warm = [{"start": BASE, "end": BASE + 64, "level": "l1"}]
        # 0.5.0 figures: the hit itself is not touched by the fix
        self.assertEqual(self.completion([self.FOLDED], warm=warm), 4)
        self.assertEqual(self.completion([{"op": "vaddps", "ops": ["zmm1", "zmm2", {"base": "rax"}], "mask": "k1"}],
                                         warm=warm, registers={"k1": "0xffff"}), 4)

    def test_a_memory_operand_waits_for_a_first_level_tlb_miss(self):
        # 80 lines in 80 pages of 4 KiB, each in the first-level cache; the first-level TLB holds 64 such pages
        pages, page = 80, 4096
        at = lambda i: i * page + (i % 64) * 64     # noqa: E731  (64 sets: no two of the lines push each other out)
        warm = [{"start": BASE + at(i), "end": BASE + at(i) + 64, "level": "l1"} for i in range(pages)]

        def last_result(operand, tlb):
            ins = [{"op": "vaddps", "ops": ["zmm%d" % (i % 8), "zmm9", {"base": "rax", "disp": at(i)}]} if operand else
                   {"op": "vmovaps", "ops": ["zmm%d" % (i % 8), {"base": "rax", "disp": at(i)}]} for i in range(pages)]
            mem = {"type": "line_tracking", "cold_level": "memory", "page_bytes": page, "hardware_prefetcher": "off", "warm": warm}
            if tlb == "off":
                mem["tlb"] = "off"
            k = kernel(ins, init={"registers": {"rax": hex(BASE)}}, memory_default=0, scenario={"memory": mem, "branch": {"type": "all_predicted"}})
            res = both(k)[1]
            self.assertEqual(res["memory"]["stats"]["l1_hits"], pages)
            return res["completion_cycles"]
        penalty = profile().get("tlb.l1_miss_penalty_cycles")
        self.assertEqual(last_result(False, "on") - last_result(False, "off"), penalty)       # a plain load: as it was
        self.assertEqual(last_result(True, "on") - last_result(True, "off"), penalty)         # 0.5.0: no difference

    def test_the_bound_holds_for_memory_operands_behind_hints(self):
        ins = []
        for i in range(200):
            ins.append({"op": "vprefetch0", "ops": [{"base": "rax", "disp": 64 * (i + 4)}]})
            ins.append({"op": "vaddps", "ops": ["zmm1", "zmm1", {"base": "rax", "disp": 64 * i}]})
        lb, res, _ = both(one(ins, hardware_prefetcher="off"))
        self.assertLessEqual(lb["lower_bound_cycles"], res["completion_cycles"])


def read_text(*parts):
    with open(os.path.join(helpers.ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def run_cli(*options, raw=None):
    """One command of the twin in this process: (exit code, result.json, summary.md, what it printed).
    options[0] is the command; raw is a kernel to write and to pass as its first argument."""
    with tempfile.TemporaryDirectory(prefix="knc-twin-v051-") as work:
        args = [options[0]]
        if raw is not None:
            path = os.path.join(work, "kernel.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
            args.append(path)
        args += list(options[1:]) + ["--out", os.path.join(work, "out")]
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = cli.main(args)
        with open(os.path.join(work, "out", "result.json"), encoding="utf-8") as f:
            result = json.load(f)
        with open(os.path.join(work, "out", "summary.md"), encoding="utf-8") as f:
            summary = f.read()
    return code, result, summary, printed.getvalue()


class TestATruncatedRunSaysSo(unittest.TestCase):
    """Recheck item 3: a run on several cores ended `budget_exhausted` after 120 s of Python time unless
    `--max-seconds` was given, SKILL.md did not mention the limit, and the result did not say what had run
    out or how to go on."""

    def invoke(self, *options, raw=None):
        return run_cli(*options, raw=raw)

    def copy_kernel(self):
        import test_multicore_cli
        return test_multicore_cli.copy_kernel(2)

    def test_a_run_that_runs_out_of_wall_time_names_the_limit_and_the_way_on(self):
        for scale in ("unit", "ring"):
            with self.subTest(scale=scale):
                code, result, summary, printed = self.invoke("simulate", "--scale", scale, "--max-seconds", "0.000001", raw=self.copy_kernel())
                self.assertEqual((code, result["status"]), (5, "budget_exhausted"), printed)
                self.assertIsNone(result.get("prediction"))
                cut = result["truncated"]
                self.assertEqual((cut["budget"], cut["set_by"], cut["limit"], cut["given"]), ("seconds", "--max-seconds", 0.000001, True))
                for text in (result["message"], summary, printed):
                    self.assertIn("TRUNCATED RUN, NO PREDICTION", text)
                    self.assertIn("--max-seconds", text)
                self.assertIn("--max-seconds 0", result["message"])       # how to take the limit away
                self.assertIn("## Truncated run", summary)

    def test_every_other_limit_is_named_too(self):
        code, result, summary, _ = self.invoke("simulate", helpers.fixture("budget_long_loop.json"), "--max-cycles", "500")
        self.assertEqual((code, result["truncated"]["budget"], result["truncated"]["limit"]), (5, "cycles", 500))
        self.assertIn("--max-cycles", result["message"])
        code, result, summary, _ = self.invoke("simulate", helpers.fixture("budget_long_loop.json"), "--max-steps", "100")
        self.assertEqual((code, result["truncated"]["budget"], result["truncated"]["limit"]), (5, "steps", 100))
        raw = self.copy_kernel()
        raw["scenario"]["multicore"] = {"max_events": 1}
        code, result, summary, _ = self.invoke("simulate", "--scale", "unit", raw=raw)
        self.assertEqual((code, result["truncated"]["budget"]), (5, "events"))
        self.assertIn("max_events", result["message"])
        self.assertIn("TRUNCATED RUN, NO PREDICTION", summary)

    def test_a_candidate_of_a_batch_that_a_limit_ended_says_so_too(self):
        with tempfile.TemporaryDirectory(prefix="knc-twin-v051-") as work:
            manifest = os.path.join(work, "manifest.json")
            with open(manifest, "w", encoding="utf-8") as f:
                json.dump({"schema": "knc-twin.batch/1", "name": "one candidate that cannot finish", "profile": "card-7120-measured",
                           "baseline": "long", "candidates": [{"name": "long", "kernel": helpers.fixture("budget_long_loop.json")}]}, f)
            code, result, _, printed = run_cli("batch", manifest, "--max-cycles", "500")
        rows = [c for c in result["prediction"]["candidates"] if c["name"] == "long"] if result.get("prediction") else []
        self.assertEqual(len(rows), 1, printed)
        self.assertEqual(rows[0]["status"], "budget_exhausted")
        self.assertTrue(rows[0]["message"].startswith("TRUNCATED RUN, NO PREDICTION"), rows[0]["message"])
        self.assertEqual((rows[0]["truncated"]["budget"], rows[0]["truncated"]["limit"]), ("cycles", 500))
        self.assertIn("--max-cycles", rows[0]["message"])

    def test_the_wall_time_a_run_gets_when_none_is_given(self):
        parse = cli.build_parser().parse_args
        self.assertEqual(cli.max_seconds(parse(["simulate", "k.json"])), 120.0)
        self.assertEqual(cli.max_seconds(parse(["simulate", "k.json", "--scale", "core"])), 120.0)
        # a run on several cores inside its validated scope is minutes long: it gets an hour
        self.assertEqual(cli.max_seconds(parse(["simulate", "k.json", "--scale", "unit"])), 3600.0)
        self.assertEqual(cli.max_seconds(parse(["simulate", "k.json", "--scale", "ring"])), 3600.0)
        self.assertEqual(cli.max_seconds(parse(["simulate", "k.json", "--scale", "ring", "--max-seconds", "30"])), 30.0)
        self.assertIsNone(cli._deadline(parse(["simulate", "k.json", "--scale", "ring", "--max-seconds", "0"])))
        self.assertIsNotNone(cli._deadline(parse(["simulate", "k.json", "--scale", "ring"])))
        self.assertEqual(cli.max_seconds(parse(["batch", "m.json"]), "ring"), 3600.0)

    def test_the_default_when_none_is_given_is_in_the_result(self):
        raw = self.copy_kernel()
        raw["scenario"]["multicore"] = {"max_events": 1}
        _, result, _, _ = self.invoke("simulate", "--scale", "ring", raw=raw)
        self.assertEqual(result["budgets"]["max_seconds"], {"value": 3600.0, "given": False})

    def test_the_documents_state_the_limit(self):
        skill = read_text("SKILL.md")
        self.assertIn("--max-seconds", skill)
        for text in ("120", "3600", "budget_exhausted"):
            self.assertIn(text, skill)
        self.assertIn("--max-seconds", read_text("references", "multicore-design.md"))
        help_text = io.StringIO()
        with contextlib.redirect_stdout(help_text), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["simulate", "--help"])
        self.assertIn("3600", " ".join(help_text.getvalue().split()))


class TestAKernelThatComputesIsNotAProbeRow(unittest.TestCase):
    """Recheck item 2: two decode kernels on 60 cores were called `calibrated_forecast` within 11% and stood
    17% and 25 to 32% below card rates. The 11% was measured on threads that do nothing but read (the
    bandwidth probe's loop); the scope said "streams with hints" and so claimed every kernel that reads."""

    def setUp(self):
        from knc_model import multicore
        self.multicore = multicore
        self.block = multicore.validation_block(profile())
        self.scope = self.block["scopes"]["stream_read"]
        with open(os.path.join(helpers.ROOT, "references", "card-validation.json"), encoding="utf-8") as f:
            self.rows = json.load(f)["rows"]

    def failures(self, observed):
        return self.multicore.scope_failures(self.scope["requires"], observed, self.block.get("states"))

    def recorded(self, row_id):
        row = [r for r in self.rows if r["id"] == row_id][0]
        return dict(row["ring"]["detail"]["result_class"]["observed"])

    def test_a_run_states_its_instructions_per_line_from_memory(self):
        import test_multicore_cli
        code, result, _, printed = run_cli("simulate", "--scale", "unit", raw=test_multicore_cli.copy_kernel(2))
        self.assertEqual(code, 0, printed)
        observed = result["prediction"]["result_class"]["observed"]
        # Two cores, each copies eight cold lines with sixteen instructions. Memory hands each core the eight
        # lines it reads and the eight it must hold before it writes them, and takes the eight written ones back.
        self.assertEqual((observed["memory_reads"], observed["memory_writes"]), (32, 16))
        self.assertEqual(observed["instructions_per_line"], round(2 * 16 / 48.0, 2))
        # at ring scale the mirror cores issue nothing and their lines are not counted: the figure is that of the detailed cores
        code, result, _, printed = run_cli("simulate", "--scale", "ring", raw=test_multicore_cli.copy_kernel(2))
        self.assertEqual(code, 0, printed)
        self.assertEqual(result["prediction"]["result_class"]["observed"]["instructions_per_line"], round(2 * 16 / 48.0, 2))

    def test_the_scope_names_the_work_per_line_it_was_compared_at(self):
        limit = self.scope["requires"]["max_instructions_per_line"]
        self.assertIn("%g instructions" % limit, self.scope["conditions"])
        compared = [r["ring"]["detail"]["result_class"]["observed"]["instructions_per_line"]
                    for r in self.rows if r["feature"] == "stream_read" and r["status"] == "validated"]
        self.assertEqual(len(compared), 46)
        # the limit is the most the compared rows had, rounded up: it claims nothing beyond them
        self.assertLessEqual(max(compared), limit)
        self.assertLess(limit - max(compared), 1.5)

    def test_a_kernel_that_computes_on_what_it_reads_is_an_estimate(self):
        observed = self.recorded("D.block")                 # 60 cores, two threads, Turbo on and ECC off: a compared run
        self.assertEqual(self.failures(observed), [])
        observed["instructions_per_line"] = 17.2            # the single-tile decode kernel of the recheck
        why = self.failures(observed)
        self.assertEqual(len(why), 1, why)
        self.assertIn("17.2 instructions", why[0])
        self.assertIn("do nothing but read", why[0])

    def test_a_result_without_the_figure_is_not_called_a_forecast(self):
        observed = self.recorded("D.block")
        del observed["instructions_per_line"]
        why = self.failures(observed)
        self.assertEqual(len(why), 1, why)
        self.assertIn("does not state", why[0])

    def test_the_recheck_comparisons_are_on_record_as_not_like_for_like(self):
        known = self.block["known_errors"]["stream_read"]
        self.assertIn("not like for like", known)
        text = read_text("references", "card-validation.md")
        self.assertIn("not like for like", text)
        self.assertIn("LEAD-REQUEST.md", text)


class TestWhatIsOutsideEveryScope(unittest.TestCase):
    """Recheck item 4: the project runs its kernels with four threads per core, at a raised core clock and on a
    second card (a Xeon Phi 7120A). None of the three was compared with the card. The engine must call such a
    run an estimate where it can tell, and SKILL.md must say so where it cannot (it cannot tell which card a
    figure is applied to)."""

    def setUp(self):
        from knc_model import multicore
        from knc_model.util import resource_path
        self.multicore, self.resource_path = multicore, resource_path
        self.block = multicore.validation_block(profile())
        with open(os.path.join(helpers.ROOT, "references", "card-validation.json"), encoding="utf-8") as f:
            rows = json.load(f)["rows"]
        self.compared = dict([r for r in rows if r["id"] == "D.block"][0]["ring"]["detail"]["result_class"]["observed"])

    def card(self, *overlays):
        layers = ["ring-7120", "state-turbo-on", "state-ecc-off"]
        return profile(overlays=[self.resource_path("profiles", name + ".json") for name in layers] + list(overlays))

    def failures(self, scope, **changed):
        return self.multicore.scope_failures(self.block["scopes"][scope]["requires"], dict(self.compared, **changed), self.block.get("states"))

    def test_three_and_four_threads_per_core_are_estimates(self):
        self.assertEqual(self.failures("stream_read"), [])
        for threads in (3, 4):
            for scope in ("stream_read", "one_core"):
                why = self.failures(scope, threads_per_core=threads, active_cores=60 if scope == "stream_read" else 1,
                                    card_state="D" if scope == "stream_read" else "B")
                self.assertEqual(len(why), 1, (scope, threads, why))
                self.assertIn("%d threads on a core touch memory: the card was compared with at most 2" % threads, why[0])

    def test_a_raised_core_clock_is_no_state_the_engine_knows(self):
        self.assertEqual(self.multicore.card_state(self.card(), self.block), "D")
        for hz in (1470000000, 1551000000, 1642000000):
            with tempfile.TemporaryDirectory(prefix="knc-twin-v051-") as work:
                path = os.path.join(work, "clock.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"schema": "knc-twin.profile/1", "id": "clock", "version": "1", "kind": "overlay", "description": "a raised core clock",
                               "parameters": {"card.clock_hz": {"value": hz, "unit": "Hz", "status": "assumed", "source": "test"}}}, f)
                self.assertIsNone(self.multicore.card_state(self.card(path), self.block), hz)
        for scope in ("stream_read", "one_core", "latency", "compute"):
            why = self.failures(scope, card_state=None)
            self.assertTrue(any("a card state that is not among the measured ones (another clock, card or channel timing)" in w for w in why), (scope, why))

    def test_the_skill_says_what_is_outside_every_scope(self):
        text = " ".join(read_text("SKILL.md").split())
        for words in ("Three or four threads per core", "A raised core clock", "Another card", "7120A",
                      "A kernel that computes on what it reads", "instructions_per_line"):
            self.assertIn(words, text)
        design = " ".join(read_text("references", "multicore-design.md").split())
        for words in ("more than two threads per core", "a raised core clock", "the Xeon Phi 7120A", "max_instructions_per_line"):
            self.assertIn(words, design)

    def test_the_card_requests_cover_them(self):
        with open(os.path.join(helpers.ROOT, "references", "calibration-plan.json"), encoding="utf-8") as f:
            plan = {m["id"]: m for m in json.load(f)["microbenchmarks"] if m.get("status") == "card-request"}
        self.assertEqual(len(plan), 16)
        self.assertIn("four threads per core", plan["card-12-threads-per-core"]["settles"])
        self.assertIn("a raised reference clock", plan["card-13-other-states"]["settles"])
        self.assertIn("7120A", plan["card-13-other-states"]["settles"])
        self.assertIn("like for like", plan["card-16-kernel-that-computes"]["settles"])
        validation = read_text("references", "validation.md")
        self.assertIn("| 16 | three decode kernels of the project like for like", validation)

    def test_the_readme_says_what_the_twin_is_for_and_what_it_cannot_do(self):
        """D09: an engineer or an agent who opens the folder reads the use cases and the limits in README.md, the
        clocks the twin simulates among them; SKILL.md names the same clocks."""
        readme = read_text("README.md")
        self.assertIn("\n## Use it for\n", readme)
        self.assertIn("\n## Not for\n", readme)
        uses = " ".join(readme.split("\n## Use it for\n", 1)[1].split("\n## ", 1)[0].split())
        for words in ("`compare`", "`bounds`", "`functional`", "`schedule`", "`rollup`", "`SKILL.md`"):
            self.assertIn(words, uses)
        limits = " ".join(readme.split("\n## Not for\n", 1)[1].split("\n## ", 1)[0].split())
        for words in ("never measurements", "not a system emulator", "Knights Landing", "overclocked", "1.238 GHz", "1.333 GHz",
                      "7120A", "`unsupported`", "three or four threads per core"):
            self.assertIn(words, limits)
        skill = " ".join(read_text("SKILL.md").split())
        for words in ("An overclocked card", "1.238 GHz with Turbo off and ECC on"):
            self.assertIn(words, skill)


if __name__ == "__main__":
    unittest.main()
