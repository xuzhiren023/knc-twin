"""Command-line entry: capabilities, selftest, validate, functional, simulate, bounds, compare,
batch, prepare-native, import-native."""
import argparse
import copy
import json
import os
import re
import sys
import time

from . import ENGINE_VERSION, KERNEL_SCHEMA
from .errors import (BudgetExhausted, FunctionalMismatch, InvalidInput, MissingParameter, NeedsParameters, STATUS_EXIT_CODES,
                     TwinError, Unsupported)
from .util import (dump_json, folder_name, load_json, parse_int, plain_text, referenced_path, refuse_other_computer, resource_path,
                   sha256_of_file, sha256_of_obj, skill_root, utc_stamp)
from . import isa
from .profile import list_profiles, load_profile
from .kernel import ADAPTER_DEFAULT_UNIT, load_kernel, Kernel
from .report import base_result, write_result
from . import functional as fmod
from . import trace as tmod
from . import timing
from . import sampling as smod
from . import bounds as bmod
from . import analytic
from . import native as nmod
from . import jobs

SCALES = ("instruction", "region", "core", "pair", "card")
BATCH_SCHEMA = "knc-twin.batch/1"


def _calib(prof):
    return dict(prof.calibration, synthetic=prof.synthetic,
                note="Simulated/analytical outputs are model results, never native measurements. " + ("This profile is SYNTHETIC." if prof.synthetic else ""))


def memory_result_class(kind, kernel, prof, mem_stats=None, scenario=None):
    """Every timing/memory number is one of: conditional_bound, unvalidated_scenario_estimate, calibrated_forecast.
    A formula is never a bound by itself; a forecast is calibrated only when a held-out validation case covers
    the kernel's declared shape in this profile."""
    if kind == "bound":
        return {"class": "conditional_bound", "conditions": "valid under the model's resource and latency assumptions listed in 'assumptions'; a bound on this model, not a hardware guarantee"}
    shape = (kernel.raw.get("provenance") or {}).get("shape") if kernel is not None else None
    calibration = (prof.calibration or {}) if prof is not None else {}
    validated = calibration.get("validated_shapes", {})
    if shape and shape in validated:
        v = validated[shape]
        return {"class": "calibrated_forecast", "shape": shape, "evidence": v}
    reason = []
    found = calibration.get("not_validated_shapes", {}).get(shape) if shape else None
    if found:       # the shape was compared with the card and is outside the bar, or has calibration rows only
        figures = "median error %s%%, worst %s%% on %s held-out points" % (
            found.get("median_abs_error_pct"), found.get("worst_abs_error_pct"), found.get("points")) if found.get("points") else "no held-out point"
        reason.append("declared shape %r is not validated in profile %s: %s (%s). %s" % (
            shape, prof.id, figures, found.get("evidence", "no evidence stated"), found.get("note", "")))
    elif shape:
        reason.append("declared shape %r has no held-out validation in profile %s" % (shape, prof.id if prof else "?"))
    else:
        reason.append("the kernel declares no provenance.shape, so no held-out validation can vouch for it")
    if scenario:
        sm = scenario.get("memory", {})
        if sm.get("type") in ("fixed_level", "classified"):
            reason.append("memory levels are asserted by the scenario (%s)" % sm.get("type"))
        if sm.get("type") == "line_tracking":
            reason.append("TLB, L2 hardware prefetcher and memory service sub-models are part of the memory domain (scenario: %s)" % ", ".join(
                "%s=%s" % (sub, sm.get(sub, "auto")) for sub in ("tlb", "hardware_prefetcher", "memory_service")))
    if mem_stats and (mem_stats.get("l2_hits") or mem_stats.get("memory")):
        reason.append("the trace misses L1 (%d L2, %d memory accesses): cache behaviour is modeled, not validated" % (mem_stats.get("l2_hits", 0), mem_stats.get("memory", 0)))
    out = {"class": "unvalidated_scenario_estimate", "reasons": reason}
    if shape:
        out["shape"] = shape
    return out


def _default_out(cmd, name):
    stamp = utc_stamp()
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "run")
    return os.path.join(os.getcwd(), "knc-twin-runs", "%s-%s-%s" % (stamp, cmd, safe))


def rollup_result_class(regions, skipped):
    """Kept for callers and tests; the rule lives in rollup.result_class."""
    from . import rollup as _rmod
    return _rmod.result_class(regions, skipped)



def _check_manifest(man, base_dir):
    """Names and paths a batch or roll-up manifest carries into reports and file accesses."""
    if "name" in man:
        plain_text(man["name"], "manifest name")
    for path in [man["profile"]] if "profile" in man else []:
        refuse_other_computer(base_dir, path, "manifest profile")
    for path in man.get("overlays") or []:
        refuse_other_computer(base_dir, path, "manifest overlay")
    for c in man.get("candidates") or []:
        if c.get("name"):
            plain_text(c["name"], "candidate name")
        refuse_other_computer(base_dir, c.get("kernel"), "candidate kernel")
    regions = [r for p in man.get("phases") or [man] for r in p.get("regions") or []]
    for r in regions + list(man.get("phases") or []):
        plain_text(r["name"], "region name")
        for side in ("baseline", "candidate"):
            if r.get(side) is not None:
                refuse_other_computer(base_dir, r[side], "region " + side)


def _prepare_out(args, cmd, name):
    out = args.out or _default_out(cmd, name)
    if os.path.isdir(out) and os.listdir(out) and not getattr(args, "force", False):
        raise InvalidInput("output directory %s exists and is not empty; each experiment gets its own directory (use --force to overwrite)" % out)
    os.makedirs(out, exist_ok=True)
    return out


# Python wall time a run gets when --max-seconds is not given. A one-core run is seconds long. A run on several
# cores inside its validated scope (a steady-state window of 100,000 core cycles on eight detailed cores) is
# minutes long: 0.5.0 gave it the one-core 120 s, which cut every such run short.
MAX_SECONDS = {"one_core": 120.0, "several_cores": 3600.0}

# which limit ended a run -> (what it limits, what sets it)
BUDGETS = {
    "seconds": ("Python wall time", "--max-seconds"),
    "cycles": ("simulated core cycles", "--max-cycles"),
    "steps": ("instructions one thread executes", "--max-steps"),
    "events": ("events of the ring and memory model", "scenario.multicore.max_events"),
    "pending": ("requests waiting in the ring and memory model", "scenario.multicore.max_pending"),
    "states": ("placements the scheduler tries", "--max-states"),
}


def max_seconds(args, scale=None):
    """The wall-time budget of a run in seconds (0: none); None for a command without one.
    scale: the scale of the run when it is not the command's --scale (a batch candidate)."""
    if not hasattr(args, "max_seconds"):
        return None
    if args.max_seconds is not None:
        return args.max_seconds
    scale = scale or getattr(args, "scale", None)
    return MAX_SECONDS["several_cores" if scale in ("unit", "ring") else "one_core"]


def _deadline(args, scale=None):
    seconds = max_seconds(args, scale)
    return time.time() + seconds if seconds else None


def _budgets(args, scale=None):
    """The limits a run was given (result["budgets"])."""
    return {"max_seconds": {"value": max_seconds(args, scale), "given": getattr(args, "max_seconds", None) is not None},
            "max_cycles": getattr(args, "max_cycles", None), "max_steps": getattr(args, "max_steps", None)}


def _truncated(err, args, scale=None):
    """What ended a run early, how far it got and how to run it to the end (result["truncated"])."""
    limits, set_by = BUDGETS.get(err.budget, ("a budget of the run", "the budget options of the command"))
    cut = {"budget": err.budget, "limits": limits, "set_by": set_by, "limit": None, "reached": dict(err.partial)}
    if err.budget == "seconds":
        cut["limit"] = max_seconds(args, scale)
        cut["given"] = getattr(args, "max_seconds", None) is not None
        origin = "as given" if cut["given"] else "the default %s" % ("with --scale unit|ring" if scale in ("unit", "ring") else "for one core")
        cut["to_finish"] = ("it was stopped after %g s of Python time (--max-seconds, %s); rerun with a larger --max-seconds, "
                            "or with --max-seconds 0 for no limit" % (cut["limit"], origin))
    elif err.budget in ("cycles", "steps", "states"):
        cut["limit"] = getattr(args, {"cycles": "max_cycles", "steps": "max_steps", "states": "max_states"}[err.budget], None)
        cut["to_finish"] = "it reached its limit of %s; rerun with a larger %s" % (limits, set_by)
    elif err.budget in ("events", "pending"):
        cut["to_finish"] = "it reached its limit of %s; raise %s in the kernel" % (limits, set_by)
    else:
        cut["to_finish"] = "it reached %s; raise it with %s" % (limits, set_by)
    return cut


def _host_execution(args, work):
    """How the independent parts of a command were computed on this host. It does not change a result."""
    d = jobs.describe(getattr(args, "jobs", None))
    d.update(tasks=work.get("tasks", 0), tasks_in_workers=work.get("in_workers", 0),
             note="independent simulations may run in several processes; each simulation is one sequential run and its result does not depend on the number")
    return d


def _finish(r, out, args, extra_print=None):
    r["python_execution_seconds"] = round(time.time() - args._t0, 4)
    rp, sp = write_result(out, r)
    if getattr(args, "json", False):
        print(json.dumps(r, indent=2, sort_keys=True))
    else:
        print("%s: %s" % (r["result_type"], r["status"]))
        if r.get("message"):
            print(r["message"])
        if extra_print:
            for line in extra_print:
                print(line)
        print("result: %s" % rp)
        print("summary: %s" % sp)
    return STATUS_EXIT_CODES.get(r["status"], 1)


def _say_truncated(target, err, args, scale=None):
    """Mark a result, or the row of one candidate, as a run that a limit ended: the message says so first."""
    target["truncated"] = _truncated(err, args, scale)
    target["message"] = "TRUNCATED RUN, NO PREDICTION: %s; %s." % (err.message, target["truncated"]["to_finish"])


