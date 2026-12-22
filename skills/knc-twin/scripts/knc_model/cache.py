"""Memory scenarios for the timing engine.

fixed_level    every access is served from one level; prefetches have no effect.
classified     address ranges name the level; prefetches have no effect.
line_tracking  set-associative LRU L1 and inclusive L2 with per-line arrival times;
               first touch of a cold line costs the cold level; software prefetches
               install lines ahead of time; demand accesses to an in-flight line wait
               for its arrival. Sub-models ("auto" turns each on when the profile has its
               parameters; "off" and "modeled" force it):
                 tlb                  LRU first-level DTLB; a miss adds tlb.l1_miss_penalty_cycles to an
                                      access served from L1 or L2 (not to a fill from memory, see below)
                 hardware_prefetcher  streaming L2 prefetcher: l2.hw_prefetch_streams streams, each inside one
                                      4 KiB page (a page can hold several), strides of 1-2 lines, up to
                                      l2.hw_prefetch_depth_lines ahead of the demand position, trained by
                                      demand accesses that miss the L1; a new stream asks for the next line
                 memory_service       the hardware prefetcher holds at most
                                      l2.hw_prefetch_outstanding_per_core lines in flight for the core,
                                      shared in turn by its streams ("unlimited" removes the limit);
                                      demand misses and software prefetches are never spaced

Requests a core can hold (S15-68 pool probe and one-core streams, R08, R02 p.68):
  L1 fill slots     l1.outstanding_demand_misses_per_core (8): demand misses and first-level hints
                    (vprefetch0, vprefetche0, vprefetchnta, vprefetchenta); a ninth waits.
  off-core window   l2.outstanding_read_requests_per_core (24 measured in a stream): lines on their way
                    from memory, whoever asked. Software and hardware prefetches wait for room in it;
                    demand misses are counted but never wait for it.
  prefetcher share  l2.hw_prefetch_outstanding_per_core (18): the part of the window the hardware
                    prefetcher can hold (S6-03 no-hint streams: 14.9 lines in flight with two threads,
                    18.3 with four).
"""
from collections import OrderedDict

from .errors import Unsupported

LINE = 64
LEVEL_ORDER = {"l1": 0, "l2": 1, "memory": 2}


