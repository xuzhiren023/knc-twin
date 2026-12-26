"""Analytical lower bounds and an optional exhaustive reorder search.

Bounds are optimistic by construction and each states its assumptions. They are
separate from (a) the timing of a particular candidate (timing.py) and (b) a proven
optimum within a declared search space (search_optimal_order below), which is only
claimed when the search space was exhausted or the best found schedule meets a bound.

Loop bounds follow Rau's modulo-scheduling vocabulary (HPL-94-115): ResMII from
resource usage per iteration, RecMII from loop-carried recurrences, MII = max.
The one-iteration critical path is reported separately from the initiation interval.
"""
from fractions import Fraction
import itertools
import time

from .errors import BudgetExhausted, InvalidInput, Unsupported
from .trace import loop_body
from . import isa
from .instruction_timing import reads, writes, result_latency, forwards_flags, vector_access, no_read_form
from .cache import MemoryModel


def _ceil_div(a, b):
    return -(-a // b)


class _Lat(object):
    """Latency lookup for bounds with scenario-level memory assumptions."""

    def __init__(self, profile, kernel, assume, optimistic_traces=None):
        self.p = profile
        self.k = kernel
        self.assume = assume
        self.sc = kernel.scenario["memory"]
        self.seen_lines = set()
        self.optimistic = optimistic_traces is not None
        self.possibly_resident = set()
        self.prefetch_possible = False
        if self.optimistic and self.sc["type"] == "line_tracking":
            mode = self.sc.get("hardware_prefetcher", "auto")
            params = ("l2.hw_prefetch_streams", "l2.hw_prefetch_depth_lines",
                      "l2.hw_prefetch_max_stride_lines", "latency.memory")
            self.prefetch_possible = mode == "modeled" or (mode == "auto" and all(profile.has(p) for p in params))
            owners = {}
            for ctx, events in optimistic_traces.items():
                for e in events:
                    for la in e.lines:
                        owners.setdefault(la, set()).add(ctx)
                    if e.insn.is_store or e.insn.cls in ("prefetch_l1", "prefetch_l2"):
                        self.possibly_resident.update(e.lines)
                        if e.addr is None:
                            self.prefetch_possible = True
            self.possibly_resident.update(la for la, contexts in owners.items() if len(contexts) > 1)

    def bound_level_for(self, ev):
        if self.sc["type"] == "line_tracking" and (self.prefetch_possible or
                (ev is not None and ev.addr is not None and (ev.addr & ~63) in self.possibly_resident)):
            self.assume("dependency bound under line_tracking: possible prefetch or prior residency uses L1 latency; no prefetch timing or cold-miss serialization is assumed")
            return "l1"
        return self.level_for(ev)

    def level_for(self, ev):
        t = self.sc["type"]
        if t == "fixed_level":
            return self.sc["level"]
        if ev is None or ev.addr is None:
            self.assume("bound: memory access without an address assumed to hit L1")
            return "l1"
        la = ev.addr & ~63
        if t == "classified":
            for rng in self.sc.get("ranges", []):
                if rng["start"] <= la < rng["end"]:
                    return rng["level"]
            return self.sc["default"]
        # line_tracking: first touch of a line costs the cold level, later touches hit L1 (optimistic, ignores capacity)
        if la in self.seen_lines:
            return "l1"
        self.seen_lines.add(la)
        # as the memory model fills its caches: a range warms every line it touches, and a line declared at
        # both levels is in the first
        declared = None
        for rng in self.sc.get("warm", []):
            if (rng["start"] & ~63) <= la < rng["end"]:
                if rng["level"] == "l1":
                    return "l1"
                declared = rng["level"]
        if declared is not None:
            return declared
        self.assume("cold-line accounting under line_tracking: each line costs its cold level once and L1 afterwards (capacity and prefetch timing ignored); this is not the dependency lower bound when prefetch or prior residency is possible")
        return self.sc["cold_level"]

    def load_latency(self, level, vector):
        # Use the engine's memory-form table, including masked/merge loads.
        return MemoryModel.latency(self, level, vector)

    def of(self, insn, ev=None):
        if insn.is_store and not insn.is_load and insn.cls != "x87_control":
            return 0
        memory = l1 = None
        if (insn.is_load or insn.folded_load) and insn.cls != "x87_control":
            lvl = self.bound_level_for(ev) if self.optimistic else self.level_for(ev)
            vector = vector_access(insn)
            memory = self.load_latency(lvl, vector)
            l1 = self.load_latency("l1", vector)
        n = len(ev.lines) if ev is not None and ev.lines else (insn.lines_hint or 1)
        return result_latency(insn, self.p.get, self.assume, memory, l1, n)


def _v_eligible(profile):
    return set(profile.get("pairing.v_eligible_classes"))


def _issue_events_lower(insns, v_el):
    """Minimum issue events for a list of static/dynamic instructions: each event is one U
    instruction plus at most one V-eligible instruction."""
    n = len(insns)
    v = sum(1 for i in insns if i.cls in v_el and isa.CLASSES[i.cls]["pipes"] != "UV_both")
    both = sum(1 for i in insns if isa.CLASSES[i.cls]["pipes"] == "UV_both")
    pairs = min((n - both) // 2, v)
    alone = sum(1 for i in insns if i.op in isa.ONE_PER_SLOT)
    return max(n - pairs, alone)  # UV_both instructions cannot pair at all


def _resource_terms(insns_with_ev, profile, assume):
    terms = {}
    gather_cycles = 0
    x87 = 0
    l2pf = 0
    l1acc = 0
    fence = 0
    for insn, ev in insns_with_ev:
        if insn.cls == "vector_gather":
            n = len(ev.lines) if ev is not None and ev.lines else (insn.lines_hint or 1)
            gather_cycles += profile.get("occupancy.gather_cycles_per_line") * n
        elif insn.cls in ("x87_mul", "x87_div", "scalar_imul"):       # an integer multiply runs in the x87 unit too
            x87 += profile.get(isa.CLASSES[insn.cls]["occupancy"])
        elif insn.cls == "x87_add" or insn.cls == "x87_move":
            x87 += 1
        elif insn.cls == "prefetch_l2":
            l2pf += profile.get("occupancy.vprefetch_l2_core_cycles")
        elif insn.cls == "fence":
            fence += profile.get("latency.fence")
        if insn.is_load or insn.is_store or insn.folded_load:
            l1acc += 1
    if gather_cycles:
        terms["gather_occupancy"] = gather_cycles
    if x87:
        terms["x87_unit_occupancy"] = x87
    if l2pf:
        terms["l2_prefetch_issue_occupancy"] = l2pf
    if fence:
        terms["fence_serialization"] = fence
    if l1acc:
        per = profile.get("l1.accesses_per_cycle")
        terms["l1_port"] = _ceil_div(l1acc, per)
    return terms


def _critical_path(events, lat):
    ready = {}
    flags_ready = 0
    done_by_id = {}
    line_written = {}
    longest = 0
    flags_writer = None
    for e in events:
        insn = e.insn
        start = 0
        for r in reads(insn, e):
            start = max(start, ready.get(r, 0))
        if insn.flags_r and (flags_writer is None or not forwards_flags(lat.p, flags_writer, insn)):
            start = max(start, flags_ready)
        for d in insn.explicit_deps:
            start = max(start, done_by_id.get(d, 0))
        if insn.is_load or insn.folded_load:
            for la in e.lines:
                start = max(start, line_written.get(la, 0))
        L = lat.of(insn, e)
        fin = start + max(L, 1) if (insn.writes or insn.flags_w or insn.kind == "x87") else start
        for r in writes(insn, e):
            ready[r] = start + L
        if insn.flags_w:
            flags_ready = start + max(L, 1)
            flags_writer = insn
        if insn.is_store:
            for la in e.lines:
                line_written[la] = start + 1
        done_by_id[insn.id] = start + L
        longest = max(longest, fin)
    return longest


def trace_bounds(kernel, profile, traces, assume):
    """Lower bounds for the whole dynamic trace of the active contexts."""
    v_el = _v_eligible(profile)
    gap = profile.get("core.min_issue_gap_same_context")
    lat = _Lat(profile, kernel, assume, optimistic_traces=traces)
    cold_lat = _Lat(profile, kernel, assume)
    terms = {}
    issue_total = 0
    spacing_max = 0
    per_ctx = {}
    all_pairs = []
    for ctx, events in sorted(traces.items()):
        insns = [e.insn for e in events]
        ev_c = _issue_events_lower(insns, v_el)
        issue_total += ev_c
        sp = gap * ev_c - (gap - 1) if ev_c else 0
        spacing_max = max(spacing_max, sp)
        per_ctx[str(ctx)] = {"dynamic_instructions": len(insns), "min_issue_events": ev_c, "spacing_bound_cycles": sp}
        all_pairs.extend((e.insn, e) for e in events)
    terms["core_issue_events"] = issue_total
    terms["per_context_issue_spacing"] = spacing_max
    terms.update(_resource_terms(all_pairs, profile, assume))
    # critical path per context (register, flag, explicit and same-line memory dependencies)
    cp_max = 0
    cold_cp_max = 0
    for ctx, events in sorted(traces.items()):
        longest = _critical_path(events, lat)
        cold_longest = _critical_path(events, cold_lat)
        per_ctx[str(ctx)]["critical_path_cold_cycles"] = cold_longest
        cold_cp_max = max(cold_cp_max, cold_longest)
        per_ctx[str(ctx)]["critical_path_cycles"] = longest
        cp_max = max(cp_max, longest)
    terms["dependency_critical_path"] = cp_max
    memory = memory_concurrency(kernel, profile, traces, assume)
    if memory is not None:
        terms["memory_concurrency"] = memory["cycles"]
    bound = max(terms.values()) if terms else 0
    binding = sorted(terms.items(), key=lambda kv: -kv[1])[0][0] if terms else None
    res = {"kind": "trace_lower_bound", "lower_bound_cycles": bound, "binding_term": binding, "terms": terms, "per_context": per_ctx,
           "scenario_terms": {"dependency_critical_path_cold": cold_cp_max},
           "statement": "No schedule of these dynamic instructions on this core model can complete in fewer cycles than the largest term; the terms are independent optimistic constraints (issue slots, same-context spacing, resource occupancy, dependency chains, memory concurrency)."}
    if memory is not None:
        res["memory_concurrency"] = memory
    return res


# Classes the timing model costs by their occupancy alone: their completion does not wait for a line that has
# to be fetched (not measured), so such a line gives no lower bound.
NOT_HELD_FOR_A_LINE = ("x87_control", "locked_rmw", "scalar_idiv", "fence")


def memory_concurrency(kernel, profile, traces, assume):
    """The lower bound from the lines the core can have on their way at once, or None when no counted line
    has to be fetched. Two constraints of the memory model, each over the distinct lines that a read waits
    for and that do not start in the first-level cache:

    first-level fills   every such line is filled into the first-level cache at least once, in one of the
                        fill slots (a gather or scatter that misses on more lines than the slots is charged
                        them all at once, so the widest one counts as the slots). A fill holds its slot for
                        at least the second-level latency; for the memory latency when the line starts in
                        memory and nothing but a demand miss can fetch it (no hint in the trace, no hardware
                        prefetcher). Sum of the times / slots.
    from memory         every such line that starts in memory spends the memory latency on its way, and the
                        model holds at most `most` lines on their way at once: the fill slots (demand misses
                        do not wait for the window), the read window when the trace has hints or the
                        prefetcher shares it, and the prefetcher's own lines when the memory-service
                        sub-model counts them apart (a prefetch that waited is dated back to the cycle its
                        slot came free, so it can overlap a window that was full). Equal times on at most
                        `most` tracks: ceil(lines / most) x latency.

    Not counted, because the model fetches them outside these limits or not at all: lines a costed call
    touches (a mem* stub touches its lines at once), lines a no-read store wrote (left in the second-level
    cache without a read; from-memory count only), and lines read only by an instruction class the model
    does not hold for its line (NOT_HELD_FOR_A_LINE)."""
    mem = MemoryModel(kernel.scenario, profile, lambda text: None)
    tracking = mem.type == "line_tracking"
    read, called, written_unread = set(), set(), set()
    hints = False
    widest = 0
    for events in traces.values():
        for e in events:
            if not e.lines:
                continue
            insn = e.insn
            if e.stub is not None:
                called.update(e.lines)
            elif insn.cls in ("prefetch_l1", "prefetch_l2"):
                hints = True
            else:
                if insn.cls in ("vector_gather", "vector_scatter"):
                    widest = max(widest, len(set(e.lines)))
                if no_read_form(insn):
                    written_unread.update(e.lines)
                if (insn.is_load or insn.folded_load) and insn.cls not in NOT_HELD_FOR_A_LINE:
                    read.update(e.lines)

    def start_level(la):
        """Where the line is when the run starts, as the memory model has it (what fits, not what was declared)."""
        if not tracking:
            return mem._level_rule(la)
        if mem.l1.lookup(la, touch=False) is not None:
            return "l1"
        return "l2" if mem.l2.lookup(la, touch=False) is not None else mem.sc["cold_level"]
    levels = {la: start_level(la) for la in read - called}
    fetched = [la for la in levels if levels[la] != "l1"]
    if not fetched:
        return None
    l2_hit, fill = profile.get("latency.l2_hit"), profile.get("latency.memory")
    slots = max(mem.max_outstanding, widest)
    from_memory = [la for la in fetched if levels[la] == "memory" and not (tracking and la in written_unread)]
    software = tracking and hints
    hardware = tracking and bool(mem.hwp)
    counted_apart = hardware and mem.hw_slots is not None
    window = mem.window if software or (hardware and not counted_apart) else 0
    prefetcher = mem.hw_limit if counted_apart else 0
    most = slots + window + prefetcher
    alone = len(from_memory) if not (software or hardware) else 0     # lines only a demand miss can fetch
    fills = _ceil_div(alone * fill + (len(fetched) - alone) * min(l2_hit, fill), slots)
    fly = _ceil_div(len(from_memory), most) * fill
    assume("memory concurrency bound, first-level fills: %d lines that reads wait for start outside the first-level cache; each holds one of "
           "%d fill slots for at least the second-level latency%s" % (
               len(fetched), slots, " (%d lines that only a demand miss can fetch: the memory latency)" % alone if alone else ""))
    if from_memory:
        parts = ["%d fill slots" % slots] + (["the read window of %d" % window] if window else []) + (
            ["%d lines of the hardware prefetcher, which the memory-service sub-model counts apart" % prefetcher] if prefetcher else [])
        assume("memory concurrency bound, lines from memory: %d lines start in memory and each is the memory latency on its way; the model "
               "holds at most %d lines on their way at once (%s), so they need ceil(%d / %d) x %d cycles" % (
                   len(from_memory), most, " + ".join(parts), len(from_memory), most, fill))
    skipped = [text for n, text in ((len(read & called), "%d lines a costed call touches"),
                                    (len([la for la in fetched if tracking and la in written_unread and levels[la] == "memory"]),
                                     "%d lines a no-read store wrote (from-memory count only)")) if n for text in [text % n]]
    if skipped:
        assume("memory concurrency bound: not counted, because the model fetches them outside these limits or not at all: %s" % "; ".join(skipped))
    return {"cycles": max(fills, fly), "lines_fetched": len(fetched), "lines_from_memory": len(from_memory),
            "first_level_fill_slots": slots, "most_lines_on_their_way": most,
            "on_their_way": {"fill_slots": slots, "read_window": window, "hardware_prefetcher": prefetcher},
            "first_level_fill_cycles": fills, "from_memory_cycles": fly,
            "lines_only_a_demand_miss_fetches": alone}


# --- loop bounds -------------------------------------------------------------------------

def _rec_mii(nodes, edges):
    """Max over cycles of sum(latency)/sum(distance) via binary search on lambda and
    Bellman-Ford positive-cycle detection on weights lat - lambda*dist. Returns a Fraction or 0."""
    if not edges:
        return Fraction(0)
    max_lat = sum(l for (_, _, l, _) in edges)

    def has_positive_cycle(lam):
        dist = {n: Fraction(0) for n in nodes}
        for _ in range(len(nodes)):
            changed = False
            for (u, v, l, d) in edges:
                w = Fraction(l) - lam * d
                if dist[u] + w > dist[v]:
                    dist[v] = dist[u] + w
                    changed = True
            if not changed:
                return False
        for (u, v, l, d) in edges:
            if dist[u] + Fraction(l) - lam * d > dist[v]:
                return True
        return False
    # candidates are rationals; do an exact search over feasible ratios p/q with q <= nodes
    lo, hi = Fraction(0), Fraction(max_lat)
    if not has_positive_cycle(lo):
        return Fraction(0)
    for _ in range(60):
        mid = (lo + hi) / 2
        if has_positive_cycle(mid):
            lo = mid
        else:
            hi = mid
    # snap to the nearest rational with small denominator
    best = lo
    for q in range(1, len(nodes) + 1):
        p = round(lo * q)
        cand = Fraction(p, q)
        if abs(cand - lo) < Fraction(1, 10 ** 9):
            best = cand
            break
    return best


def loop_bounds(kernel, profile, assume, body_events=None):
    """Per-iteration bounds for kernel.loop across all streams: ResMII (core and per context),
    RecMII from loop-carried register/memory recurrences, and one-iteration critical path."""
    if kernel.loop is None:
        raise InvalidInput("bounds --loop needs kernel.loop {label, ...}")
    v_el = _v_eligible(profile)
    gap = profile.get("core.min_issue_gap_same_context")
    lat = _Lat(profile, kernel, assume)
    if kernel.scenario["memory"]["type"] == "line_tracking":
        assume("loop bounds under line_tracking assume steady-state L1 hits for loop loads (prefetch-covered); use fixed_level to bound a miss-dominated loop")
    res_core = 0
    res_ctx_max = 0
    rec_max = Fraction(0)
    cp_max = 0
    per_ctx = {}
    resource_terms_total = {}
    for stream in kernel.streams:
        lb = loop_body(kernel, stream)
        if lb is None:
            continue
        head, back = lb
        body = stream.insns[head:back + 1]
        ev_map = {}
        if body_events and stream.context in body_events:
            ev_map = body_events[stream.context]
        ev_c = _issue_events_lower(body, v_el)
        res_core += ev_c
        res_ctx = gap * ev_c
        res_ctx_max = max(res_ctx_max, res_ctx)
        rterms = _resource_terms([(i, ev_map.get(i.id)) for i in body], profile, assume)
        for k, v in rterms.items():
            resource_terms_total[k] = resource_terms_total.get(k, 0) + v
        # dependence graph of one iteration + loop-carried edges (distance 1 for registers/flags)
        nodes = [i.id for i in body]
        edges = []
        last_writer = {}
        flags_writer = None
        first_reader_before_write = {}
        for i in body:
            L_prod = {}
            for r in i.reads:
                if r in last_writer:
                    w = last_writer[r]
                    edges.append((w.id, i.id, lat.of(w, ev_map.get(w.id)), 0))
            if i.flags_r and flags_writer is not None:
                edges.append((flags_writer.id, i.id, max(1, lat.of(flags_writer)), 0))
            for d in i.explicit_deps:
                if d in stream.by_id and stream.by_id[d].index < i.index and head <= stream.by_id[d].index <= back:
                    w = stream.by_id[d]
                    edges.append((w.id, i.id, lat.of(w, ev_map.get(w.id)), 0))
            for r in i.writes:
                last_writer[r] = i
            if i.flags_w:
                flags_writer = i
        # loop-carried: a read of r before any write of r in the body depends on the last writer of r (distance 1)
        written_so_far = set()
        for i in body:
            for r in i.reads | i.addr_regs:
                if r not in written_so_far and r in last_writer:
                    w = last_writer[r]
                    edges.append((w.id, i.id, lat.of(w, ev_map.get(w.id)), 1))
            if i.flags_r and flags_writer is not None and not any(j.flags_w for j in body[:i.index - head]):
                edges.append((flags_writer.id, i.id, max(1, lat.of(flags_writer)), 1))
            written_so_far |= i.writes
        for mc in kernel.loop.get("memory_carried", []):
            src, dst, dist = mc.get("from"), mc.get("to"), int(mc.get("distance", 1))
            if src not in stream.by_id or dst not in stream.by_id:
                raise InvalidInput("loop.memory_carried refers to unknown ids %r -> %r" % (src, dst))
            s_i = stream.by_id[src]
            lat_store = profile.get("latency.store_to_load_same_line") if profile.has("latency.store_to_load_same_line") else 1
            edges.append((src, dst, lat_store + (lat.of(stream.by_id[dst], ev_map.get(dst)) if False else 0), dist))
            assume("memory-carried recurrence %s -> %s (distance %d) uses the store-to-load latency parameter" % (src, dst, dist))
        rec = _rec_mii(nodes, edges)
        rec_max = max(rec_max, rec)
        # one-iteration critical path (distance-0 edges only)
        dist0 = [e for e in edges if e[3] == 0]
        start = {n: 0 for n in nodes}
        for i in body:  # body is in program order = topological for distance-0 edges
            for (u, v, l, d) in dist0:
                if v == i.id:
                    start[v] = max(start[v], start[u] + l)
        cp = 0
        for i in body:
            L = lat.of(i, ev_map.get(i.id))
            cp = max(cp, start[i.id] + max(L, 1))
        cp_max = max(cp_max, cp)
        per_ctx[str(stream.context)] = {"body_instructions": len(body), "min_issue_events": ev_c, "res_mii_context": res_ctx,
                                       "rec_mii": str(rec), "iteration_critical_path": cp,
                                       "recurrences": [{"from": u, "to": v, "latency": l, "distance": d} for (u, v, l, d) in edges if d > 0]}
    res_mii = max(res_core, res_ctx_max, max(resource_terms_total.values()) if resource_terms_total else 0)
    rec_int = int(_ceil_frac(rec_max))
    mii = max(res_mii, rec_int)
    return {"kind": "loop_lower_bound", "basis": "static loop body: each instruction once per iteration, both arms of a conditional branch; a dynamic iteration that skips an arm can be shorter",
            "mii_cycles_per_iteration": mii, "res_mii": res_mii,
            "res_mii_terms": dict(resource_terms_total, core_issue_events=res_core, per_context_spacing=res_ctx_max),
            "rec_mii": str(rec_max), "rec_mii_ceiling": rec_int, "iteration_critical_path_cycles": cp_max,
            "binding": "recurrence" if rec_int > res_mii else "resources",
            "per_context": per_ctx,
            "statement": "MII = max(ResMII, RecMII) is a lower bound on the steady-state cycles per iteration for any modulo schedule of this body under the stated model (Rau 1994). The one-iteration critical path bounds the latency of a single iteration, not the throughput."}


def _ceil_frac(fr):
    return -(-fr.numerator // fr.denominator)


# --- exhaustive reorder search ---------------------------------------------------------------

def search_optimal_order(kernel, profile, traces, ctx, max_orders, deadline, sim_factory):
    """Enumerate dependency-preserving orders of one context's straight-line trace and
    simulate each with the unchanged model. Returns the best order and whether the space
    was exhausted. Memory order: a load/store pair is reorderable only when both have
    addresses and touch disjoint lines."""
    events = traces[ctx]
    if any(e.insn.is_branch for e in events):
        raise Unsupported("reorder search needs a straight-line trace (no branches) for context %d" % ctx)
    n = len(events)
    if n > 12:
        raise Unsupported("reorder search is limited to 12 instructions (got %d); the space is n! orders" % n)
    # precedence constraints
    before = [set() for _ in range(n)]
    for j in range(n):
        ej = events[j].insn
        for i in range(j):
            ei = events[i].insn
            dep = bool((ei.writes & (ej.reads | ej.addr_regs)) or (ej.writes & (ei.reads | ei.addr_regs)) or (ei.writes & ej.writes))
            if ei.flags_w and ej.flags_r or ej.flags_w and ei.flags_r or (ei.flags_w and ej.flags_w):
                dep = True
            if ei.id in ej.explicit_deps:
                dep = True
            mem_i = ei.is_load or ei.is_store or ei.folded_load or ei.cls == "vector_gather"
            mem_j = ej.is_load or ej.is_store or ej.folded_load or ej.cls == "vector_gather"
            if mem_i and mem_j and (ei.is_store or ej.is_store):
                li, lj = set(events[i].lines), set(events[j].lines)
                if not li or not lj or (li & lj):
                    dep = True
            if ei.kind == "x87" and ej.kind == "x87":
                dep = True
            if ei.is_branch or ej.is_branch:
                dep = True
            if dep:
                before[j].add(i)
    count = 0
    best = None
    best_cycles = None
    exhausted = True
    baseline = None

    def gen(prefix, remaining):
        for i in sorted(remaining):
            if before[i] <= set(prefix):
                yield i

    stack = [([], frozenset(range(n)))]
    while stack:
        prefix, remaining = stack.pop()
        if not remaining:
            count += 1
            if count > max_orders:
                exhausted = False
                break
            if deadline is not None and time.time() > deadline:
                exhausted = False
                break
            order = list(prefix)
            new_events = [events[i] for i in order]
            for k, e in enumerate(new_events):
                e.seq = k
            sim = sim_factory({ctx: new_events})
            res = sim.run()
            cyc = res["completion_cycles"]
            if baseline is None:
                baseline = cyc if order == list(range(n)) else None
            if order == list(range(n)):
                baseline = cyc
            if best_cycles is None or cyc < best_cycles:
                best_cycles = cyc
                best = order
            continue
        for i in reversed(list(gen(prefix, remaining))):
            stack.append((prefix + [i], remaining - {i}))
    for k, e in enumerate(events):
        e.seq = k
    return {"orders_evaluated": count, "space_exhausted": exhausted, "best_cycles": best_cycles,
            "best_order_ids": [events[i].insn.id for i in best] if best else None,
            "original_order_cycles": baseline}