def _fail(r, out, args, err):
    r["status"] = err.status
    r["message"] = err.message
    r["prediction"] = None
    r["error_details"] = json.dumps(err.details, sort_keys=True) if err.details else None
    if isinstance(err, BudgetExhausted):
        r["partial"] = dict(err.partial, note="partial execution; NOT a completed result")
        _say_truncated(r, err, args, r.get("scale"))
    if isinstance(err, Unsupported):
        r["unsupported"].append(err.message)
    return _finish(r, out, args)


def _kernel_and_hash(path):
    k = load_kernel(path)
    return k, sha256_of_obj(k.raw)


# --- commands --------------------------------------------------------------------------------

def cmd_capabilities(args):
    args._t0 = time.time()
    out = _prepare_out(args, "capabilities", "")
    r = base_result("capabilities", "ok", "capabilities", out_dir=out)
    caps = {
        "engine_version": ENGINE_VERSION,
        "target": "Intel Xeon Phi Knights Corner (K1OM, IMCI). Not Knights Landing, not AVX-512, not an out-of-order x86 model.",
        "scales": {
            "instruction": "implemented: latency/pipe class per supported mnemonic (capabilities table), exact functional semantics where 'functional' is true",
            "region": "implemented: function or loop regions from GCC-KNC assembly (scripts/from_gcc_s.py) or hand-written records, 1-4 contexts; functional execution, timing, bounds, exhaustive reorder search (<= 12 instructions)",
            "core": "implemented: 1-4 in-order contexts, U/V pairing rules, same-context issue spacing, round-robin picker, x87 stack with physical-register dependencies, AGI, demand-miss stalls, nonblocking prefetch, outstanding-miss limit, L1/L2 LRU line tracking, optional first-level DTLB, streaming L2 hardware prefetcher and per-core memory service sub-models, gather/scatter/x87/L2-prefetch occupancy",
            "unit": "simulated: 1-8 detailed cores with their private caches and request limits on one 78-stop ring with 64 tag directories and 8 memory controllers / 16 GDDR5 channels (measured channel map, service times and ring geometry of the 7120); only these cores are active. Results are calibrated forecasts inside the scopes compared with the card (references/card-validation.md), estimates with the reason outside them",
            "ring": "simulated: the same detailed cores while every other active core of the card repeats their off-core requests from its own ring stop (mirror cores): a whole-card figure. Same result classes as unit",
            "pair": "analytical scenario only (two cores exchanging lines over the ring); needs core-scale cycles and transfer counts as parameters",
            "card": "analytical scenario only (compute vs bandwidth roofline with barriers and imbalance); never one-core throughput x cores",
        },
        "commands": ["capabilities", "selftest", "validate", "functional", "simulate", "sample-loop", "bounds", "schedule", "compare", "batch", "rollup", "prepare-native", "import-native"],
        "adapters": ["scripts/from_gcc_s.py: GCC-KNC / GCC 5.1.1 k1om assembly -> records (function or loop regions, data symbols, coverage audit)",
                     "scripts/from_binary.py: objects/ELF listings -> whole functions, relocated switches, loop regions and complete per-line reports",
                     "scripts/validate_heldout.py: held-out validation against the gcc_knc characterization catalog"],
        "input_representations": ["normalized-records (JSON, knc-twin.kernel/1)", "gas-att-subset (GAS AT&T assembly, see references/input-format.md)"],
        "memory_scenarios": ["fixed_level", "classified", "line_tracking (LRU L1+L2, software prefetch; optional tlb/hardware_prefetcher/memory_service sub-models)"],
        "memory_result_classes": ["conditional_bound (bounds command)", "unvalidated_scenario_estimate (simulate without a validated shape or outside the validated unit/ring scopes; every pair/card total)", "calibrated_forecast (core scale: the kernel's declared provenance.shape has a held-out validation entry in the profile; unit/ring: the run is inside a scope of the ring profile's validation block, in a card state and page size that scope was compared in)"],
        "branch_scenarios": ["all_predicted", "all_mispredicted", "exit_mispredicted (direction change)", "ids_mispredicted"],
        "functional_coverage": {
            "exact": "scalar integer ALU (8/16/32/64-bit, flags, adc/sbb/setcc/bt/popcnt/lzcnt/tzcnt/movsx/movzx/cltq/cqto/idiv/imul/push/pop/leave), conditional branches, mask ops, int32 and int64-logic vector ops, carry/borrow/sign-setting int32 forms, vpmadd233d/vfmadd233ps, f32/f64 add/sub/subr/mul/max/min/FMA with single rounding and explicit rounding mode/FTZ/DAZ, compares to mask, blends, conversions (dq<->ps, pd->dq, ps<->pd, round), register swizzles, broadcasts, up/down conversions (float16/uint8/sint8/uint16/sint16), masked loads/stores, vloadunpack/vpackstore halves, dword/qword gather and scatter with completion masks, vpermd/vpermf32x4, x87 stack with extended precision, control word (RC/PC), fld/fst/fild/fistp/fxch/fchs/fabs/fsqrt/fcom/fnstsw/fldcw",
            "timing_only": sorted(n for n, rec in isa.INSTRUCTIONS.items() if rec["fn"] is None and "alias_of" not in rec),
        },
        "not_implemented": [
            "any mnemonic outside the table (rejected, no default cost); call/ret are region boundaries",
            "vrcp23ps/vrsqrt23ps exact bit patterns without opt-in captured tables; vlog2ps/vexp223ps exact bit patterns; conversions on gathers, scatters and no-read stores; {sint8} on float32 arithmetic other than vfmadd231ps and vmulps, where the card reads byte / 255; the MXCSR flags of conversions",
            "second-level TLB and page walks; the instruction cache; cross-core coherence traffic in core scale; card-level bandwidth sharing",
            "contexts communicating through memory (functional model runs contexts sequentially)",
            "C, Fortran or binaries: no translation is attempted; ABI, encodings, executable loading",
            "symbolic immediates (addresses of labels), TLS @gottpoff operands, rep/lock prefixes other than 'rep ret' and 'lock add'",
        ],
        "profiles": list_profiles(),
        "instructions": isa.capabilities_table(),
    }
    r["prediction"] = None
    r["capabilities"] = caps
    code = _finish(r, out, args, extra_print=["profiles: " + ", ".join(p["id"] for p in caps["profiles"])])
    dump_json(caps, os.path.join(out, "capabilities.json"))
    return code


def selftest_tasks(tests_dir, pattern):
    """The test suite as independent pieces: one per test class, in the order unittest finds them.

    Returns (tasks, broken). A task names its tests; "here" marks a class of a module that starts worker
    processes itself (STARTS_WORKERS = True in the module), which runs in the calling process. broken is
    a suite of what could not be loaded; it runs in the calling process and reports the errors."""
    import unittest
    suite = unittest.TestLoader().discover(tests_dir, pattern=pattern, top_level_dir=tests_dir)
    tasks, broken = [], unittest.TestSuite()

    def walk(s):
        cases = []
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                cases.append(t)
        if not cases:
            return
        module = type(cases[0]).__module__
        if module.split(".")[0] == "unittest":      # a module that did not import
            broken.addTests(cases)
            return
        tasks.append({"name": "%s.%s" % (module, type(cases[0]).__name__), "tests": [t.id() for t in cases],
                      "here": bool(getattr(sys.modules.get(module), "STARTS_WORKERS", False))})
    walk(suite)
    return tasks, broken


def _selftest_run(suite):
    import io
    import unittest
    stream = io.StringIO()
    t0 = time.time()
    res = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return {"tests_run": res.testsRun, "failures": len(res.failures), "errors": len(res.errors), "skipped": len(res.skipped),
            "text": stream.getvalue(), "seconds": round(time.time() - t0, 2)}


def _selftest_class(task):
    """The tests of one class, in whichever process runs them."""
    import unittest
    tests_dir, names = task
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    return _selftest_run(unittest.TestLoader().loadTestsFromNames(names))


def cmd_selftest(args):
    args._t0 = time.time()
    out = _prepare_out(args, "selftest", "")
    tests_dir = resource_path("tests")
    tasks, broken = selftest_tasks(tests_dir, args.pattern or "test_*.py")
    # test classes are independent: several of them run on several host processors
    work, done = {}, {}
    apart = [n for n, t in enumerate(tasks) if not t["here"]]
    for n, res in zip(apart, jobs.run(_selftest_class, [(tests_dir, tasks[n]["tests"]) for n in apart], args.jobs, stats=work)):
        done[n] = res
    for n, t in enumerate(tasks):       # classes that start worker processes themselves: here, once the others are through
        if t["here"]:
            done[n] = _selftest_class((tests_dir, t["tests"]))
    parts = [dict(done[n], name=t["name"]) for n, t in enumerate(tasks)]
    if broken.countTestCases():
        parts.append(dict(_selftest_run(broken), name="modules that did not load"))
    total = {key: sum(p[key] for p in parts) for key in ("tests_run", "failures", "errors", "skipped")}
    ok = not (total["failures"] or total["errors"])
    text = "".join("== %s: %d tests in %.2f s ==\n%s\n" % (p["name"], p["tests_run"], p["seconds"], p["text"]) for p in parts)
    r = base_result("selftest", "ok" if ok else "error", "selftest", out_dir=out)
    r["prediction"] = None
    r["selftest"] = dict(total, classes=len(tasks),
                         slowest=[{"class": p["name"], "seconds": p["seconds"]} for p in sorted(parts, key=lambda p: -p["seconds"])[:8]],
                         note="synthetic model tests and oracle checks; passing them is not validation against hardware")
    r["host_execution"] = _host_execution(args, work)
    with open(os.path.join(out, "unittest.log"), "w", encoding="utf-8") as f:
        f.write(text)
    r["artifacts"]["unittest_log"] = os.path.join(out, "unittest.log")
    r["message"] = "%d tests, %d failures, %d errors, %d skipped" % (total["tests_run"], total["failures"], total["errors"], total["skipped"])
    code = _finish(r, out, args)
    if not ok:
        print("".join("== %s ==\n%s\n" % (p["name"], p["text"]) for p in parts if p["failures"] or p["errors"])[-6000:])
        return 1
    return code


