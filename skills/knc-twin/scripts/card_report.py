"""The table of the twin against the card: validate_card.py --report DIR [--write-doc].

Reads the result files validate_card.py wrote and prints the table. With --write-doc it rewrites
references/card-validation.md and .json.

Whether a row is inside the validated scope is not decided here. Every result file holds the result
class the engine gave that run (knc_model.multicore.result_class, from the scopes in
profiles/ring-7120.json), and the report holds the engine to it. A row is one of:

  calibration   fixed a parameter; shown apart, never counted as agreement
  validated     the engine called the run a calibrated forecast, and the twin is inside the tolerance
                the engine stated
  outside       the engine called the run an unvalidated estimate; the row is listed with its error and
                the engine's reason, and counts for nothing
  undeclared    the engine called the run a calibrated forecast and the twin is outside the stated
                tolerance: the report fails (exit status 1) and writes no document
  stale         the result file's verdict is not the one the scopes in the profile give today (they
                were changed after the run): the row must be computed again; the report fails
  missing       no result file, or the case could not run

A read latency (a pointer chase beside the workers) is held to the latency scope: the run must be a
forecast and the latency must have been compared in the row's card state.
"""
import json
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from knc_model import multicore  # noqa: E402

GROUPS = (
    ("one_core", "One core, 512 MiB, two threads at most"),
    ("few_cores", "Two to sixteen cores"),
    ("card_read", "Thirty cores and more, reads"),
    ("wrong_map", "Reads with a wrong channel map (the probe's controls)"),
    ("card_write", "No-read stores"),
    ("card_mixed", "Readers beside writers"),
    ("latency", "Read latency of one core beside the workers (pointer chase)"),
    ("demo", "S18-135 power demo (240 workers, four per core)"),
)
FEATURE_TEXT = {"one_core": "one core", "stream_read": "reads by several cores", "stream_write": "no-read stores by several cores",
                "mixed_read_write": "reads and stores together", "shared_lines": "lines shared between cores",
                "latency": "read latency from a measured core", "compute": "arithmetic without memory traffic"}


def group_of(c, active):
    if c["kind"] == "demo":
        return "demo"
    if c["kind"] == "chase":
        return "latency"
    if c.get("shuffle") or c.get("phase"):
        return "wrong_map"
    if c["cores"] == 1:
        return "one_core"
    spec = c["spec"].split("~")[0].split("@")[0]
    if spec in ("rwmix", "rwseg", "rwsegx"):
        return "card_mixed"
    if spec.startswith("w"):
        return "card_write"
    return "few_cores" if active <= 16 else "card_read"