class SetAssoc(object):
    def __init__(self, size, ways, line=LINE):
        self.sets = max(1, size // (ways * line))
        self.ways = ways
        self.line = line
        self.data = {}  # set index -> OrderedDict(line_addr -> arrival_cycle)

    def _set(self, la):
        return (la // self.line) % self.sets

    def lookup(self, la, touch=True):
        s = self.data.get(self._set(la))
        if s is None or la not in s:
            return None
        arr = s[la]
        if touch:
            s.move_to_end(la)
        return arr

    def insert(self, la, arrival):
        idx = self._set(la)
        s = self.data.setdefault(idx, OrderedDict())
        if la in s:
            s[la] = min(s[la], arrival)
            s.move_to_end(la)
            return None
        victim = None
        if len(s) >= self.ways:
            victim, _ = s.popitem(last=False)
        s[la] = arrival
        return victim

    def remove(self, la):
        s = self.data.get(self._set(la))
        if s is not None and la in s:
            del s[la]


class LRU(object):
    """Fully associative LRU set of keys."""

    def __init__(self, entries):
        self.entries = entries
        self.d = OrderedDict()

    def touch(self, key):
        """True on hit."""
        if key in self.d:
            self.d.move_to_end(key)
            return True
        self.d[key] = True
        if len(self.d) > self.entries:
            self.d.popitem(last=False)
        return False


class Stream(object):
    """One entry of the L2 hardware prefetcher: a demand stream inside one 4 KiB page."""
    __slots__ = ("page", "last", "stride", "cursor", "since", "seen")

    def __init__(self, page, line, now):
        self.page = page
        self.last = line        # last demand line that reached the L2
        self.stride = None      # lines per step once two accesses agree
        self.cursor = line + 1  # next line to prefetch (a new stream asks for the next line only)
        self.since = now        # cycle the entry was made, then the cycle the direction was confirmed
        self.seen = {line: now}

    def confirm(self, line, stride, now):
        self.last, self.stride, self.cursor, self.since = line, stride, line + stride, now
        self.seen = {line: now}

    def advance(self, line, now, depth):
        self.last = line
        self.seen[line] = now
        self.seen.pop(line - (depth + 2) * self.stride, None)
        if (self.cursor - line) * self.stride <= 0:
            self.cursor = line + self.stride   # the demand stream overtook the prefetcher

    def wanted_since(self, depth):
        """Cycle from which the line at the cursor has been inside the prefetch distance."""
        if self.stride is None:
            return self.since
        return self.seen.get(self.cursor - depth * self.stride, self.since)


class MemoryModel(object):
    def __init__(self, scenario, profile, assume):
        self.sc = scenario["memory"]
        self.type = self.sc["type"]
        self.p = profile
        self.assume = assume
        self.inflight = []  # arrival cycles of outstanding first-level fills (demand misses, first-level hints)
        self.max_outstanding = profile.get("l1.outstanding_demand_misses_per_core")
        self.offcore = []   # arrival cycles of lines on their way from memory (any origin)
        self.clock = 0      # cycle of the latest call that started a fill
        self.window = profile.get("l2.outstanding_read_requests_per_core")
        self.line_store_ready = {}
        self.stats = {"accesses": 0, "l1_hits": 0, "l2_hits": 0, "memory": 0, "inflight_waits": 0, "prefetches": 0,
                      "prefetches_useless": 0, "outstanding_limit_stalls": 0, "store_misses": 0, "tlb_misses": 0,
                      "hw_prefetches": 0, "hw_prefetch_hits": 0, "memory_service_waits": 0}
        self.submodels = []
        self.tlb = None
        self.hwp = None
        self.hw_limit = None      # lines the hardware prefetcher may hold in flight for the core
        self.hw_slots = None      # with a limit: the cycle at which each of its request slots is free again
        if self.type == "line_tracking":
            self.l1 = SetAssoc(profile.get("l1.size_bytes"), profile.get("l1.ways"))
            self.l2 = SetAssoc(profile.get("l2.size_bytes"), profile.get("l2.ways"))
            declared = {}       # line -> the level it was declared warm at (the first-level cache wins)
            for rng in self.sc.get("warm", []):
                la = rng["start"] & ~(LINE - 1)
                while la < rng["end"]:
                    if rng["level"] == "l1":
                        self.l1.insert(la, -1)
                        self.l2.insert(la, -1)
                        declared[la] = "l1"
                    elif rng["level"] == "l2":
                        self.l2.insert(la, -1)
                        declared.setdefault(la, "l2")
                    la += LINE
            # A set holds only its ways: lines declared warm that share a set do not all stay (S15-52: 1024
            # buckets 32 KiB apart are one first-level set and two second-level sets). Say so instead of
            # charging the misses without a word.
            in_l1 = sum(1 for la in declared if self.l1.lookup(la, False) is not None)
            gone = sum(1 for la in declared if self.l1.lookup(la, False) is None and self.l2.lookup(la, False) is None)
            down = sum(1 for la, level in declared.items()
                       if level == "l1" and self.l1.lookup(la, False) is None and self.l2.lookup(la, False) is not None)
            self.warm_lines = {"declared": len(declared), "in_l1": in_l1, "in_l2_only": len(declared) - in_l1 - gone, "not_resident": gone}
            if gone:
                assume("%d of the %d lines declared warm do not fit and start in memory: a cache set holds %d lines, and the declared "
                       "addresses put more than that into one set (sets are indexed with the kernel's addresses; behind 4 KiB pages "
                       "the card's second-level set also depends on the physical page, which the twin does not know)" % (
                           gone, len(declared), self.l2.ways))
            if down:
                assume("%d of the %d lines declared warm in the first-level cache start in the second level: the first level holds %d "
                       "lines, %d to a set" % (down, sum(1 for level in declared.values() if level == "l1"),
                                               self.l1.sets * self.l1.ways, self.l1.ways))
            assume("line_tracking: true LRU replacement stands in for the hardware's pseudo-LRU; the L1 and L2 are modeled as private to the core with no coherence traffic")
            def want(key, *params):
                v = self.sc.get(key, "auto")
                if v == "auto":
                    return all(profile.has(p) for p in params)
                return v == "modeled"
            if want("tlb", "tlb.l1_entries_4k", "tlb.l1_miss_penalty_cycles"):
                self.page = self.sc.get("page_bytes", 4096)
                entries = profile.get("tlb.l1_entries_4k") if self.page == 4096 else profile.get("tlb.l1_entries_2m")
                self.tlb = LRU(entries)
                self.tlb_penalty = profile.get("tlb.l1_miss_penalty_cycles")
                # warm ranges are resident data: their pages are in the TLB too (up to its capacity)
                for rng in self.sc.get("warm", []):
                    for pg in range(rng["start"] // self.page, (rng["end"] - 1) // self.page + 1):
                        self.tlb.touch(pg)
                self.submodels.append("tlb")
                assume("TLB sub-model: %d-entry fully associative LRU first-level DTLB for %d-byte pages; a miss adds %d cycles; second-level TLB reach and page walks are not modeled" % (entries, self.page, self.tlb_penalty))
            else:
                assume("TLB not modeled: every access is assumed to hit the first-level DTLB")
            if want("hardware_prefetcher", "l2.hw_prefetch_streams", "l2.hw_prefetch_depth_lines", "l2.hw_prefetch_max_stride_lines", "latency.memory"):
                self.hwp_entries = profile.get("l2.hw_prefetch_streams")
                self.hwp_depth = profile.get("l2.hw_prefetch_depth_lines")
                self.hwp_max_stride = profile.get("l2.hw_prefetch_max_stride_lines")
                self.hwp_table = OrderedDict()  # Stream -> True, least recently used first
                self.hwp_pages = {}             # 4 KiB page -> its streams
                self.hwp_turn = OrderedDict()   # streams that may still want lines, in turn order
                self.hwp = True
                self.submodels.append("hardware_prefetcher")
                assume("L2 hardware prefetcher sub-model: %d streams, each inside one 4 KiB page (a page can hold several); a demand access that misses the L1 and continues no stream starts one and asks for the next line; a second access within %d lines fixes the stride, and the stream then stays up to %d lines ahead inside the page, filling the L2; first-level hits do not train it (S15-68: a stream with near hints only holds 8.9 lines in flight)" % (self.hwp_entries, self.hwp_max_stride, self.hwp_depth))
            else:
                assume("L2 hardware prefetcher not modeled")
            if want("memory_service", "l2.hw_prefetch_outstanding_per_core"):
                self.hw_limit = profile.get("l2.hw_prefetch_outstanding_per_core")
                self.hw_slots = [0] * self.hw_limit
                self.submodels.append("memory_service")
                assume("memory service sub-model: the hardware prefetcher holds at most %d lines in flight for this core, shared in turn by its streams (S6-03 no-hint streams at two and four threads); demand misses and software prefetches are not spaced (S15-68 pool probe); card-level sharing not modeled" % self.hw_limit)
            assume("a core holds %d first-level fills (demand misses and first-level hints) and %d lines on their way from memory; prefetches wait for room, demand misses do not wait for the second limit" % (self.max_outstanding, self.window))
        else:
            assume("%s memory scenario: access levels are asserted by the scenario, so software prefetches change no access level and only cost issue slots" % self.type)

    # -- latencies --------------------------------------------------------------------------
    def latency(self, level, vector):
        """vector: False (scalar), True (plain vector load) or "merge" (masked/converting/unpack form)."""
        if vector == "merge":
            l1 = self.p.get("latency.vector_load_merge_l1")
        elif vector:
            l1 = self.p.get("latency.vector_load_l1")
        else:
            l1 = self.p.get("latency.scalar_load_l1")
        if level == "l1":
            return l1
        base = self.p.get("latency.l2_hit") if level == "l2" else self.p.get("latency.memory")
        extra = max(0, l1 - self.p.get("latency.scalar_load_l1"))
        if extra:
            self.assume("load-to-use beyond L1 = level latency + (L1 form latency - scalar L1 latency); the extra form cost is assumed additive")
        return base + extra

    def _level_rule(self, la):
        if self.type == "fixed_level":
            return self.sc["level"]
        for rng in self.sc.get("ranges", []):
            if rng["start"] <= la < rng["end"]:
                return rng["level"]
        return self.sc["default"]

    def _reap(self, now):
        self.clock = max(self.clock, now)
        self.inflight = [t for t in self.inflight if t > now]
        self.offcore = [t for t in self.offcore if t > now]

    def can_take_fill(self, now, n):
        self._reap(now)
        return len(self.inflight) + n <= self.max_outstanding

    def window_free(self, now):
        """Room for one more prefetched line on its way from memory."""
        self._reap(now)
        return len(self.offcore) < self.window

    def can_take_prefetch(self, la, level, now):
        """Whether a software prefetch of line la can start now (it waits otherwise; none is dropped)."""
        if self.type != "line_tracking":
            return level == "l2" or self.can_take_fill(now, 1)
        if self.l1.lookup(la, touch=False) is not None:
            return True
        in_l2 = self.l2.lookup(la, touch=False) is not None
        if level == "l2":
            return in_l2 or self._cold_is_l2() or self.window_free(now)
        if not self.can_take_fill(now, 1):
            return False
        return in_l2 or self._cold_is_l2() or self.window_free(now)

    def _cold_is_l2(self):
        return self.type == "line_tracking" and self.sc.get("cold_level") == "l2"

    def _cold_arrival(self, now, tlb=0, origin="demand"):
        """Arrival of a line that is in no modeled cache: from the scenario's cold level (L2 hit latency, or a memory fill).

        A first-level TLB miss delays an L2 hit by its penalty. It is not added to a fill from memory:
        the chain with a TLB miss at every hop (S6-03, 4 KiB pages, 289 ns) costs the same as fills
        without one (S15-29 2 MiB chase 292 ns at the same clock; S15-68 283-288 ns)."""
        if self._cold_is_l2():
            self.stats["cold_l2_fills"] = self.stats.get("cold_l2_fills", 0) + 1
            return now + self.p.get("latency.l2_hit") + tlb
        if tlb:
            self.assume("a first-level TLB miss is not added to a fill from memory (S6-03 chain with a miss per hop against the 2 MiB-page chains)")
        return self._memory_arrival(now, origin)

    def _memory_arrival(self, now, origin="demand"):
        """Arrival time of a memory fill issued now (origin: demand, sw or hw). No fill is spaced:
        the limits are the counts of lines in flight."""
        arrival = now + self.p.get("latency.memory")
        if arrival > self.clock:
            self.offcore.append(arrival)
        return arrival

    # -- demand access ------------------------------------------------------------------------
    def plan_demand(self, lines, now, vector, is_store, ngo=False):
        """Without changing state: returns (ready_cycle, worst_level, new_fills, waits_on_inflight)."""
        ready = now
        worst = "l1"
        new_fills = 0
        waits = False
        for la in lines:
            if self.type != "line_tracking":
                lvl = self._level_rule(la)
                if not is_store:
                    ready = max(ready, now + self.latency(lvl, vector))
                if lvl != "l1" and not ngo:
                    new_fills += 1
                if LEVEL_ORDER[lvl] > LEVEL_ORDER[worst]:
                    worst = lvl
                continue
            arr = self.l1.lookup(la, touch=False)
            if arr is not None:
                if arr > now:
                    waits = True
                    ready = max(ready, arr + (0 if is_store else self.latency("l1", vector)))
                else:
                    ready = max(ready, now + (0 if is_store else self.latency("l1", vector)))
                continue
            arr2 = self.l2.lookup(la, touch=False)
            if arr2 is not None:
                lvl = "l2"
                base = arr2 if arr2 > now else now
                if arr2 > now:
                    waits = True
                ready = max(ready, base + (0 if is_store else self.latency("l2", vector)))
            else:
                lvl = self.sc["cold_level"]
                ready = max(ready, now + (0 if is_store else self.latency(lvl, vector)))
            if LEVEL_ORDER[lvl] > LEVEL_ORDER[worst]:
                worst = lvl
            if not ngo:
                new_fills += 1
        return ready, worst, new_fills, waits

    def _tlb_cost(self, lines):
        if self.tlb is None:
            return 0
        cost = 0
        for pg in sorted(set(la // self.page for la in lines)):
            if not self.tlb.touch(pg):
                self.stats["tlb_misses"] += 1
                cost += self.tlb_penalty
        return cost

    def _hwp_observe(self, la, now):
        """Train the hardware prefetcher on a demand line that missed the L1, then let it issue."""
        if not self.hwp:
            return
        page = la // 4096
        line = (la % 4096) // LINE
        streams = self.hwp_pages.get(page, ())
        st = None
        for cand in streams:            # a confirmed stream continues at its stride
            if cand.stride is not None and line == cand.last + cand.stride:
                st = cand
                st.advance(line, now, self.hwp_depth)
                break
        if st is None:
            for cand in streams:        # the same line again teaches nothing
                if line == cand.last:
                    self.hwp_table.move_to_end(cand)
                    return
            for cand in streams:        # a second access close to a new entry fixes direction and stride
                if cand.stride is None and abs(line - cand.last) <= self.hwp_max_stride:
                    st = cand
                    st.confirm(line, line - cand.last, now)
                    break
        if st is None:                  # a new stream; the oldest entry makes room
            st = Stream(page, line, now)
            if len(self.hwp_table) >= self.hwp_entries:
                old, _ = self.hwp_table.popitem(last=False)
                self.hwp_turn.pop(old, None)
                left = [s for s in self.hwp_pages[old.page] if s is not old]
                if left:
                    self.hwp_pages[old.page] = left
                else:
                    del self.hwp_pages[old.page]
            self.hwp_pages.setdefault(page, [])
            self.hwp_pages[page] = self.hwp_pages[page] + [st]
            self.hwp_table[st] = True
        else:
            self.hwp_table.move_to_end(st)
        self.hwp_turn[st] = True
        self._hwp_pump(now)

    def _hwp_wanted(self, st):
        """Next line stream st wants: inside its 4 KiB page, at most hwp_depth strides ahead of the demand
        position (one line for a stream whose direction is not fixed yet), and not already present or
        requested. None when it wants nothing now."""
        stride = st.stride or 1
        depth = self.hwp_depth if st.stride is not None else 1
        cursor = st.cursor
        while 0 <= cursor < 4096 // LINE and (cursor - st.last) // stride <= depth:
            la = st.page * 4096 + cursor * LINE
            if self.l2.lookup(la, touch=False) is None and self.l1.lookup(la, touch=False) is None:
                st.cursor = cursor
                return la
            cursor += stride
        st.cursor = cursor
        return None

    def _hwp_room(self, now):
        """Whether the prefetcher may start one more line now (count limits only)."""
        if self.hw_slots is not None and min(self.hw_slots) > now:
            self.stats["memory_service_waits"] += 1
            return False
        return len(self.offcore) < self.window

    def _hwp_start(self, la, st, now):
        """Start one hardware prefetch of line la. Overridden at tile scale.

        The prefetcher runs beside the threads: a request slot that came free while every thread was
        waiting is reused from the cycle it came free (never before the stream could ask for this
        line), not from the cycle a thread next reaches the memory model."""
        start = now
        if self.hw_slots is not None:
            i = min(range(len(self.hw_slots)), key=self.hw_slots.__getitem__)
            start = min(now, max(self.hw_slots[i], st.wanted_since(self.hwp_depth)))
        arrival = self._memory_arrival(start, "hw")
        if self.hw_slots is not None:
            self.hw_slots[i] = arrival
        self.l2.insert(la, arrival)

    def _hwp_pump(self, now):
        """Give the streams one line each in turn while the prefetcher has room."""
        if not self.hwp or not self.hwp_turn:
            return
        self._reap(now)
        progress = True
        while progress:
            progress = False
            for st in list(self.hwp_turn):
                la = self._hwp_wanted(st)
                if la is None:
                    del self.hwp_turn[st]
                    continue
                if not self._hwp_room(now):
                    return
                self._hwp_start(la, st, now)
                st.cursor += st.stride or 1
                self.hwp_turn.move_to_end(st)
                self.stats["hw_prefetches"] += 1
                progress = True

    def commit_demand(self, lines, now, vector, is_store, ngo=False):
        ready, worst, new_fills, waits = self.plan_demand(lines, now, vector, is_store, ngo)
        self.stats["accesses"] += 1
        if worst == "l1":
            self.stats["l1_hits"] += 1
        elif worst == "l2":
            self.stats["l2_hits"] += 1
        else:
            self.stats["memory"] += 1
        if waits:
            self.stats["inflight_waits"] += 1
        if is_store and worst != "l1":
            self.stats["store_misses"] += 1
        tlb = self._tlb_cost(lines)
        if self.type == "line_tracking":
            for la in lines:
                if ngo and self.l1.lookup(la, touch=False) is None:
                    # no-read store: no L1 fill; a non-resident line is left in L2 after the write (assumed: the store
                    # path writes through the L2, which is what makes later NR stores to a small footprint cheap)
                    if self.l2.lookup(la) is None:
                        self.l2.insert(la, now + self.p.get("store.ngo_occupancy_core_cycles" if ngo == "weak"
                                                            else "store.nr_stall_cycles_memory"))
                    continue
                arr1 = self.l1.lookup(la)
                if arr1 is None:
                    arr2 = self.l2.lookup(la)
                    if arr2 is not None:
                        # resident, or still on its way (software or hardware prefetch): the page walk overlaps the wait
                        arrival = max(arr2, now + tlb) + self.p.get("latency.l2_hit")
                    else:
                        arrival = self._cold_arrival(now, tlb)
                        self.l2.insert(la, arrival)
                    self.l1.insert(la, arrival)
                    self.inflight.append(arrival)
                    if arrival > ready:
                        ready = arrival
                    # only an access that reaches the L2 trains its prefetcher
                    if not is_store or self.p.get("l2.hw_prefetch_trains_on_stores"):
                        self._hwp_observe(la, now)
                else:
                    self.l2.lookup(la)  # keep L2 LRU in step
            self._hwp_pump(now)       # lines that came back may have freed prefetcher slots
            if tlb and worst == "l1":
                ready += tlb
        else:
            for _ in range(new_fills):
                self.inflight.append(ready)
        return ready, worst

    # -- software prefetch ----------------------------------------------------------------------
    def prefetch(self, la, level, now):
        self.stats["prefetches"] += 1
        if self.type != "line_tracking":
            self.stats["prefetches_useless"] += 1
            return False
        tlb = self._tlb_cost([la])
        if self.l1.lookup(la, touch=False) is not None:
            self.stats["prefetches_useless"] += 1
            return False
        arr2 = self.l2.lookup(la, touch=False)
        if level == "l2":
            # second-level hint: one line on its way from memory; no first-level fill slot
            if arr2 is not None:
                self.stats["prefetches_useless"] += 1
                return False
            arrival = self._cold_arrival(now, tlb, "sw")
            self.l2.insert(la, arrival)
            return True
        # first-level hint: a first-level fill slot, plus the off-core request when the L2 has no copy
        if arr2 is not None:
            arrival = max(arr2, now + tlb) + self.p.get("latency.l2_hit")
        else:
            arrival = self._cold_arrival(now, tlb, "sw")
            self.l2.insert(la, arrival)
        self.l1.insert(la, arrival)
        self.inflight.append(arrival)
        return True

    def describe(self):
        d = {"type": self.type, "stats": dict(self.stats), "submodels": list(self.submodels)}
        if self.type == "line_tracking":
            d["cold_level"] = self.sc["cold_level"]
            d["warm_ranges"] = len(self.sc.get("warm", []))
            d["warm_lines"] = dict(self.warm_lines)
        elif self.type == "fixed_level":
            d["level"] = self.sc["level"]
        else:
            d["default"] = self.sc["default"]
            d["ranges"] = len(self.sc.get("ranges", []))
        return d