def cmd_validate(args):
    args._t0 = time.time()
    out = _prepare_out(args, "validate", os.path.basename(args.kernel))
    r = base_result("validation", "ok", "validate", out_dir=out)
    try:
        kernel, h = _kernel_and_hash(args.kernel)
        r["input"] = {"path": os.path.abspath(args.kernel), "hash_sha256": h, "kernel": kernel.describe()}
        r["representation_evaluated"] = kernel.representation
        if args.profile:
            prof = load_profile(args.profile, args.overlay)
            r["profile"] = prof.describe()
            r["calibration_status"] = _calib(prof)
            missing = []
            for s in kernel.streams:
                for i in s.insns:
                    key = isa.CLASSES[i.cls]["latency"]
                    if key not in (None, "memory", "gather") and not prof.has(key):
                        missing.append({"instruction": i.id, "op": i.op, "parameter": key})
                    occ = isa.CLASSES[i.cls].get("occupancy")
                    if occ and not prof.has(occ):
                        missing.append({"instruction": i.id, "op": i.op, "parameter": occ})
            if missing:
                r["message"] = "kernel is well-formed, but %d instruction(s) need parameters this profile leaves unknown" % len(missing)
                r["missing_parameters"] = missing
        r["unsupported"] = ["functional: %s (%s)" % (u["op"], u["note"]) for u in kernel.unsupported_functional()]
        for s in kernel.streams:
            r["assumptions"].extend(getattr(s, "asm_notes", []))
        r["message"] = r.get("message") or "kernel is well-formed: %d stream(s), %s" % (len(kernel.streams), kernel.representation)
        r["prediction"] = None
        return _finish(r, out, args)
    except TwinError as e:
        return _fail(r, out, args, e)


def _run_functional(kernel, args):
    interp, steps, check = fmod.run_functional(kernel, max_steps=args.max_steps, deadline=_deadline(args))
    return interp, steps, check


def cmd_functional(args):
    args._t0 = time.time()
    out = _prepare_out(args, "functional", os.path.basename(args.kernel))
    r = base_result("functional", "ok", "functional", out_dir=out, scale="region")
    try:
        kernel, h = _kernel_and_hash(args.kernel)
        r["input"] = {"path": os.path.abspath(kernel.path), "hash_sha256": h, "kernel": kernel.describe()}
        r["representation_evaluated"] = kernel.representation
        interp, steps, check = _run_functional(kernel, args)
        r["functional_check"] = check
        r["assumptions"].extend(interp.assumptions)
        r["prediction"] = {"dynamic_instructions": steps, "contexts": len(kernel.streams), "functional_check_status": check["status"],
                           "checked_items": check["checked"], "mismatches": len(check["mismatches"])}
        if interp.heap_allocations:
            r["prediction"]["heap_allocations"] = interp.heap_allocations
        final = {str(c): interp.contexts[c].snapshot() for c in interp.contexts}
        dump_json(final, os.path.join(out, "final-state.json"))
        dump_json({"memory": interp.memory.snapshot()}, os.path.join(out, "final-memory.json"))
        if args.trace:
            dump_json({str(c): [e.to_dict() for e in evs] for c, evs in interp.traces.items()}, os.path.join(out, "trace.json"))
        r["artifacts"]["final_state"] = os.path.join(out, "final-state.json")
        if check["status"] == "mismatch":
            r["status"] = "functional_mismatch"
            r["prediction"] = None
            r["message"] = "%d mismatch(es) against expected outputs; first: %s" % (len(check["mismatches"]), json.dumps(check["mismatches"][0]))
        elif check["status"] == "not_specified":
            r["message"] = "executed %d dynamic instructions; no expected outputs were given, so nothing was checked" % steps
        else:
            r["message"] = "executed %d dynamic instructions; all %d expected items match" % (steps, check["checked"])
        return _finish(r, out, args)
    except TwinError as e:
        return _fail(r, out, args, e)


def _traces_for(kernel, args, r):
    """Dynamic traces per context, from functional execution or static unrolling."""
    if args.trace_source == "functional":
        interp, steps, check = _run_functional(kernel, args)
        r["functional_check"] = check
        args._interp = interp
        r["assumptions"].extend(interp.assumptions)
        if check["status"] == "mismatch":
            raise FunctionalMismatch("candidate produced wrong results (%d mismatches); its timing is not reported as a valid result" % len(check["mismatches"]),
                                     {"first": check["mismatches"][0]})
        return interp.traces
    if any(s.calls_table is not None for s in kernel.streams):
        raise Unsupported("calls_table requires functional tracing")
    traces = {}
    for s in kernel.streams:
        evs, notes = tmod.static_trace(kernel, s, args.trip_count)
        traces[s.context] = evs
        r["assumptions"].extend(notes)
    r["functional_check"] = {"status": "not_run", "note": "static trace: results were not computed, so correctness is not established by this run"}
    return traces


def _select_contexts(kernel, traces, args):
    if getattr(args, "contexts", None):
        wanted = [int(x) for x in args.contexts.split(",")]
        for w in wanted:
            if w not in traces:
                raise InvalidInput("--contexts names context %d which has no stream" % w)
        return {c: traces[c] for c in wanted}
    return traces


def _simulate_core(kernel, prof, args, r):
    """Shared by simulate and batch: traces, simulation, prediction block."""
    sampling = None
    if getattr(args, "sample_loop", False):
        if args.trace_source != "functional" or getattr(args, "trip_count", None) is not None:
            raise InvalidInput("loop sampling requires functional tracing without a static trip-count override")
        config = {key: getattr(args, key, default) for key, default in smod.DEFAULTS.items()}
        config["loop"] = getattr(args, "loop", None)
        sim, res, interp, check, sampling, cpi, functional_seconds = smod.run(
            kernel, prof, config, args.max_steps, args.max_cycles, _deadline(args),
            record_issue=not getattr(args, "no_issue_log", False))
        traces = _select_contexts(kernel, interp.traces, args)
        args._interp = interp
        r["functional_check"] = check
        r["sampled"] = True
        r["python_execution_seconds_functional"] = round(functional_seconds, 4)
        r["assumptions"].extend(interp.assumptions)
        r["assumptions"].extend([
            "sampling executes and times only a functional prefix; Python functional and timing costs are reported separately",
            "one selected loop iteration is one unit_of_work.count unit; extrapolation excludes entry/exit overhead",
            "observed windows represent unsampled iterations; unseen longer periods and later control-flow changes cannot be ruled out by a finite prefix",
            "sampling spread is the last three windows' range, not a confidence interval or a native measurement"])
        if config["warmup"] is None:
            r["assumptions"].append("automatic warmup stops at the first iteration with no newly touched lines, capped at 64 iterations; this does not prove coverage of unseen input")
    else:
        traces = _select_contexts(kernel, _traces_for(kernel, args, r), args)
        sim = timing.CoreSim(kernel, prof, traces, max_cycles=args.max_cycles, deadline=_deadline(args), record_issue=not getattr(args, "no_issue_log", False))
        res = sim.run()
    r["assumptions"].extend(sim.assumptions)
    if kernel.unit_of_work.get("description") == ADAPTER_DEFAULT_UNIT:
        r["assumptions"].append("the unit of work is the adapter's default, one pass of the converted code: cycles per unit are cycles per pass until the kernel names its unit")
    units = kernel.unit_count
    if len(traces) != len(kernel.streams):
        if kernel.unit_count % len(kernel.streams):
            raise InvalidInput("unit_of_work.count (%d) is not divisible by the number of streams (%d); cannot scale it to %d active context(s)" % (kernel.unit_count, len(kernel.streams), len(traces)))
        units = kernel.unit_count // len(kernel.streams) * len(traces)
        r["assumptions"].append("unit count scaled to the %d active context(s): %d of %d units" % (len(traces), units, kernel.unit_count))
    per_unit = res["completion_cycles"] / float(units)
    pred = {"predicted_cycles": res["completion_cycles"], "predicted_cycles_per_unit": per_unit, "issue_span_cycles": res["issue_span_cycles"],
            "unit_of_work": kernel.unit_of_work.get("description"), "unit_count": units,
            "dynamic_instructions": res["dynamic_instructions"], "issue_events": res["issue_events"],
            "core_issue_utilization": res["core_issue_utilization"], "pair_fraction": res["pair_fraction"],
            "active_contexts": res["active_contexts"], "per_context": res["per_context"], "memory": res["memory"],
            "kind": "timing_prediction_core_cycles"}
    pred["frontend"] = res.get("frontend")
    if res["stub_costs"]:
        pred["stub_cycles_total"] = res["stub_cycles_total"]
        pred["stub_calls"] = {n: dict(cost, cycles_each=kernel.calls[n].get("cycles"),
                                    cycles_per_byte=kernel.calls[n].get("cycles_per_byte", 0),
                                    model=kernel.calls[n].get("model", "none"),
                                    status=kernel.calls[n].get("status", "assumed"),
                                    source=kernel.calls[n].get("source"))
                              for n, cost in sorted(res["stub_costs"].items())}
    interp = getattr(args, "_interp", None)
    args._interp = None
    if interp is not None:
        if interp.input_files:
            pred["input_files"] = interp.input_files
        if interp.heap_allocations:
            pred["heap_allocations"] = [a for a in interp.heap_allocations if a["context"] in traces]
        approx = sorted(interp.approximate_stubs) + sorted(interp.approximate_instructions)
        pred["functional_exactness"] = "exact" if not approx else "approximate: %s are not bit-exact (stub or approximate instruction)" % ", ".join(approx)
        if interp.approximate_instructions:
            pred["approximate_instructions"] = sorted(interp.approximate_instructions)
    pred["result_class"] = memory_result_class("simulate", kernel, prof, res["memory"].get("stats"), kernel.scenario)
    if res["stub_costs"] and pred["result_class"]["class"] == "calibrated_forecast":
        pred["result_class"] = {"class": "unvalidated_scenario_estimate", "reasons": ["the region calls costed stubs (%s): their cycles are inputs, not validated model output" % ", ".join(sorted(res["stub_costs"]))]}
    if sampling is not None:
        from .rollup import DEFAULT_UNVALIDATED_BAND_PCT
        model_class = pred["result_class"]
        evidence = model_class.get("evidence", {})
        pct = float(evidence.get("worst_abs_error_pct", DEFAULT_UNVALIDATED_BAND_PCT))
        lo, hi = sampling["cycles_per_iteration_band"]
        band = [max(0.0, lo - cpi * pct / 100.0), hi + cpi * pct / 100.0]
        pred.update(sampled=True, sampling=sampling, predicted_cycles=cpi * units,
                    predicted_cycles_per_unit=cpi, predicted_cycles_per_unit_band=band,
                    predicted_cycles_band=[x * units for x in band],
                    model_result_class=model_class, model_band_pct=pct,
                    sampled_completion_cycles=res["completion_cycles"])
        pred["result_class"] = {"class": "unvalidated_scenario_estimate",
                                "reasons": ["iteration sampling is not validated; shape error plus observed window spread"],
                                "shape": model_class.get("shape")}
    return sim, res, pred