def describe(c):
    """What the case is, in words."""
    if c["kind"] == "demo":
        return {"memory": "plain loads over 1 MiB stripes, no hints", "fma": "single precision multiply-add only",
                "mixed": "64 KiB of loads, then 16 arithmetic batches, repeated"}[c["arm"]]
    spec = c["spec"]
    hints = ""
    if "~" in spec:
        spec, h = spec.split("~")
        near, far = h.split(",")
        hints = "; hints %s near, %s far" % (near if near != "0" else "none", far if far != "0" else "none")
    threads = None
    if "@" in spec:
        spec, threads = spec.split("@")
    cores = c["cores"]
    who = ("%s threads" % threads) if threads else ("%d threads" % (2 * cores))
    if threads and int(threads) <= cores:
        who = "%s core%s, one thread each" % (threads, "" if threads == "1" else "s")
    elif threads is None and cores == 1:
        who = "one core, two threads"
    elif threads is None:
        who = "%d cores, two threads each" % cores
    write = spec.startswith("w") and spec not in ("whalf", "wset")
    name = spec[1:] if write or spec.startswith("q") else spec
    verb = "store to" if write else "read"
    if spec == "idle":
        what = "nothing else runs"
    elif name == "block":
        what = "each %s its own contiguous share" % ("stores to" if write else "reads")
    elif name == "comb":
        what = "each core %s two channels, twelve apart" % ("stores to" if write else "reads")
    elif name.startswith("grp"):
        what = "each core reads one channel, neighbours share it"
    elif name == "conc2x":
        what = "the two channels of one controller"
    elif name.startswith("conc"):
        what = "all %s %s channel%s" % (verb, name[4:], "" if name[4:] == "1" else "s")
    elif name.startswith("bank"):
        what = "one channel, runs dealt %s at a time" % name[4:]
    else:
        what = {"rhalf": "even cores read the lower half; odd cores idle", "whalf": "odd cores store to the upper half; even cores idle",
                "rwmix": "even cores read the lower half, odd cores store to the upper half",
                "rset": "even cores read channels 0-7; odd cores idle", "wset": "odd cores store to channels 8-15; even cores idle",
                "rwseg": "even cores read channels 0-7, odd cores store to channels 8-15",
                "rwsegx": "even cores read the even channels, odd cores store to the odd channels"}.get(spec, spec)
    if c["kind"] == "chase":
        on = "all channels" if not c.get("chase_classes") else "channel %s" % ",".join(str(k) for k in c["chase_classes"])
        return "chase on core %d over %s; %s" % (c["chase_core"], on, what if spec == "idle" else "%s: %s" % (who, what))
    if c.get("shuffle"):
        what += " (shuffled map)"
    if c.get("phase"):
        what += " (map %d lines off)" % c["phase"]
    return "%s: %s%s" % (who, what, hints)


def _load(directory, cid, mode):
    path = os.path.join(directory, "%s.%s.json" % (re.sub(r"[^A-Za-z0-9_.-]", "_", cid), mode))
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _validation():
    with open(os.path.join(ROOT, "profiles", "ring-7120.json"), encoding="utf-8") as f:
        return json.load(f).get("validation", {})


OUTSIDE = ": outside the validated scope of the ring model."


def _why(rc, known):
    """The engine's reasons without the long text it appends about the errors measured (the document
    prints that text once)."""
    out = []
    for r in rc.get("reasons", []):
        if r in known.values():
            continue
        if OUTSIDE in r:
            r = r.split(":")[0] + ": no validated scope"
        out.append(r)
    return "; ".join(out)


def _observed(c, detail):
    """What the run did, with the card state, the page size and the length of the window of its row for a
    result file written before the engine recorded them."""
    observed = dict(detail["result_class"].get("observed") or {})
    if observed.get("card_state") is None:
        observed["card_state"] = c["state"]
    if observed.get("page_bytes") is None:
        observed["page_bytes"] = c.get("page_bytes") or 2097152
    window = detail.get("window")
    if observed.get("steady_cycles") is None and window:
        observed["steady_cycles"] = window[1] - window[0]
    return observed


def _quote_today(block, rc):
    """The texts a result class quotes from the profile, as the profile states them today: the errors
    measured outside the scopes (`validation.known_errors`) in the reasons of an estimate, and the evidence
    and conditions of the scope in a forecast. A result file holds them as they were when the run was
    made, and they are written from the outcome of this very comparison, so a stored quote is one
    comparison old as soon as a figure moves. No figure and no verdict changes here: a verdict that
    today's scopes would not give stops the document (`_stale`)."""
    scopes, known = block.get("scopes", {}), block.get("known_errors", {})
    shape = rc.get("shape")
    if rc.get("class") == "calibrated_forecast":
        scope = scopes.get(shape)
        return {"evidence": scope.get("evidence"), "conditions": scope.get("conditions")} if scope else {}
    reasons = list(rc.get("reasons") or [])
    for i, r in enumerate(reasons):
        if OUTSIDE in r:
            reasons[i] = "%s%s %s" % (r.split(OUTSIDE)[0], OUTSIDE, known.get(shape, "No card measurement was compared."))
    if shape in scopes and known.get(shape):
        # the engine names the conditions that failed and then quotes the errors measured there
        failed = multicore.scope_failures(scopes[shape].get("requires", {}), rc.get("observed") or {}, block.get("states"))
        last = max([i for i, r in enumerate(reasons) if r in failed] or [-1])
        if 0 <= last < len(reasons) - 1:
            reasons[last + 1] = known[shape]
    return {"reasons": reasons}