def cmd_simulate(args):
    args._t0 = time.time()
    command = "sample-loop" if getattr(args, "sample_loop", False) else "simulate"
    out = _prepare_out(args, command, os.path.basename(args.kernel))
    r = base_result("timing_prediction", "ok", command, out_dir=out, scale=args.scale)
    r["budgets"] = _budgets(args)
    prof = None
    try:
        if args.scale not in ("instruction", "region", "core", "unit", "ring"):
            raise Unsupported("simulate supports instruction, region and core scales; pair and card are analytical (use bounds --scale pair|card)")
        kernel, h = _kernel_and_hash(args.kernel)
        prof, description = _scale_profile(args.profile, args.overlay, args.scale)
        r["profile"] = description
        r["calibration_status"] = _calib(prof)
        r["input"] = {"path": os.path.abspath(kernel.path), "hash_sha256": h, "kernel": kernel.describe()}
        r["representation_evaluated"] = kernel.representation
        if args.scale in ("unit", "ring"):
            from . import multicore
            if getattr(args, "sample_loop", False):
                raise Unsupported("T1-05: sample-loop at unit/ring scale is not modeled; multi-context sampling remains unsupported")
            if args.contexts:
                raise Unsupported("unit/ring uses streams[].core/context; --contexts selects a single core only")
            if args.trace_source != "functional":
                raise Unsupported("unit/ring needs functional traces to reject inter-stream communication")
            traces = _traces_for(kernel, args, r)
            pred, assumptions, elapsed, issue_log = multicore.simulate(
                kernel, prof, traces, args.scale, args.max_cycles, _deadline(args), not args.no_issue_log)
            interp = args._interp
            if interp is not None:
                approx = sorted(interp.approximate_stubs | interp.approximate_instructions)
                pred["functional_exactness"] = "exact" if not approx else "approximate: " + ", ".join(approx)
                if interp.heap_allocations:
                    pred["heap_allocations"] = interp.heap_allocations
            r["prediction"] = pred
            r["parameters_used"] = prof.used_summary()
            r["assumptions"].extend(assumptions)
            r["input"]["kernel"] = kernel.describe()
            r["limiting_constraints"] = [{"core": c["core"], **v} for c in pred["cores"] for v in timing.limiting_constraints(c)]
            r["python_execution_seconds_simulation"] = elapsed
            if issue_log:
                dump_json(issue_log, os.path.join(out, "issue-log.json"))
                r["artifacts"]["issue_log"] = os.path.join(out, "issue-log.json")
            args._interp = None
            return _finish(r, out, args)
        if kernel.multicore and len({s.core for s in kernel.streams}) > 1:
            raise InvalidInput("multiple cores require --scale unit or ring")
        sim, res, pred = _simulate_core(kernel, prof, args, r)
        r["parameters_used"] = prof.used_summary()
        r["prediction"] = pred
        r["limiting_constraints"] = timing.limiting_constraints(res)
        r["python_execution_seconds_simulation"] = res["python_seconds"]
        if sim.issue_log:
            dump_json(sim.issue_log, os.path.join(out, "issue-log.json"))
            r["artifacts"]["issue_log"] = os.path.join(out, "issue-log.json")
        r["message"] = "predicted %d core cycles (%.3f per unit) for %d dynamic instructions on %d context(s); %s%s" % (
            pred["predicted_cycles"], pred["predicted_cycles_per_unit"], res["dynamic_instructions"], len(res["active_contexts"]),
            pred["result_class"]["class"], "; SYNTHETIC profile" if prof.synthetic else "")
        if "stub_cycles_total" in pred:
            r["message"] += "; total stub cycles: %d (sum of declared costs across contexts)" % pred["stub_cycles_total"]
        return _finish(r, out, args)
    except TwinError as e:
        if prof is not None:
            r["parameters_used"] = prof.used_summary()
        return _fail(r, out, args, e)


def cmd_bounds(args):
    args._t0 = time.time()
    out = _prepare_out(args, "bounds", os.path.basename(args.kernel or args.params or "bounds"))
    r = base_result("analytical_bound", "ok", "bounds", out_dir=out, scale=args.scale)
    prof = None
    try:
        prof = load_profile(args.profile, args.overlay)
        r["profile"] = prof.describe()
        r["calibration_status"] = _calib(prof)
        if args.scale in ("pair", "card"):
            if not args.params:
                raise NeedsParameters("%s scale needs --params file.json (see references/analytic-scales.md)" % args.scale)
            params = load_json(args.params, "analytic params")
            r["input"] = {"path": os.path.abspath(args.params), "hash_sha256": sha256_of_obj(params)}
            r["result_type"] = "analytical_scenario_estimate"
            est = analytic.pair_estimate(prof, params) if args.scale == "pair" else analytic.card_estimate(prof, params)
            r["assumptions"].extend(est.pop("assumptions"))
            est["result_class"] = {"total": "unvalidated_scenario_estimate",
                                   "memory_term": "conditional_bound given the stated sustained bandwidth (a byte-count over a measured or declared rate)" if args.scale == "card" else "unvalidated_scenario_estimate",
                                   "note": "no pair/card prediction has been compared with a native run"}
            r["prediction"] = est
            r["parameters_used"] = prof.used_summary()
            r["message"] = "%s analytical scenario estimate (%d scenario(s)); not a cycle simulation; unvalidated_scenario_estimate" % (args.scale, len(est["scenarios"]))
            return _finish(r, out, args)
        if not args.kernel:
            raise InvalidInput("bounds at instruction/region/core scale needs a kernel")
        kernel, h = _kernel_and_hash(args.kernel)
        r["input"] = {"path": os.path.abspath(kernel.path), "hash_sha256": h, "kernel": kernel.describe()}
        r["representation_evaluated"] = kernel.representation
        assumptions = []

        def assume(t):
            if t not in assumptions:
                assumptions.append(t)
        if args.loop:
            body_events = None
            if args.trace_source == "functional":
                try:
                    traces = _traces_for(kernel, args, r)
                    body_events = {}
                    for c, evs in traces.items():
                        m = {}
                        for e in evs:
                            m.setdefault(e.insn.id, e)
                        body_events[c] = m
                except Unsupported:
                    body_events = None
            res = bmod.loop_bounds(kernel, prof, assume, body_events)
            r["prediction"] = res
            r["message"] = "loop lower bound over the STATIC body (every instruction of the loop body once, both arms of a branch): MII %d cycles/iteration (ResMII %d, RecMII %s), one-iteration critical path %d cycles; conditional_bound" % (
                res["mii_cycles_per_iteration"], res["res_mii"], res["rec_mii"], res["iteration_critical_path_cycles"])
        else:
            traces = _select_contexts(kernel, _traces_for(kernel, args, r), args)
            res = bmod.trace_bounds(kernel, prof, traces, assume)
            r["prediction"] = res
            r["message"] = "trace lower bound: %d cycles (binding term: %s); conditional_bound" % (res["lower_bound_cycles"], res["binding_term"])
            if args.search:
                ctx = sorted(traces.keys())[0]
                if len(traces) != 1:
                    raise Unsupported("--search needs exactly one active context (use --contexts)")

                def factory(tr):
                    return timing.CoreSim(kernel, prof, tr, max_cycles=args.max_cycles, deadline=None, record_issue=False)
                sres = bmod.search_optimal_order(kernel, prof, traces, ctx, args.max_orders, _deadline(args), factory)
                sres["claim"] = ("proven optimum within the search space (dependency-preserving reorderings of this straight-line block, same instructions, same model)"
                                 if sres["space_exhausted"] else "best found; the search space was NOT exhausted, so no optimality claim")
                if sres["best_cycles"] is not None and sres["best_cycles"] == res["lower_bound_cycles"]:
                    sres["claim"] += "; matches the analytical lower bound"
                r["result_type"] = "search"
                r["search"] = sres
                r["message"] += "; reorder search: best %s cycles over %d orders (%s)" % (sres["best_cycles"], sres["orders_evaluated"], "exhausted" if sres["space_exhausted"] else "budget hit")
                if not sres["space_exhausted"]:
                    r["status"] = "budget_exhausted"
        r["prediction"]["result_class"] = memory_result_class("bound", kernel, prof)
        r["assumptions"].extend(assumptions)
        r["parameters_used"] = prof.used_summary()
        return _finish(r, out, args)
    except TwinError as e:
        if prof is not None:
            r["parameters_used"] = prof.used_summary()
        return _fail(r, out, args, e)


def cmd_schedule(args):
    """Export ordinary kernels so batch uses its existing frozen-profile path."""
    import copy
    from . import scheduling
    args._t0 = time.time()
    out = _prepare_out(args, "schedule", os.path.basename(args.kernel))
    r = base_result("search", "ok", "schedule", out_dir=out, scale="core")
    try:
        kernel = load_kernel(args.kernel)
        prof = load_profile(args.profile, args.overlay)
        r["profile"] = prof.describe()
        r["calibration_status"] = _calib(prof)
        result = scheduling.explore(kernel, prof, method=args.method, seed=args.seed,
                                    max_states=args.max_states, beam_width=args.beam_width,
                                    lookahead=args.lookahead)
        r.update(result)
        r["prediction"] = {k: v for k, v in result["candidate"].items() if k not in ("kernel", "gas")}
        # Input files retain their meaning after export to a different directory.
        def export(raw, name):
            raw = copy.deepcopy(raw)
            def resolve(value):
                if isinstance(value, dict):
                    if isinstance(value.get("file"), str) and not os.path.isabs(value["file"]):
                        value["file"] = os.path.abspath(os.path.join(kernel.dir, value["file"]))
                    for child in value.values():
                        resolve(child)
                elif isinstance(value, list):
                    for child in value:
                        resolve(child)
            resolve(raw)
            path = os.path.join(out, name)
            dump_json(raw, path)
            return path
        r["artifacts"]["candidate_kernel"] = export(result["candidate"]["kernel"], "candidate.json")
        r["artifacts"]["baseline_kernel"] = export(scheduling._normalized(kernel), "baseline.json")
        gas_path = os.path.join(out, "candidate.s")
        with open(gas_path, "w", encoding="utf-8") as f:
            f.write(result["candidate"]["gas"])
        r["artifacts"]["candidate_gas"] = gas_path
        profile_arg = os.path.abspath(args.profile) if os.path.isfile(args.profile) else args.profile
        manifest = {"schema": BATCH_SCHEMA, "name": kernel.name + " schedules", "profile": profile_arg,
                    "overlays": [os.path.abspath(p) for p in args.overlay], "frozen_profile_hash": prof.hash,
                    "baseline": "baseline", "queue_uncertain": False,
                    "candidates": [{"name": "baseline", "kernel": "baseline.json"},
                                   {"name": args.method, "kernel": "candidate.json"}]}
        manifest_path = os.path.join(out, "batch.json")
        dump_json(manifest, manifest_path)
        r["artifacts"]["batch_manifest"] = manifest_path
        r["message"] = "%s: %d cycles (baseline %d, bound %d); %s" % (
            args.method, result["candidate"]["cycles"], result["baseline_cycles"],
            result["lower_bound_cycles"], result["result_class"]["class"])
        return _finish(r, out, args)
    except TwinError as e:
        return _fail(r, out, args, e)


def _scale_profile(name, overlays, scale):
    core = load_profile(name, overlays)
    prof = load_profile(name, [resource_path("profiles", "ring-7120.json")] + list(overlays)) if scale in ("unit", "ring") else core
    description = prof.describe()
    description.update(core_profile_hash=core.hash,
                       multicore_overlay_hash=prof.hash if scale in ("unit", "ring") else None)
    return prof, description