def collect(directory, cases, layout_cores):
    block = _validation()
    scopes, known = block.get("scopes", {}), block.get("known_errors", {})
    rows = []
    for c in cases:
        active = layout_cores(c)
        group = group_of(c, active)
        ring, full = _load(directory, c["id"], "ring"), _load(directory, c["id"], "full")
        row = dict(id=c["id"], state=c["state"], group=group, what=describe(c), measured=c["measured"],
                   unit=c["unit"], role=c["role"], note=c.get("note", ""), source=c["source"], active_cores=active)
        for key, res in (("ring", ring), ("full", full)):
            if res and res.get("twin") is not None:
                row[key] = dict(twin=res["twin"], error_percent=res["error_percent"], engine=res.get("engine"),
                                seconds=res.get("seconds"), detail=res.get("detail"), also=res.get("also"))
            elif res:
                row[key] = dict(error=res.get("error", "no result"))
            detail = row[key].get("detail") if res else None
            if isinstance(detail, dict) and isinstance(detail.get("result_class"), dict):
                stored = detail["result_class"]
                row[key]["detail"] = dict(detail, result_class=dict(stored, **_quote_today(block, dict(stored, observed=_observed(c, detail)))))
        err = row.get("ring", {}).get("error_percent")
        rc = (row.get("ring", {}).get("detail") or {}).get("result_class")
        compute = c["kind"] == "demo" and c["arm"] == "fma"
        stale = False
        if isinstance(rc, dict):
            rc = dict(rc, observed=_observed(c, row["ring"]["detail"]))
            stale = _stale(block, rc)
            if c["kind"] == "chase":
                rc = multicore.latency_class(block, rc, core=c.get("chase_core"))
        feature = "compute" if compute else "latency" if c["kind"] == "chase" else (rc or {}).get("shape") if isinstance(rc, dict) else None
        row["feature"] = feature
        row["engine_class"] = "core model" if compute else rc.get("class") if isinstance(rc, dict) else None
        tol = None
        if err is None or not (compute or isinstance(rc, dict)):
            row["status"] = "missing"
        elif stale:
            row["status"] = "stale"
            row["why"] = stale
        elif c["role"] == "calibration":
            row["status"] = "calibration"
        elif compute or rc["class"] == "calibrated_forecast":
            tol = scopes[feature]["tolerance_percent"]
            ok = abs(err) <= tol
            also = row["ring"].get("also") or {}
            if "twin_gbs" in also:      # the workers beside a chase are held to the tolerance the engine stated for them
                ok = ok and abs(100.0 * (also["twin_gbs"] / also["measured_gbs"] - 1)) <= scopes[row["ring"]["detail"]["result_class"]["shape"]]["tolerance_percent"]
            row["status"] = "validated" if ok else "undeclared"
        else:
            row["status"] = "outside"
            row["why"] = _why(rc, known)
        row["tolerance_percent"] = tol
        rows.append(row)
    return rows, block


def _stale(block, rc):
    """Why the verdict in a result file is not the one today's scopes give (None when it is)."""
    scopes = block.get("scopes", {})
    shape, forecast = rc.get("shape"), rc.get("class") == "calibrated_forecast"
    if shape not in scopes:
        return "the result file calls the run a forecast for %r, which has no scope" % shape if forecast else None
    failed = multicore.scope_failures(scopes[shape].get("requires", {}), rc["observed"], block.get("states"))
    if forecast and failed:
        return "the result file calls the run a forecast; today's scope does not: %s" % "; ".join(failed)
    if forecast and rc.get("tolerance_percent") != scopes[shape].get("tolerance_percent"):
        return "the result file states a tolerance of %s%%; the scope states %s%%" % (rc.get("tolerance_percent"), scopes[shape].get("tolerance_percent"))
    plain = [x for x in rc.get("reasons", []) if x.startswith("the profile is synthetic") or x.startswith("the scenario ")]
    if not forecast and not failed and not plain:
        return "the result file calls the run an estimate; today's scope covers it"
    return None


def _fmt(v, unit):
    return ("%.1f" if unit in ("ns", "GFLOP/s") else "%.3f" if v < 100 else "%.1f") % v


def _line(r):
    ring, full = r.get("ring", {}), r.get("full", {})
    twin = _fmt(ring["twin"], r["unit"]) if "twin" in ring else "-"
    err = "%+.1f%%" % ring["error_percent"] if "error_percent" in ring else ring.get("error", "not run")
    fulls = "%s (%+.1f%%)" % (_fmt(full["twin"], r["unit"]), full["error_percent"]) if "twin" in full else ""
    return twin, err, fulls


def _stats(rows):
    errs = [r["ring"]["error_percent"] for r in rows]
    if not errs:
        return dict(rows=0)
    return dict(rows=len(errs), median_abs_error_percent=round(statistics.median(abs(x) for x in errs), 2),
                max_abs_error_percent=round(max(abs(x) for x in errs), 2), mean_error_percent=round(statistics.mean(errs), 2),
                lowest_error_percent=round(min(errs), 2), highest_error_percent=round(max(errs), 2))


def summary(rows, scopes):
    by_scope = {k: _stats([r for r in rows if r["feature"] == k and r["status"] == "validated"]) for k in scopes}
    by_group = {}
    for key, title in GROUPS:
        sel = [r for r in rows if r["group"] == key]
        by_group[key] = dict(title=title, validated=_stats([r for r in sel if r["status"] == "validated"]),
                             outside=_stats([r for r in sel if r["status"] == "outside"]),
                             calibration=sum(1 for r in sel if r["status"] == "calibration"),
                             failed=sum(1 for r in sel if r["status"] in ("missing", "undeclared", "stale")))
    return dict(scopes=by_scope, groups=by_group)


def _pct(stats, key, signed=False):
    return "-" if not stats.get("rows") else ("%+.1f%%" if signed else "%.1f%%") % stats[key]


def report(directory, cases, states, write_doc=False, layout_cores=None, extra=None):
    rows, block = collect(directory, cases, layout_cores)
    scopes = block.get("scopes", {})
    summ = summary(rows, scopes)
    print("%-30s %-5s %-11s %10s %10s %8s  %s" % ("case", "state", "status", "measured", "twin", "error", "all cores detailed"))
    for key, title in GROUPS:
        print("-- %s" % title)
        for r in rows:
            if r["group"] == key:
                twin, err, fulls = _line(r)
                print("%-30s %-5s %-11s %10s %10s %8s  %s" % (r["id"], r["state"], r["status"], _fmt(r["measured"], r["unit"]), twin, err, fulls))
    print()
    for k in scopes:
        s = summ["scopes"][k]
        print("scope %-12s stated tolerance %4s%%  rows inside %2d  median |error| %6s  largest %6s  mean %6s" % (
            k, scopes[k].get("tolerance_percent"), s["rows"], _pct(s, "median_abs_error_percent"), _pct(s, "max_abs_error_percent"),
            _pct(s, "mean_error_percent", True)))
    for key, title in GROUPS:
        g = summ["groups"][key]
        print("%-58s inside %2d  outside %2d (%s to %s)  calibration %d  failed %d" % (
            title, g["validated"]["rows"], g["outside"]["rows"], _pct(g["outside"], "lowest_error_percent", True),
            _pct(g["outside"], "highest_error_percent", True), g["calibration"], g["failed"]))
    bad = [r["id"] for r in rows if r["status"] == "undeclared"]
    missing = [r["id"] for r in rows if r["status"] == "missing"]
    stale = [r for r in rows if r["status"] == "stale"]
    if bad:
        print("\nTHE ENGINE CALLS THESE RUNS CALIBRATED FORECASTS AND THEY ARE OUTSIDE ITS TOLERANCE: %s" % ", ".join(bad))
    if missing:
        print("\nno result: %s" % ", ".join(missing))
    for r in stale:
        print("\nstale, compute again (--only with --redo): %s: %s" % (r["id"], r["why"]))
    if write_doc:
        if bad or missing or stale:
            print("\nreferences/card-validation.* not written: every row needs a result of today's scopes, and every run the engine calls a forecast must be inside the tolerance it states")
            return 1
        write(rows, block, summ, states, extra(rows) if callable(extra) else (extra or {}))
    return 1 if bad or stale else 0