def _context_units(kernel_description):
    units = kernel_description.get("unit_of_work") or {}
    count = parse_int(units.get("count"), "unit_of_work.count")
    contexts = kernel_description.get("contexts") or []
    if (isinstance(count, bool) or not isinstance(count, int) or count <= 0 or not contexts
            or count % len(contexts)):
        raise InvalidInput("cross-scale comparison requires a positive integral unit_of_work.count per context")
    return dict(units, count=count // len(contexts))


def _cross_scale_problems(a, b):
    problems = []
    if any(x.get("scale") not in ("core", "unit", "ring") or x.get("result_type") != "timing_prediction" for x in (a, b)):
        problems.append("cross-scale mode requires core/unit/ring timing predictions")
    pa, pb = a.get("profile") or {}, b.get("profile") or {}
    if not pa.get("core_profile_hash") or pa.get("core_profile_hash") != pb.get("core_profile_hash"):
        problems.append("core profile hash differs or is missing; regenerate both predictions")
    if pa.get("multicore_overlay_hash") and pb.get("multicore_overlay_hash") and pa["multicore_overlay_hash"] != pb["multicore_overlay_hash"]:
        problems.append("multicore overlay hash differs")
    ka, kb = [(x.get("input") or {}).get("kernel") or {} for x in (a, b)]
    try:
        if _context_units(ka) != _context_units(kb):
            problems.append("unit of work per context differs")
    except InvalidInput as e:
        problems.append(e.message)
    if {k: v for k, v in ka.get("scenario", {}).items() if k != "multicore"} != {k: v for k, v in kb.get("scenario", {}).items() if k != "multicore"}:
        problems.append("memory/branch scenario differs")
    return problems


def _per_context_cycles(pred, description):
    # Completion envelope per replicated context workload, not aggregate throughput.
    return pred["predicted_cycles"] / _context_units(description)["count"]


def cmd_compare(args):
    args._t0 = time.time()
    out = _prepare_out(args, "compare", "")
    r = base_result("comparison", "ok", "compare", out_dir=out)
    try:
        a = load_json(args.baseline, "baseline result")
        b = load_json(args.candidate, "candidate result")
        r["input"] = {"baseline": os.path.abspath(args.baseline), "candidate": os.path.abspath(args.candidate),
                      "baseline_hash": sha256_of_file(args.baseline), "candidate_hash": sha256_of_file(args.candidate)}
        problems = []
        cross = args.cross_scale
        for key in (("engine_version", "result_type") if cross else ("engine_version", "result_type", "scale")):
            if a.get(key) != b.get(key):
                problems.append("%s differs: %r vs %r" % (key, a.get(key), b.get(key)))
        pa, pb = a.get("profile") or {}, b.get("profile") or {}
        if not cross and pa.get("hash") != pb.get("hash"):
            problems.append("profile hash differs (%s vs %s): the model changed between baseline and candidate" % ((pa.get("hash") or "")[:12], (pb.get("hash") or "")[:12]))
        ka, kb = (a.get("input") or {}).get("kernel") or {}, (b.get("input") or {}).get("kernel") or {}
        if cross:
            problems.extend(_cross_scale_problems(a, b))
        if not cross and ka.get("scenario") != kb.get("scenario"):
            problems.append("memory/branch scenario differs")
        if not cross and ka.get("unit_of_work") != kb.get("unit_of_work"):
            problems.append("unit of work differs: %r vs %r" % (ka.get("unit_of_work"), kb.get("unit_of_work")))
        if ka.get("numerical_policy") != kb.get("numerical_policy"):
            problems.append("numerical policy differs")
        for name, res in (("baseline", a), ("candidate", b)):
            if res.get("status") != "ok":
                problems.append("%s status is %s, not ok" % (name, res.get("status")))
            fc = (res.get("functional_check") or {}).get("status")
            if fc not in ("ok",):
                r["assumptions"].append("%s functional check: %s (its timing stands without a verified result)" % (name, fc))
        r["prediction"] = {"baseline_status": a.get("status"), "candidate_status": b.get("status"), "compatible": not problems}
        if problems:
            r["status"] = "incompatible"
            r["prediction"] = None
            r["message"] = "results are not comparable: " + "; ".join(problems)
            r["incompatibilities"] = problems
            return _finish(r, out, args)
        pa_, pb_ = a.get("prediction") or {}, b.get("prediction") or {}
        rows = []
        if cross:
            base, cand = _per_context_cycles(pa_, ka), _per_context_cycles(pb_, kb)
            rows.append(dict(metric="per_context_cycles_per_unit", baseline=base, candidate=cand,
                             delta=cand-base, ratio_candidate_over_baseline=cand/base if base else None))
            r["prediction"]["scales"] = {"baseline": a["scale"], "candidate": b["scale"]}
        for key in ("predicted_cycles", "predicted_cycles_per_unit", "issue_span_cycles", "lower_bound_cycles", "mii_cycles_per_iteration",
                    "iteration_critical_path_cycles", "dynamic_instructions", "issue_events", "core_issue_utilization", "pair_fraction"):
            if key in pa_ and key in pb_ and isinstance(pa_[key], (int, float)) and isinstance(pb_[key], (int, float)):
                base, cand = pa_[key], pb_[key]
                rows.append({"metric": key, "baseline": base, "candidate": cand, "delta": cand - base,
                             "ratio_candidate_over_baseline": (cand / base) if base else None})
        r["prediction"]["metrics"] = rows
        r["prediction"]["scenarios"] = rows
        r["prediction"]["result_class"] = {"baseline": (pa_.get("result_class") or {}).get("class"), "candidate": (pb_.get("result_class") or {}).get("class"),
                                           "note": "a ranking between two unvalidated estimates is itself unvalidated; see the held-out ranking reliability in references/validation.md"}
        if cross:
            r["prediction"]["result_class"]["class"] = "unvalidated_scenario_estimate"
        assum_a, assum_b = set(a.get("assumptions") or []), set(b.get("assumptions") or [])
        r["prediction"]["assumptions_only_in_baseline"] = sorted(assum_a - assum_b)
        r["prediction"]["assumptions_only_in_candidate"] = sorted(assum_b - assum_a)
        main = next((x for x in rows if x["metric"] in ("per_context_cycles_per_unit", "predicted_cycles_per_unit", "lower_bound_cycles", "mii_cycles_per_iteration")), None)
        if main:
            r["message"] = "%s: baseline %s, candidate %s (ratio %.4f); %s" % (
                main["metric"], _fmt(main["baseline"]), _fmt(main["candidate"]), main["ratio_candidate_over_baseline"] or 0,
                "same engine, core profile, core scenario and work per context; completion envelopes of finite runs, which no card measurement was compared with: a direction, not a quantity" if cross else "same engine, profile and scenario")
        else:
            r["message"] = "comparable results; no common numeric metric found"
        return _finish(r, out, args)
    except TwinError as e:
        return _fail(r, out, args, e)


def _fmt(v):
    return ("%.4f" % v) if isinstance(v, float) else str(v)


def _plain_options(args):
    """The options of a command as plain data, for work that another process may do."""
    return {k: v for k, v in vars(args).items() if not k.startswith("_") and not callable(v)}


def _batch_candidate(task, identity_only=False):
    """One candidate of a batch, in whichever process computes it: (its row, the parameters it consulted,
    each as the profile of its scale has it).

    reference: what every candidate of a cross-scale batch is held to, the identity of the first
    candidate that has one. identity_only: return that identity (None if the candidate has none)."""
    c, options, man, base_dir, cross, reference = task
    args = argparse.Namespace(**options)
    prof = load_profile(man.get("profile", args.profile), list(man.get("overlays", [])) + list(args.overlay or []))
    name = c.get("name") or os.path.basename(c["kernel"])
    kpath = referenced_path(base_dir, c["kernel"], "candidate kernel")
    row = {"name": name, "kernel": kpath, "status": "ok", "message": None, "uncertain": False}
    cargs = argparse.Namespace(**vars(args))
    cargs.trace_source = c.get("trace_source", "functional")
    cargs.trip_count = c.get("trip_count")
    cargs.contexts = c.get("contexts")
    cargs.no_issue_log = True
    scale = c.get("scale", "core")
    row["scale"] = scale
    sub = {"assumptions": [], "functional_check": {"status": "not_run"}}
    try:
        kernel, h = _kernel_and_hash(kpath)
        if c.get("shape"):
            kernel.raw.setdefault("provenance", {})["shape"] = c["shape"]
        row["kernel_hash"] = h
        if scale not in ("core", "unit", "ring") or (scale != "core" and not cross):
            raise InvalidInput("batch unit/ring candidates require --cross-scale (or cross_scale: true)")
        if scale == "core" and len({s.core for s in kernel.streams}) > 1:
            raise InvalidInput("multiple cores require a unit/ring candidate scale")
        selected, profile_info = _scale_profile(man.get("profile", args.profile),
                                               list(man.get("overlays", [])) + list(args.overlay or []), scale)
        if cross:
            identity = dict(scale=scale, result_type="timing_prediction", profile=profile_info,
                            input={"kernel": kernel.describe()})
            if identity_only:
                return identity
            if reference is not None:
                problems = _cross_scale_problems(reference, identity)
                if reference["input"]["kernel"]["numerical_policy"] != kernel.describe()["numerical_policy"]:
                    problems.append("numerical policy differs")
                if problems:
                    raise InvalidInput("cross-scale batch: " + "; ".join(problems))
        if scale == "core":
            sim, res, pred = _simulate_core(kernel, selected, cargs, sub)
        else:
            from . import multicore
            if cargs.contexts or cargs.trace_source != "functional":
                raise Unsupported("unit/ring batch needs all placed contexts and functional traces")
            traces = _traces_for(kernel, cargs, sub)
            pred, assumptions, elapsed, issue_log = multicore.simulate(
                kernel, selected, traces, scale, args.max_cycles, _deadline(args, scale), False)
            stats = {}
            for tile in pred["cores"]:
                for key, value in tile["memory"]["stats"].items():
                    if isinstance(value, (int, float)):
                        stats[key] = stats.get(key, 0) + value
            res = {"memory": {"stats": stats},
                   "per_context": {key: value for tile in pred["cores"] for key, value in tile["per_context"].items()},
                   "core_issue_utilization": sum(tile["issue_events"] for tile in pred["cores"]) /
                                             max(1, sum(tile["issue_span_cycles"] for tile in pred["cores"]))}
            sub["assumptions"].extend(assumptions)
        prof.used.update(selected.used)
        row["profile"] = profile_info
        if cross:
            row["per_context_cycles_per_unit"] = _per_context_cycles(pred, kernel.describe())
            pred["result_class"] = {"class": "unvalidated_scenario_estimate"}
        row.update({"predicted_cycles": pred["predicted_cycles"], "predicted_cycles_per_unit": pred["predicted_cycles_per_unit"],
                    "functional_check": sub["functional_check"]["status"], "result_class": pred["result_class"]["class"],
                    "limiting": [x.get("constraint") for x in timing.limiting_constraints(res)[:2]],
                    "memory": {k: res["memory"]["stats"].get(k) for k in ("l1_hits", "l2_hits", "memory", "prefetches", "tlb_misses")},
                    "unit_of_work": pred["unit_of_work"]})
        try:
            if scale != "core":
                raise Unsupported("core bounds do not describe a unit/ring envelope")
            tr = _select_contexts(kernel, fmod.run_functional(kernel)[0].traces, cargs)
            b = bmod.trace_bounds(kernel, prof, tr, lambda t: None)
            row["lower_bound_cycles"] = b["lower_bound_cycles"]
            row["gap_to_bound"] = round(pred["predicted_cycles"] / float(b["lower_bound_cycles"]), 3) if b["lower_bound_cycles"] else None
        except TwinError:
            pass
        mem = row["memory"]
        if row["result_class"] == "unvalidated_scenario_estimate" and (mem.get("l2_hits") or mem.get("memory")):
            row["uncertain"] = True
            row["message"] = "memory behaviour beyond L1 is modeled, not validated"
    except TwinError as e:
        if identity_only:
            return None
        row["status"] = e.status
        row["message"] = e.message
        if isinstance(e, BudgetExhausted):
            _say_truncated(row, e, args, scale)
        row["uncertain"] = True
    if identity_only:
        return None
    return row, dict(prof.used)


def cmd_batch(args):
    """Evaluate a candidate batch off-card with a frozen model profile; rank; send uncertain cases to the queue."""
    args._t0 = time.time()
    out = _prepare_out(args, "batch", os.path.basename(args.manifest))
    r = base_result("comparison", "ok", "batch", out_dir=out, scale="core")
    prof = None
    try:
        man = load_json(args.manifest, "batch manifest")
        if man.get("schema") != BATCH_SCHEMA:
            raise InvalidInput("batch manifest schema must be %r" % BATCH_SCHEMA)
        base_dir = os.path.dirname(os.path.abspath(args.manifest))
        _check_manifest(man, base_dir)
        prof = load_profile(man.get("profile", args.profile), list(man.get("overlays", [])) + list(args.overlay or []))
        r["profile"] = prof.describe()
        r["calibration_status"] = _calib(prof)
        frozen = man.get("frozen_profile_hash")
        if frozen and frozen != prof.hash:
            raise InvalidInput("manifest freezes profile hash %s... but the loaded profile hashes to %s...; the model changed, so the batch is not comparable with earlier runs" % (frozen[:12], prof.hash[:12]))
        r["input"] = {"path": os.path.abspath(args.manifest), "hash_sha256": sha256_of_obj(man)}
        cands = man.get("candidates") or []
        if not cands:
            raise InvalidInput("manifest has no candidates")
        too_close = float(man.get("too_close_fraction", 0.05))
        cross = args.cross_scale or man.get("cross_scale", False)
        rows = []
        queue = []
        options = _plain_options(args)
        reference = None
        if cross:       # every candidate is held to the first one that can be ranked across scales
            for c in cands:
                reference = _batch_candidate((c, options, man, base_dir, cross, None), identity_only=True)
                if reference is not None:
                    break
        # the candidates are independent simulations: several of them run on several host processors
        work = {}
        for row, used in jobs.run(_batch_candidate, [(c, options, man, base_dir, cross, reference) for c in cands], args.jobs, stats=work):
            prof.used.update(used)
            rows.append(row)
        r["host_execution"] = _host_execution(args, work)
        ok_rows = [x for x in rows if x["status"] == "ok"]
        rank_metric = "per_context_cycles_per_unit" if cross else "predicted_cycles_per_unit"
        ok_rows.sort(key=lambda x: x[rank_metric])
        baseline_name = man.get("baseline")
        base_row = next((x for x in ok_rows if x["name"] == baseline_name), None)
        for i, x in enumerate(ok_rows):
            x["rank"] = i + 1
            if base_row:
                x["ratio_to_baseline"] = round(x[rank_metric] / base_row[rank_metric], 4)
                if x is not base_row and abs(x["ratio_to_baseline"] - 1.0) < too_close:
                    x["uncertain"] = True
                    x["message"] = ((x.get("message") or "") + "; " if x.get("message") else "") + "within %.0f%% of the baseline: too close for the model to rank" % (100 * too_close)
        queued_names = [x["name"] for x in rows if x["uncertain"]]
        if args.queue:
            for x in rows:
                if x["uncertain"]:
                    qdir = os.path.join(out, "queue", folder_name(x["name"]))
                    try:
                        kernel, h = _kernel_and_hash(x["kernel"])
                        os.makedirs(qdir, exist_ok=True)
                        nmod.prepare_native(kernel, prof, qdir, h, None)
                        x["queue_request"] = qdir
                        queue.append(x["name"])
                    except TwinError as e:
                        x["queue_request_error"] = "%s: %s" % (e.status, e.message)
        r["prediction"] = {"kind": "batch_ranking", "profile_hash": prof.hash, "candidates": rows, "ranking": [x["name"] for x in ok_rows],
                           "baseline": baseline_name, "queued_for_native": queued_names,
                           "result_class": {"ranking": "unvalidated_scenario_estimate unless every ranked candidate is a calibrated_forecast; see references/validation.md for the measured ranking reliability of this model"}}
        r["parameters_used"] = prof.used_summary()
        r["prediction"]["ranking_metric"] = rank_metric
        if cross:
            r["scale"] = "cross-scale"
            r["prediction"]["result_class"]["class"] = "unvalidated_scenario_estimate"
            r["assumptions"].append("cross-scale ranking uses completion-envelope cycles per context unit of finite runs, which no card measurement was compared with: report it as a direction")
        r["message"] = "%d candidates: %d ranked, %d not evaluable, %d sent to the native queue (%s)" % (
            len(rows), len(ok_rows), len(rows) - len(ok_rows), len(queue), ", ".join(queue) if queue else "none")
        r["assumptions"].append("Produce native requests by rerunning batch with --queue; requests are written under <out>/queue/<candidate>/.")
        L = ["# Batch %s" % man.get("name", os.path.basename(args.manifest)), "", "Profile %s hash %s (frozen: %s). Every number is a model output." % (prof.id, prof.hash[:12], "yes" if frozen else "no"), "",
             "| rank | candidate | status | cycles/unit | ratio to baseline | class | functional | limiting | bound gap | uncertain -> queue |", "|---:|---|---|---:|---:|---|---|---|---:|---|"]
        if cross:
            L[4] = L[4].replace("cycles/unit", "cycles/context unit")
        for x in sorted(rows, key=lambda y: (y.get("rank") or 999)):
            L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                x.get("rank", "-"), x["name"], x["status"] if x["status"] == "ok" else "%s: %s" % (x["status"], (x["message"] or "")[:80]),
                ("%.3f" % x[rank_metric]) if x.get(rank_metric) is not None else "-",
                x.get("ratio_to_baseline", "-"), x.get("result_class", "-"), x.get("functional_check", "-"), ", ".join(x.get("limiting", [])),
                x.get("gap_to_bound", "-"), ("yes -> " + os.path.basename(x["queue_request"])) if x.get("queue_request") else ("yes" if x["uncertain"] else "no")))
        L.extend(["", "Candidates eligible for native requests: %s." % (", ".join(queued_names) if queued_names else "none"),
                  "Produce requests by rerunning with `--queue`; files are written under `<out>/queue/<candidate>/`."])
        with open(os.path.join(out, "batch.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(L) + "\n")
        r["artifacts"]["batch_md"] = os.path.join(out, "batch.md")
        return _finish(r, out, args, extra_print=L[4:])
    except TwinError as e:
        return _fail(r, out, args, e)


def cmd_prepare_native(args):
    args._t0 = time.time()
    out = _prepare_out(args, "prepare-native", os.path.basename(args.kernel))
    r = base_result("native_request", "ok", "prepare-native", out_dir=out, scale="core")
    try:
        kernel, h = _kernel_and_hash(args.kernel)
        prof = load_profile(args.profile, args.overlay)
        r["profile"] = prof.describe()
        r["calibration_status"] = _calib(prof)
        r["input"] = {"path": os.path.abspath(kernel.path), "hash_sha256": h, "kernel": kernel.describe()}
        r["representation_evaluated"] = kernel.representation
        if args.check:
            interp, steps, check = _run_functional(kernel, args)
            r["functional_check"] = check
            if check["status"] == "mismatch":
                raise FunctionalMismatch("kernel's expected outputs do not match the model; fix the kernel before requesting card time", {"first": check["mismatches"][0]})
        req = nmod.prepare_native(kernel, prof, out, h, args.prediction)
        r["prediction"] = None
        r["native_request"] = {"request_hash": req["request_hash_sha256"], "files": sorted(os.listdir(out))}
        r["assumptions"].append("prepare-native generated code without contacting any card; kernel.S and driver.c must be reviewed and built with the k1om toolchain by the queue operator")
        r["message"] = "native request written (hash %s...); nothing was executed on hardware" % req["request_hash_sha256"][:12]
        return _finish(r, out, args)
    except TwinError as e:
        return _fail(r, out, args, e)


def cmd_import_native(args):
    args._t0 = time.time()
    out = _prepare_out(args, "import-native", os.path.basename(args.measurement))
    r = base_result("imported_native_measurement", "ok", "import-native", out_dir=out)
    try:
        res = nmod.import_native(args.measurement, args.request, out, args.prediction)
        r["input"] = {"path": os.path.abspath(args.measurement), "hash_sha256": sha256_of_file(args.measurement)}
        r["prediction"] = None
        r["imported"] = res
        r["message"] = "imported native measurement %s (%d result rows)%s%s" % (
            res["measurement"]["job_id"], len(res["measurement"]["results"]),
            "; overlay profile written" if res["overlay_written"] else "; no parameters to overlay",
            "; compared with prediction" if res["comparison"] else "")
        if res["comparison"]:
            r["prediction"] = {"kind": "prediction_vs_native", "scenarios": res["comparison"]["rows"]}
        return _finish(r, out, args)
    except TwinError as e:
        return _fail(r, out, args, e)


# --- parser --------------------------------------------------------------------------------------

def _rollup_side(task):
    """One side of one region of a roll-up, in whichever process computes it: (its result, the assumptions
    of its simulation, the parameters it consulted, what the two sides of a region must have in common)."""
    kpath, name, sampled, sampling, options, profile, overlays = task
    args = argparse.Namespace(**options)
    prof = load_profile(profile, overlays)
    sub = {"assumptions": []}
    common = None
    try:
        kernel, h = _kernel_and_hash(kpath)
        common = [kernel.scenario, kernel.numerical_policy, kernel.unit_of_work.get("description")]
        if sampled:
            config = smod.options(sampling)
            for key, value in config.items():
                setattr(args, key, value)
            args.sample_loop = True
        sim, res, pred = _simulate_core(kernel, prof, args, sub)
        side = {"status": "ok", "kernel": name, "kernel_hash": h, "cycles_per_unit": pred["predicted_cycles_per_unit"],
                "result_class": pred["result_class"], "limiting": timing.limiting_constraints(res)[:2]}
        if pred.get("sampled"):
            side.update(sampled=True, sampling=pred["sampling"],
                        model_result_class=pred["model_result_class"],
                        cycles_per_unit_band=pred["predicted_cycles_per_unit_band"])
        return side, sub["assumptions"], dict(prof.used), common
    except TwinError as e:
        side = {"status": e.status, "kernel": name, "message": e.message}
        if isinstance(e, BudgetExhausted):
            _say_truncated(side, e, args, "core")
        return side, [], dict(prof.used), common


def cmd_rollup(args):
    """Program-level roll-up: per-region predicted ratios weighted by each region's measured share of run time."""
    from . import rollup as rmod
    args._t0 = time.time()
    out = _prepare_out(args, "rollup", os.path.basename(args.manifest))
    r = base_result("program_rollup", "ok", "rollup", out_dir=out, scale="region")
    try:
        m = rmod.load_rollup(args.manifest)
        base_dir = os.path.dirname(os.path.abspath(args.manifest))
        _check_manifest(m, base_dir)
        prof = load_profile(m.get("profile", args.profile), args.overlay)
        if m.get("frozen_profile_hash") and m["frozen_profile_hash"] != prof.hash:
            raise InvalidInput("the manifest freezes profile hash %s... but %s resolves to %s...; rerun with the frozen profile or re-freeze the manifest" % (
                m["frozen_profile_hash"][:12], prof.id, prof.hash[:12]))
        r["profile"] = prof.describe()
        r["calibration_status"] = _calib(prof)
        r["input"] = {"path": os.path.abspath(args.manifest), "hash_sha256": sha256_of_obj(m), "manifest": {k: m.get(k) for k in ("name", "program", "card")}}
        band_default = float(m.get("unvalidated_band_pct", rmod.DEFAULT_UNVALIDATED_BAND_PCT))
        regions = []
        specs = rmod.region_specs(m)
        options = _plain_options(args)
        tasks = [(os.path.join(base_dir, reg[side]), reg[side], side in reg.get("sampling", {}), reg.get("sampling", {}).get(side),
                  options, m.get("profile", args.profile), list(args.overlay or []))
                 for reg in specs for side in ("baseline", "candidate") if reg.get(side) is not None]
        # the two sides of every region are independent simulations: several of them run on several host processors
        work = {}
        simulated = jobs.run(_rollup_side, tasks, args.jobs, stats=work)
        for reg in specs:
            row = {"name": reg["name"], "share": float(reg["share"]), "share_source": reg.get("share_source")}
            if "phase" in reg:
                row.update(phase=reg["phase"], share_within_phase=reg["share_within_phase"])
            sides = {}
            kernels = {}
            for side in ("baseline", "candidate"):
                if reg.get(side) is None:
                    continue
                sides[side], assumptions, used, kernels[side] = next(simulated)
                prof.used.update(used)
                for a in assumptions:
                    if a not in r["assumptions"]:
                        r["assumptions"].append(a)
            row.update(sides)
            row["sampled"] = any(s.get("sampled") for s in sides.values())
            if "candidate" not in sides:
                row.update(ratio=1.0, band_pct=0.0, note="no candidate: region unchanged")
            elif sides["baseline"]["status"] == "ok" and sides["candidate"]["status"] == "ok":
                if kernels["baseline"] != kernels["candidate"]:
                    raise InvalidInput("region %s baseline/candidate differ in scenario, numerical policy or unit of work" % reg["name"])
                row["ratio"] = sides["candidate"]["cycles_per_unit"] / sides["baseline"]["cycles_per_unit"]
                b1, basis1 = rmod.band_of(sides["baseline"].get("model_result_class", sides["baseline"]["result_class"]), band_default)
                b2, basis2 = rmod.band_of(sides["candidate"].get("model_result_class", sides["candidate"]["result_class"]), band_default)
                row["band_pct"] = max(b1, b2)
                row["band_basis"] = basis1 if b1 >= b2 else basis2
                if row["sampled"]:
                    spread = {}
                    for side, result in sides.items():
                        mid = result["cycles_per_unit"]
                        spread[side] = result.get("sampling", {}).get("cycles_per_iteration_band", [mid, mid])
                    if spread["baseline"][0] <= 0:
                        raise InvalidInput("sampled baseline has a nonpositive cycles-per-unit lower bound")
                    error = row["ratio"] * row["band_pct"] / 100.0
                    row["ratio_band"] = [max(0.0, spread["candidate"][0] / spread["baseline"][1] - error),
                                         spread["candidate"][1] / spread["baseline"][0] + error]
                    row["band_basis"] += " plus propagated sampling spread"
            else:
                bad = [s for s in ("baseline", "candidate") if sides[s]["status"] != "ok"]
                row.update(ratio=None, note="not modeled (%s): %s" % (", ".join(bad), "; ".join(sides[s]["message"] for s in bad)[:300]))
            regions.append(row)
        simulated.close()
        usable = [x for x in regions if x.get("ratio") is not None]
        skipped = [x for x in regions if x.get("ratio") is None]
        bw = None
        card = m.get("card")
        if card:
            bw = prof.get_sub("card.sustained_bandwidth_gbs", card.get("traffic", "read_modify_write"))
        summary = rmod.combine(usable, m.get("program"), card, bw)
        summary["regions_not_modeled"] = [{"name": x["name"], "share": x["share"], "reason": x["note"]} for x in skipped]
        summary["result_class"] = rmod.result_class(usable, skipped)
        if "phases" in m:
            summary["phases"] = rmod.phase_results(m, regions)
        summary["sampled"] = any(x["sampled"] for x in regions)
        summary["kind"] = "program_rollup"
        r["prediction"] = dict(summary, regions=regions)
        r["parameters_used"] = prof.used_summary()
        r["host_execution"] = _host_execution(args, work)
        lines = ["%-40s share %5.1f%%  ratio %s  band +/-%s%%" % (x["name"][:40], 100 * x["share"], ("%.4f" % x["ratio"]) if x.get("ratio") is not None else "not modeled",
                                                                 ("%.0f" % x["band_pct"]) if x.get("band_pct") is not None else "-") for x in regions]
        lines.append("modeled share %.1f%%; predicted time ratio %.4f (band %.4f to %.4f)" % (100 * summary["modeled_share_of_run_time"], summary["predicted_time_ratio"],
                                                                                              summary["predicted_time_ratio_band"][0], summary["predicted_time_ratio_band"][1]))
        if "predicted_candidate_per_unit" in summary:
            lines.append("%s: measured baseline %s -> predicted %s (band %s to %s)" % (summary["unit"], summary["measured_baseline_per_unit"], summary["predicted_candidate_per_unit"],
                                                                                         summary["predicted_candidate_per_unit_band"][0], summary["predicted_candidate_per_unit_band"][1]))
        r["message"] = "program roll-up over %d region(s) covering %.1f%% of measured run time: predicted time ratio %.4f; %s" % (
            len(usable), 100 * summary["modeled_share_of_run_time"], summary["predicted_time_ratio"], summary["result_class"]["class"])
        if skipped:
            r["unsupported"].extend("%s: %s" % (x["name"], x["note"]) for x in skipped)
        return _finish(r, out, args, lines)
    except TwinError as e:
        return _fail(r, out, args, e)


def cmd_calibration_plan(args):
    """What to measure in the next card window (no card connection)."""
    from . import rollup as rmod
    args._t0 = time.time()
    out = _prepare_out(args, "calibration-plan", args.profile)
    r = base_result("calibration_plan", "ok", "calibration-plan", out_dir=out, scale="core")
    try:
        prof = load_profile(args.profile, args.overlay)
        r["profile"] = prof.describe()
        r["calibration_status"] = _calib(prof)
        plan = rmod.plan_for(prof)
        counts = prof.status_counts()
        not_measured = sorted(n for n, p in prof.params.items() if p.status in ("assumed", "derived", "unknown", "literature"))
        plan["parameters_not_measured"] = not_measured
        r["prediction"] = plan
        dump_json(plan, os.path.join(out, "calibration-plan.json"))
        r["artifacts"]["plan"] = os.path.join(out, "calibration-plan.json")
        open_items = [it for it in plan["microbenchmarks"] if it["state"] == "open"]
        lines = ["%-18s %s" % (it["id"], it["settles"]) for it in open_items]
        lines.append("%d open microbenchmarks; %d parameters of %s are not measured (%s)" % (len(open_items), len(not_measured), prof.id,
                                                                                            ", ".join("%s %d" % kv for kv in sorted(counts.items()))))
        r["message"] = "%d staged microbenchmarks open for %s; %d open misses; see calibration-plan.json" % (len(open_items), prof.id, len(plan["open_misses"]))
        return _finish(r, out, args, lines)
    except TwinError as e:
        return _fail(r, out, args, e)


def build_parser():
    p = argparse.ArgumentParser(prog="knc_twin.py", description="knc-twin %s: Knights Corner functional/timing twin (standard library only)" % ENGINE_VERSION)
    p.add_argument("--version", action="version", version="knc-twin %s" % ENGINE_VERSION)
    sub = p.add_subparsers(dest="cmd")
    sub.required = True

    def common(sp, profile=True, kernel=True, budgets=True):
        sp.add_argument("--out", help="output directory (one per experiment; default knc-twin-runs/<stamp>-<cmd>-<name>)")
        sp.add_argument("--force", action="store_true", help="allow a non-empty output directory")
        sp.add_argument("--json", action="store_true", help="print result.json to stdout")
        if profile:
            sp.add_argument("--profile", default="card-7120-measured", help="profile id or path (default card-7120-measured)")
            sp.add_argument("--overlay", action="append", default=[], help="overlay profile path (repeatable), e.g. an imported calibration")
        if kernel:
            sp.add_argument("kernel", help="kernel JSON (knc-twin.kernel/1)")
        if budgets:
            sp.add_argument("--max-steps", type=int, default=None, help="functional step budget (default kernel.max_steps or 200000)")
            sp.add_argument("--max-cycles", type=int, default=20000000, help="simulated cycle budget")
            sp.add_argument("--max-seconds", type=float, default=None,
                            help="Python wall-time budget in seconds: %g by default, %g with --scale unit|ring (a run on several cores is "
                                 "minutes long); 0 for no limit. A run that reaches it ends budget_exhausted, with no prediction" % (
                                     MAX_SECONDS["one_core"], MAX_SECONDS["several_cores"]))

    def host(sp):
        sp.add_argument("--jobs", default=None, help="processes for the independent simulations of this command: a number, 'auto' (the host's "
                        "processors, at most %d; the default) or 'max' (all of them). KNC_TWIN_JOBS sets the default. No result depends on it" % jobs.AUTO_LIMIT)

    s = sub.add_parser("capabilities", help="what is implemented, unsupported, and which profiles exist")
    common(s, profile=False, kernel=False, budgets=False)
    s.set_defaults(fn=cmd_capabilities)

    s = sub.add_parser("selftest", help="run the bundled unit tests")
    common(s, profile=False, kernel=False, budgets=False)
    s.add_argument("--pattern", default=None)
    host(s)
    s.set_defaults(fn=cmd_selftest)

    s = sub.add_parser("validate", help="check a kernel file (and the parameters a profile can supply)")
    common(s, budgets=False)
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser("functional", help="execute the kernel exactly and check expected outputs")
    common(s, profile=False)
    s.add_argument("--trace", action="store_true", help="also write trace.json")
    s.set_defaults(fn=cmd_functional)

    for command in ("simulate", "sample-loop"):
        s = sub.add_parser(command, help="predict core cycles" if command == "simulate" else "sample loop iterations and extrapolate with an uncertainty band")
        common(s)
        s.add_argument("--scale", default="core", choices=SCALES + ("unit", "ring"))
        s.add_argument("--trace-source", default="functional", choices=("functional", "static"))
        s.add_argument("--trip-count", type=int, default=None, help="override kernel.loop.trip_count for static traces")
        s.add_argument("--contexts", default=None, help="comma-separated contexts to activate (default: all streams)")
        s.add_argument("--no-issue-log", action="store_true")
        s.add_argument("--sample-loop", action="store_true", default=command == "sample-loop")
        s.add_argument("--loop", required=command == "sample-loop", help="sample this loop label; one iteration must equal one unit of work")
        s.add_argument("--warmup", type=int, default=None, help="discard N iterations (default: first-touch warmup capped at 64)")
        s.add_argument("--window", type=int, default=smod.DEFAULTS["window"])
        s.add_argument("--tolerance", type=float, default=smod.DEFAULTS["tolerance"], help="relative agreement of three windows (default 0.01)")
        s.add_argument("--max-iterations", type=int, default=smod.DEFAULTS["max_iterations"])
        s.set_defaults(fn=cmd_simulate)

    s = sub.add_parser("bounds", help="analytical lower bounds (core), loop MII (--loop), reorder search (--search), pair/card scenarios (--scale pair|card --params)")
    common(s, kernel=False)
    s.add_argument("kernel", nargs="?", default=None)
    s.add_argument("--scale", default="core", choices=SCALES)
    s.add_argument("--params", default=None, help="analytic parameters JSON for pair/card scales")
    s.add_argument("--loop", action="store_true", help="per-iteration ResMII/RecMII/critical path for kernel.loop")
    s.add_argument("--search", action="store_true", help="exhaustive dependency-preserving reorder search (one context, <= 12 instructions)")
    s.add_argument("--max-orders", type=int, default=20000)
    s.add_argument("--trace-source", default="functional", choices=("functional", "static"))
    s.add_argument("--trip-count", type=int, default=None)
    s.add_argument("--contexts", default=None)
    s.set_defaults(fn=cmd_bounds)

    s = sub.add_parser("schedule", help="bounded beam, lookahead list or modulo scheduling; export GAS and a frozen-profile batch")
    common(s, budgets=False)
    s.add_argument("--method", choices=("beam", "list", "modulo"), default="beam")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--max-states", type=int, default=512)
    s.add_argument("--beam-width", type=int, default=8)
    s.add_argument("--lookahead", type=int, default=8)
    s.set_defaults(fn=cmd_schedule)

    s = sub.add_parser("compare", help="compare two result.json files (same engine, profile hash, scenario)")
    common(s, profile=False, kernel=False, budgets=False)
    s.add_argument("baseline")
    s.add_argument("candidate")
    s.add_argument("--cross-scale", action="store_true", help="compare core/unit/ring completion cycles per context unit using equal core profiles")
    s.set_defaults(fn=cmd_compare)

    s = sub.add_parser("batch", help="evaluate and rank a candidate batch off-card with a frozen profile")
    common(s, kernel=False)
    s.add_argument("manifest", help="batch manifest JSON (knc-twin.batch/1)")
    s.add_argument("--cross-scale", action="store_true", help="rank candidates with scale core/unit/ring by cycles per context unit")
    s.add_argument("--queue", action="store_true", help="write prepare-native requests for candidates eligible for card measurements")
    host(s)
    s.set_defaults(fn=cmd_batch)

    s = sub.add_parser("rollup", help="weight per-region predictions by measured time shares: predicted change of a program-level figure (e.g. seconds per step)")
    common(s, kernel=False)
    s.add_argument("manifest", help="rollup manifest JSON (knc-twin.rollup/1)")
    host(s)
    s.set_defaults(fn=cmd_rollup, trace_source="functional", trip_count=None, contexts=None, no_issue_log=True)

    s = sub.add_parser("calibration-plan", help="what to measure in the next card window: staged microbenchmarks, open misses, held-out cases to add")
    common(s, kernel=False, budgets=False)
    s.set_defaults(fn=cmd_calibration_plan)

    s = sub.add_parser("prepare-native", help="export a reproducible request for the shared hardware queue (no card connection)")
    common(s)
    s.add_argument("--prediction", default=None, help="result.json of the simulate run to compare against later")
    s.add_argument("--no-check", dest="check", action="store_false", help="skip the functional self-check before export")
    s.set_defaults(fn=cmd_prepare_native)

    s = sub.add_parser("import-native", help="validate a native measurement file; write a calibration overlay; compare with a prediction")
    common(s, profile=False, kernel=False, budgets=False)
    s.add_argument("measurement")
    s.add_argument("--request", default=None, help="request.json the measurement answers")
    s.add_argument("--prediction", default=None, help="result.json of the prediction to compare")
    s.set_defaults(fn=cmd_import_native)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except InvalidInput as e:
        print("invalid_input: %s" % e.message, file=sys.stderr)
        return e.exit_code
    except TwinError as e:
        print("%s: %s" % (e.status, e.message), file=sys.stderr)
        return e.exit_code