def write(rows, block, summ, states, extra):
    scopes, known = block.get("scopes", {}), block.get("known_errors", {})
    engines = sorted({r["ring"].get("engine") for r in rows if r.get("ring", {}).get("engine")})
    doc = dict(schema="knc-twin.card-validation/2", engine=engines, states={k: v["text"] for k, v in states.items()},
               scopes=scopes, known_errors=known, summary=summ, rows=rows, extra=extra)
    with open(os.path.join(ROOT, "references", "card-validation.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    L = []
    add = L.append
    add("# The multi-core model against the card")
    add("")
    add("Generated by `python scripts/validate_card.py --report DIR --write-doc` from the result files of")
    add("`python scripts/validate_card.py --out DIR` (engine %s). Do not edit by hand; the same data is in" % ", ".join(engines))
    add("`card-validation.json`.")
    add("")
    add("Every row rebuilds a program that ran on a Xeon Phi 7120 (the bandwidth probe from its compiler output,")
    add("the power demo from its source) with the same cores, threads, hint distances and placement over the")
    add("GDDR5 channels, runs it at `--scale unit` or `--scale ring` with at most eight detailed cores, and")
    add("compares the twin's steady-state figure with the number measured on the card.")
    add("")
    add("The engine decides for every run whether it is inside a validated scope (`result_class` in the result).")
    add("This document holds the engine to that: a run it calls a `calibrated_forecast` must be inside the")
    add("tolerance it states, or the document is not written. A run it calls an `unvalidated_scenario_estimate`")
    add("is listed with its error and the reason, and counts for nothing.")
    add("")
    add("What a result quotes from the profile (the errors measured outside the scopes, the evidence of a scope)")
    add("is given here and in `card-validation.json` as the profile states it today. Those texts are written")
    add("from this comparison, so the result files hold them as they stood one comparison earlier.")
    add("")
    add("## Card states")
    add("")
    add("| state | card |")
    add("|---|---|")
    for k in sorted(states):
        if any(r["state"] == k for r in rows):
            add("| %s | %s |" % (k, states[k]["text"]))
    add("")
    add("## Validated scope")
    add("")
    add("| scope | stated tolerance | conditions | validation rows inside | median error (absolute) | largest | mean (signed) |")
    add("|---|---|---|---|---|---|---|")
    for k in scopes:
        s = summ["scopes"][k]
        add("| %s | within %s%% | %s | %d | %s | %s | %s |" % (
            FEATURE_TEXT.get(k, k), scopes[k].get("tolerance_percent"), scopes[k].get("conditions", ""), s["rows"],
            _pct(s, "median_abs_error_percent"), _pct(s, "max_abs_error_percent"), _pct(s, "mean_error_percent", True)))
    add("")
    add("Calibration rows are not counted: %d rows fixed a parameter or chose a rule and agree by construction." % sum(1 for r in rows if r["status"] == "calibration"))
    add("")
    add("The comparison is in-sample. Every row was on file while the model was built, and the scopes and their")
    add("tolerances are the envelope of the rows that agree, rounded up: they describe the measured cases and")
    add("promise nothing for a new one. The rows the model could not have been fitted to are the card requests")
    add("whose figures were written down before any run (`references/validation.md`, \"Open card requests\").")
    add("")
    add("## Not validated")
    add("")
    add("The twin runs these cases and names them `unvalidated_scenario_estimate`. What the card showed:")
    add("")
    for k in known:
        add("- **%s**: %s" % (FEATURE_TEXT.get(k, k), known[k]))
    add("")
    add("| group | rows outside the scope | lowest error | highest error |")
    add("|---|---|---|---|")
    for key, title in GROUPS:
        g = summ["groups"][key]["outside"]
        if g["rows"]:
            add("| %s | %d | %s | %s |" % (title, g["rows"], _pct(g, "lowest_error_percent", True), _pct(g, "highest_error_percent", True)))
    add("")
    for text in extra.get("not_reproduced", []):
        add(text)
    add("")
    for text in extra.get("notes", []):
        add(text)
        add("")
    add("## Calibration rows")
    add("")
    add("These rows fixed a parameter or chose between two rules. Their agreement is by construction and counts")
    add("for nothing.")
    add("")
    add("| case | state | what runs | measured | twin | error | parameter |")
    add("|---|---|---|---|---|---|---|")
    for r in rows:
        if r["status"] == "calibration":
            twin, err, fulls = _line(r)
            add("| %s | %s | %s | %s %s | %s | %s | %s |" % (r["id"], r["state"], r["what"], _fmt(r["measured"], r["unit"]), r["unit"], twin, err, r["note"]))
    add("")
    add("## Validation rows inside the scope")
    add("")
    add("The column \"all cores detailed\" repeats a row with every active core simulated in detail: it checks the")
    add("mirror cores, not the card. The record holds six such rows: `python scripts/validate_card.py --out DIR")
    add("--mode check` computes them (about two minutes on six processors). `--mode full` does the same for every")
    add("row with more than eight active cores and takes many times longer.")

    def note_of(r):
        note = r["note"]
        also = r["ring"].get("also")
        if also and "twin_gbs" in also:
            note = (note + "; " if note else "") + "workers %.1f GB/s measured, %.1f in the twin" % (also["measured_gbs"], also["twin_gbs"])
        if also and "twin_gflops" in also:
            note = (note + "; " if note else "") + "arithmetic %.1f GFLOP/s measured, %.1f in the twin" % (also["measured_gflops"], also["twin_gflops"])
        return note

    for key, title in GROUPS:
        sel = [r for r in rows if r["group"] == key and r["status"] == "validated"]
        if not sel:
            continue
        add("")
        add("### %s" % title)
        add("")
        add("| case | state | what runs | measured | twin | error | all cores detailed | note |")
        add("|---|---|---|---|---|---|---|---|")
        for r in sel:
            twin, err, fulls = _line(r)
            add("| %s | %s | %s | %s %s | %s | %s | %s | %s |" % (r["id"], r["state"], r["what"], _fmt(r["measured"], r["unit"]), r["unit"], twin, err, fulls, note_of(r)))
    add("")
    add("## Rows outside the scope")
    add("")
    add("The twin ran these cases; the engine names each run an unvalidated estimate for the reason in the last")
    add("column. Some agree with the card and some do not: none of them is a validated case.")
    for key, title in GROUPS:
        sel = [r for r in rows if r["group"] == key and r["status"] == "outside"]
        if not sel:
            continue
        add("")
        add("### %s" % title)
        add("")
        add("| case | state | what runs | measured | twin | error | all cores detailed | note | why outside |")
        add("|---|---|---|---|---|---|---|---|---|")
        for r in sel:
            twin, err, fulls = _line(r)
            add("| %s | %s | %s | %s %s | %s | %s | %s | %s | %s |" % (r["id"], r["state"], r["what"], _fmt(r["measured"], r["unit"]), r["unit"], twin, err, fulls, note_of(r), r.get("why", "")))
    add("")
    with open(os.path.join(ROOT, "references", "card-validation.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L).rstrip("\n") + "\n")
    print("wrote references/card-validation.md and references/card-validation.json")
