"""Ring, tag directories and GDDR5 channels for --scale unit|ring (standard library only).

What is simulated, and from what (every parameter and its source: profiles/ring-7120.json and
references/multicore-design.md):

  ring       one bidirectional ring of ring.positions stops (the cores, four pairs of memory
             controllers at the row ends, the PCIe stop) carrying three independent fabrics: address,
             data and acknowledgement. A message takes the shorter way round; a hop costs
             ring.hop_cycles and a link passes one message per service time in each direction.
  directory  td.slices tag directories spread around the ring. Every off-core request visits the
             directory that owns its line; a directory starts one request per td.lookup_cycles and
             has at most td.entries transactions in hand (a fitted stand-in for the hardware's limit).
  sharing    a line another core holds is served from that core's L2, clean or modified, not from memory.
  memory     memory.controllers x memory.channels_per_controller channels. Runs of
             memory.channel_run_lines consecutive lines rotate over the channels; a channel starts one
             line per its read or write service time.
  cores      a detailed core is the core-scale engine with its request limits: eight first-level fills,
             the off-core read window, the hardware prefetcher's share of it and the write-out entries.
             With background on, the other active cores mirror the detailed cores' requests on their own
             addresses and ring stops, each inside its own limits.

Events at a timestamp complete before core issue. Line state is a reduced owner/sharer protocol, not a
complete MESI engine.
"""
import copy
import heapq
import math
import time
from collections import Counter, deque
from types import SimpleNamespace

from .cache import MemoryModel
from .errors import BudgetExhausted, InvalidInput, Unsupported
from .instruction_timing import no_read_form
from .profile import Param, load_profile
from .timing import CoreSim, STORE_FROM_MEMORY, _reads, _writes, _vector_access

RING_LAYER = "ring-7120"
CAUSES = ("ring_hops", "directory_lookup", "controller_queue_wait", "core_local_miss")
TD_MAPS = ("hash", "xor", "line_modulo", "single_slice")
CHANNEL_MAPS = ("runs", "xor", "line_modulo", "page", "single_channel")


class Transaction(object):
    def __init__(self, **info):
        self.done = False
        self.info = info
        self.callbacks = []
        self.blocking_cause = "core_local_miss"
        self.waiting_for = []

    def cause(self):
        return next((h.cause() for h in self.waiting_for if not h.done), self.blocking_cause)

    def result(self):
        if not self.done:
            raise RuntimeError("transaction has not completed")
        return dict(self.info)

    def then(self, callback):
        if self.done:
            callback(self)
        else:
            self.callbacks.append(callback)
        return self

    def finish(self, now, **info):
        self.info.update(info, completed_cycle=now)
        self.done = True
        callbacks, self.callbacks = self.callbacks, []
        for callback in callbacks:
            callback(self)


class Fabric(object):
    def __init__(self, profile, placement, background=False, scenario=None,
                 max_events=20000000, max_pending=400000, max_cycles=None, deadline=None):
        self.p = p = profile
        # Direct protocol probes use the same explicit layer as CLI simulations.
        layer = load_profile(RING_LAYER)
        for key, value in layer.params.items():
            if key not in p.params:
                p.params[key] = value
        self.sc = scenario or {}
        self.positions = p.get("ring.positions")
        self.placement = dict(placement)
        if (not self.placement or len(set(self.placement.values())) != len(self.placement)
                or any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < self.positions
                       for v in self.placement.values())):
            raise InvalidInput("placement must give distinct ring positions for every detailed core")
        self.ntd = p.get("td.slices")
        self.nmc = p.get("memory.controllers")
        self.per_mc = p.get("memory.channels_per_controller")
        self.nch = self.nmc * self.per_mc
        self.td_map = self.sc.get("td_interleave", p.get("td.interleave"))
        self.ch_map = self.sc.get("channel_interleave", p.get("memory.channel_interleave"))
        if self.td_map not in TD_MAPS or self.ch_map not in CHANNEL_MAPS:
            raise InvalidInput("unknown TD/channel interleave")
        self.run_lines = p.get("memory.channel_run_lines") if self.ch_map == "runs" else None
        self.td_positions = self._positions("td_positions", "ring.td_stops", self.ntd)
        self.mc_positions = self._positions("controller_positions", "ring.controller_stops", self.nmc)
        stops = p.get("ring.core_stops") if p.has("ring.core_stops") else None
        if stops is not None and (len(set(stops)) != len(stops) or any(not 0 <= s < self.positions for s in stops)):
            raise InvalidInput("ring.core_stops must be distinct ring positions")
        self.core_stops = list(stops) if stops is not None else list(range(self.positions))
        self.hop = p.get("ring.hop_cycles")
        self.control = p.get("ring.control_service_cycles")
        self.data = math.ceil(64 / p.get("ring.data_slot_bytes")) * self.control
        self.shared = p.get("ring.shared_fabrics")
        self.lookup = p.get("td.lookup_cycles")
        self.td_interval = self.lookup        # a directory handles one request at a time
        if any(v < 0 for v in (self.hop, self.control, self.lookup, self.td_interval)):
            raise InvalidInput("fabric latencies must be nonnegative")
        clock = p.get("card.clock_hz")
        if p.has("memory.channel_service_cycles_per_line"):
            # an explicit interval in core cycles (synthetic scenarios); the write ratio then applies
            self.interval = p.get("memory.channel_service_cycles_per_line")
            self.write_ratio = p.get("memory.write_read_service_ratio") if p.has("memory.write_read_service_ratio") else 1
        else:
            read_ns = p.get("memory.channel_read_service_ns")
            self._derived("memory.channel_service_cycles_per_line", read_ns * clock / 1e9,
                          "memory.channel_read_service_ns at card.clock_hz (the channel is timed in wall time)")
            self.interval = p.get("memory.channel_service_cycles_per_line")
            self.write_ratio = p.get("memory.channel_write_service_ns") / float(read_ns)
        if self.interval <= 0 or self.write_ratio <= 0:
            raise InvalidInput("channel intervals must be positive")
        if p.has("memory.write_accept_cycles"):
            self.write_accept = p.get("memory.write_accept_cycles")      # explicit core cycles (synthetic scenarios)
        else:
            self._derived("memory.write_accept_cycles", p.get("memory.write_accept_ns") * clock / 1e9,
                          "memory.write_accept_ns at card.clock_hz (the controller is timed in wall time)")
            self.write_accept = p.get("memory.write_accept_cycles")
        # Unloaded reference paths averaged over every core stop, directory and controller,
        # independently of where the detailed cores sit.
        cores = self.core_stops
        avg_req_td = sum(self.distance(a, d) for a in cores for d in self.td_positions) / float(len(cores) * self.ntd)
        avg_pair = sum(self.distance(a, b) for a in cores for b in cores) / float(len(cores) ** 2)
        remote_ref = ((2 * avg_req_td + avg_pair) * self.hop + self.lookup
                      + p.get("latency.l2_hit") + 2 * self.control + self.data)
        anchor = p.get("latency.remote_l2_line_ns") * clock / 1e9
        self._derived("multicore.remote_reference_path_cycles", remote_ref,
                      "unloaded requester/directory/source paths averaged over the ring layout")
        self._derived("multicore.remote_endpoint_residual_cycles", anchor - remote_ref,
                      "latency.remote_l2_line_ns (S8-10 C11) minus the reference route, lookup and L2 read")
        self.remote_residual = p.get("multicore.remote_endpoint_residual_cycles")
        self.remote_extra = p.get("multicore.remote_extra_cycles")
        avg_td_mc = sum(self.distance(d, m) for d in self.td_positions for m in self.mc_positions) / float(self.ntd * self.nmc)
        avg_mc_req = sum(self.distance(m, a) for m in self.mc_positions for a in cores) / float(self.nmc * len(cores))
        memory_ref = (avg_req_td + avg_td_mc + avg_mc_req) * self.hop + self.lookup + 2 * self.control + self.data
        self._derived("multicore.memory_reference_path_cycles", memory_ref,
                      "unloaded requester/directory/controller paths averaged over the ring layout")
        self._derived("multicore.memory_endpoint_residual_cycles", p.get("latency.memory") - memory_ref,
                      "latency.memory minus the reference route and lookup: controller, GDDR5 access and fill")
        self.memory_residual = p.get("multicore.memory_endpoint_residual_cycles")
        if min(self.remote_residual, self.memory_residual) < 0:
            raise InvalidInput("route costs exceed latency anchor; negative endpoint residual")
        self.now = 0.0
        self.seq = 0
        self.events = []
        self.event_count = 0
        self.max_events, self.max_pending = max_events, max_pending
        self.max_cycles, self.deadline = max_cycles, deadline
        # slotted rings: one train of slots per fabric and direction; a slot passes a stop every
        # self.slot cycles (the control service time, stretched so a whole number fits the loop)
        self.nslots = max(1, int(round(self.positions * self.hop / self.control)))
        self.slot = self.positions * self.hop / float(self.nslots)
        self.data_slots = int(math.ceil(64 / p.get("ring.data_slot_bytes")))
        self.rings = {}     # (fabric, direction) -> cycle each slot is empty again
        self.inject = {}    # (fabric, stop, direction) -> [hops, slot-cycles, wait, bytes]
        self.td_free = [0.0] * self.ntd
        self.td_wait = 0.0
        # transactions a directory tracks at a time (0: no limit); a request that finds them taken waits there
        self.td_entries = p.get("td.entries") if p.has("td.entries") else 0
        if isinstance(self.td_entries, bool) or not isinstance(self.td_entries, int) or self.td_entries < 0:
            raise InvalidInput("td.entries must be a whole number of transactions (0: no limit)")
        self.td_active = [0] * self.ntd
        self.td_held = [deque() for _ in range(self.ntd)]
        self.td_entry_wait = 0.0
        self.channel_free = [0.0] * self.nch
        self.outstanding = Counter()
        self.lines = [{} for _ in range(self.ntd)]
        self.backends = {}
        self.sources = Counter()
        self.completed_by_core = Counter()
        self.finished = []          # completion cycles of read and write lines, every core
        self.finished_detailed = []
        self.on_line = None         # called for each of them: (cycle, core, address, operation, background)
        self.controllers = [dict(controller=c, detailed_issued=0, detailed_served=0,
                                 background_issued=0, background_served=0, read_transactions=0,
                                 write_transactions=0, queue_wait_cycles=0.0,
                                 physical_bytes=0, peak_queued=0) for c in range(self.nmc)]
        self.channel_queued = [0] * self.nch
        self.channel_lines = [[0, 0] for _ in range(self.nch)]     # reads, writes that reached each channel
        self.memory_lines_by_core = Counter()                       # every core, mirrors too
        self.background = background
        self.background_stopped = False
        self.mirrors = {}
        self.mirror_cores = []
        self.mirror_window = {"reads": p.get("l2.outstanding_read_requests_per_core"),
                              "writes": p.get("l2.write_out_entries_per_core")}
        self.mirror_backlog_peak = 0
        # a mirror shares its request entries between its threads as a detailed core does
        self.random_grant = (p.get("l2.request_entry_grant") if p.has("l2.request_entry_grant") else "oldest") == "random"
        self._grant = 0x2545F4914F6CDD1D

    def _derived(self, key, value, source):
        self.p.params[key] = Param(key, dict(value=value, unit="cycles", status="derived", source=source))
        self.p.get(key)

    def _positions(self, key, param, count):
        if key in self.sc:
            out = self.sc[key]
        elif self.p.has(param):
            out = self.p.get(param)
        else:
            out = [i * self.positions // count for i in range(count)]
        if len(out) != count or any(isinstance(x, bool) or not isinstance(x, int) or not 0 <= x < self.positions for x in out):
            raise InvalidInput("invalid %s" % key)
        return list(out)

    def parameters_used(self):
        return self.p.used_summary()

    def distance(self, a, b):
        return min((b - a) % self.positions, (a - b) % self.positions)

    def directory(self, address):
        line = address // 64
        if self.td_map == "hash":
            # the real hash is not published; this one only spreads lines evenly and without pattern
            return ((line * 0x9E3779B97F4A7C15) >> 29 & 0xFFFFFFFF) % self.ntd
        return 0 if self.td_map == "single_slice" else ((line ^ (line >> 6)) if self.td_map == "xor" else line) % self.ntd

    def line_state(self, address, create=True):
        table = self.lines[self.directory(address)]
        state = table.get(address)
        if state is None and create:
            state = table[address] = dict(owner=None, sharers=set(), pending=deque(), busy=False, dirty=False)
        return state

    def channel(self, address):
        line = address // 64
        if self.ch_map == "single_channel":
            return 0
        if self.ch_map == "runs":
            return (line // self.run_lines) % self.nch
        return (line ^ (line >> 6) if self.ch_map == "xor" else
                line // 64 if self.ch_map == "page" else line) % self.nch

    def controller(self, ch):
        """Controller of a channel: in the measured run map, channels c and c + controllers share one."""
        return ch % self.nmc if self.ch_map == "runs" else ch // self.per_mc

    def schedule(self, at, callback, *args):
        if len(self.events) >= self.max_pending:
            raise BudgetExhausted("fabric pending-event budget exhausted", partial=self.partial(), budget="pending")
        self.seq += 1
        heapq.heappush(self.events, (max(at, self.now), self.seq, callback, args))

    def partial(self):
        return dict(cycles=self.now, events=self.event_count, pending_events=len(self.events))

    def advance(self, until):
        while self.events and self.events[0][0] <= until:
            at, _, callback, args = heapq.heappop(self.events)
            if self.max_cycles is not None and at > self.max_cycles:
                raise BudgetExhausted("fabric cycle budget exhausted", partial=self.partial(), budget="cycles")
            self.now = at
            self.event_count += 1
            if self.event_count > self.max_events:
                raise BudgetExhausted("fabric event budget exhausted", partial=self.partial(), budget="events")
            if self.deadline is not None and self.event_count % 1024 == 0 and time.time() > self.deadline:
                raise BudgetExhausted("fabric wall-time budget exhausted", partial=self.partial(), budget="seconds")
            callback(*args)
        self.now = until

    def drain(self):
        while self.events:
            self.advance(self.events[0][0])

    def route(self, src, dst, kind, callback):
        """One message over the shorter way round a slotted ring.

        Each fabric has one ring per direction, a train of slots that passes every stop; a slot
        carries one message from the stop where it got on to its destination. A message waits at its
        source for an empty slot and is never held on the way (R01 p.16: the rings do not queue).
        Messages that are refused at their destination and go round again are not modeled."""
        if src == dst:
            self.schedule(self.now, callback)
            return
        n = self.positions
        forward = (dst - src) % n
        direction, hops = (1, forward) if forward <= n - forward else (-1, n - forward)
        fabric = "shared" if self.shared else kind
        key = (fabric, direction)
        free = self.rings.get(key)
        if free is None:
            free = self.rings[key] = [0.0] * self.nslots
        need = self.data_slots if kind == "data" else 1
        slot, nslots, now = self.slot, self.nslots, self.now
        phase = src * self.hop * direction
        m = int(math.ceil((now - phase) / slot - 1e-9))
        stat = self.inject.get((fabric, src, direction))
        if stat is None:
            stat = self.inject[(fabric, src, direction)] = [0, 0, 0, 0, m]
        if stat[4] > m:
            m = stat[4]     # every slot that passed this stop since the last message got on was taken
        while True:
            at = phase + m * slot
            if all(free[(m + j) % nslots] <= at + j * slot + 1e-9 for j in range(need)):
                break
            m += 1
        travel = hops * self.hop
        for j in range(need):
            free[(m + j) % nslots] = at + j * slot + travel
        stat[4] = m + 1 if need == 1 else m
        stat[0] += hops
        stat[1] += travel
        stat[2] += at - now
        if kind == "data":
            stat[3] += 64
        self.schedule(at + travel + (self.data if kind == "data" else self.control), callback)

    @property
    def link_stats(self):
        """Per fabric, stop and direction: messages that got on there (hops travelled, slot-cycles
        occupied, cycles waited for an empty slot, bytes)."""
        return {key: dict(hops=s[0], occupied_cycles=s[1], wait_cycles=s[2], bytes=s[3])
                for key, s in self.inject.items()}

    def request(self, core, address, operation, background=False, destination=None, stream=None):
        """stream: the thread (or other source) of a detailed core that asked; its mirrors keep each
        stream's requests in order."""
        if operation not in ("read", "write", "no_read", "writeback"):
            raise Unsupported("unknown fabric operation %r" % operation)
        if core not in self.placement:
            raise InvalidInput("request from core without placement")
        address = address // 64 * 64
        td, ch = destination or (self.directory(address), self.channel(address))
        tx = Transaction(core=core, address=address, operation=operation, issued_cycle=self.now,
                         directory=td, channel=ch, memory_transactions=0, background=background)
        self.outstanding[core] += 1
        if self.outstanding[core] > self.max_pending:
            raise BudgetExhausted("outstanding-request budget exhausted", partial=self.partial(), budget="pending")
        self._route(tx, self.placement[core], self.td_positions[td], "address", lambda: self._at_td(tx))
        if not background and core in self.mirrors and not self.background_stopped and self.mirrors[core]:
            # how far ahead of its oldest unfinished request each thread of the detailed core works: a
            # mirror's copy of that thread may not work further ahead of its own (a thread waits for its
            # lines in order, so one late line holds it however fast the later lines come)
            order = self.order[core].setdefault(stream, dict(next=0, low=0, open=set(), ahead=0))
            k = order["next"]
            order["next"] += 1
            order["open"].add(k)
            order["ahead"] = max(order["ahead"], k - order["low"])
            def finished(_, order=order, k=k):
                order["open"].discard(k)
                while order["low"] < order["next"] and order["low"] not in order["open"]:
                    order["low"] += 1
            tx.then(finished)
            self.mirror_sequence += 1
            for m in self.mirrors[core]:
                m["backlog"].setdefault(stream, deque()).append((self.mirror_sequence, address + m["offset"], operation, k))
                m["waiting"] += 1
                self.mirror_backlog_peak = max(self.mirror_backlog_peak, m["waiting"])
                if m["started"] is None and m["waiting"] > m["lag"]:
                    m["started"] = self.now
                if m["started"] is not None:
                    self._mirror_issue(m)
        return tx

    # -- the other active cores ------------------------------------------------------------------
    def start_mirrors(self, detailed, active, stride, listed=None):
        """Give every active core that is not simulated in detail the requests of one detailed core.

        A mirror repeats its detailed core's off-core requests, from its own ring stop and on its own
        addresses (the detailed address plus an offset), and keeps its own request limits: a request
        that finds them full waits in the mirror's backlog. Without a lag it makes each request when
        its detailed core does (it can fall behind and catch up, never run ahead). With lag_requests
        it starts once its detailed core has made that many requests and then works through them at
        the pace its own limits allow, so its progress is its own, as a real core's is.
        listed: [{"core": id, "of": detailed core, "offset_bytes": n, "lag_requests": n (optional)}]
        names every mirror; without it active - len(detailed) mirrors are spread over the free core
        stops, the k-th mirror of a detailed core at k times the stride."""
        used = set(self.placement.values())
        self.mirrors = {c: [] for c in detailed}
        self.order = {c: {} for c in detailed}      # detailed core -> stream -> its request order
        self.mirror_sequence = 0
        if listed is not None:
            for item in listed:
                if not isinstance(item, dict) or set(item) - {"lag_requests"} != {"core", "of", "offset_bytes"}:
                    raise InvalidInput("a background mirror needs core, of and offset_bytes (lag_requests is optional)")
                core, tile, offset = item["core"], item["of"], item["offset_bytes"]
                lag = item.get("lag_requests", 0)
                for v in (core, tile, offset, lag):
                    if isinstance(v, bool) or not isinstance(v, int):
                        raise InvalidInput("background mirror core, of, offset_bytes and lag_requests must be integers")
                if lag < 0:
                    raise InvalidInput("background mirror lag_requests must not be negative")
                if tile not in self.mirrors or core in self.placement or not offset or offset % 64:
                    raise InvalidInput("background mirror %r: 'of' must be a detailed core, 'core' a core that is "
                                       "not used yet, and offset_bytes a nonzero multiple of 64" % (item,))
                if self.core_stops and 0 <= core < len(self.core_stops):
                    stop = self.core_stops[core]
                else:
                    free = [s for s in range(self.positions) if s not in used]
                    if not free:
                        raise InvalidInput("no ring stop left for background mirror core %d" % core)
                    stop = free[0]
                if stop in used:
                    raise InvalidInput("background mirror core %d shares its ring stop with another core" % core)
                used.add(stop)
                self.placement[core] = stop
                m = dict(core=core, mirrors=tile, offset=offset, reads=0, writes=0, backlog={}, waiting=0, issued=0,
                         lag=lag, started=None, order={}, held=0)
                self.mirrors[tile].append(m)
                self.mirror_cores.append(m)
            return
        free = [s for s in self.core_stops if s not in used]
        count = active - len(detailed)
        if count < 0 or count > len(free) or stride <= 0:
            raise InvalidInput("invalid background active_cores or address stride")
        next_id = max(self.placement) + 1
        for i in range(count):
            tile = detailed[i % len(detailed)]
            core = next_id + i
            self.placement[core] = free[i * len(free) // count]
            m = dict(core=core, mirrors=tile, offset=(len(self.mirrors[tile]) + 1) * stride,
                     reads=0, writes=0, backlog={}, waiting=0, issued=0, lag=0, started=None, order={}, held=0)
            self.mirrors[tile].append(m)
            self.mirror_cores.append(m)

    def _mirror_issue(self, m):
        """Make the mirror's waiting requests that its limits allow, oldest first: the core's request
        windows, and for each stream the look-ahead its detailed core has shown."""
        master = self.order[m["mirrors"]]
        while True:
            pick = None
            for stream, queue in m["backlog"].items():
                if not queue:
                    continue
                seq, address, operation, k = queue[0]
                kind = "writes" if operation in ("no_read", "writeback") else "reads"
                if m[kind] >= self.mirror_window[kind]:
                    continue
                own = m["order"].setdefault(stream, dict(low=0, top=0, open=set()))
                if k - own["low"] > master[stream]["ahead"]:
                    m["held"] += 1      # its oldest unfinished request is too far behind: wait for it
                    continue
                if self.random_grant:
                    pick = (pick or []) + [(seq, stream, kind, own)]
                elif pick is None or seq < pick[0]:
                    pick = (seq, stream, kind, own)
            if pick is None:
                return
            if self.random_grant:
                self._grant = (self._grant * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
                pick = pick[(self._grant >> 33) % len(pick)]
            _, stream, kind, own = pick
            _, address, operation, k = m["backlog"][stream].popleft()
            m["waiting"] -= 1
            m[kind] += 1
            m["issued"] += 1
            own["open"].add(k)
            own["top"] = k + 1
            def done(_, m=m, kind=kind, k=k, own=own):
                m[kind] -= 1
                own["open"].discard(k)
                while own["low"] < own["top"] and own["low"] not in own["open"]:
                    own["low"] += 1
                self._mirror_issue(m)
            self.request(m["core"], address, operation, background=True).then(done)

    def stop_mirrors(self):
        self.background_stopped = True
        for m in self.mirror_cores:
            m["backlog"].clear()
            m["waiting"] = 0

    # -- the path of one request ------------------------------------------------------------------
    def _route(self, tx, src, dst, kind, callback):
        tx.blocking_cause = "ring_hops"
        self.route(src, dst, kind, callback)

    def _at_td(self, tx):
        tx.blocking_cause = "directory_lookup"
        td = tx.info["directory"]
        if self.td_entries:
            if self.td_active[td] >= self.td_entries:
                tx.info["td_arrival"] = self.now
                self.td_held[td].append(tx)
                return
            self.td_active[td] += 1
        self._td_lookup(tx)

    def _td_release(self, td):
        if not self.td_entries:
            return
        self.td_active[td] -= 1
        if self.td_held[td]:
            tx = self.td_held[td].popleft()
            self.td_entry_wait += self.now - tx.info.pop("td_arrival")
            self.td_active[td] += 1
            self._td_lookup(tx)

    def _td_lookup(self, tx):
        td = tx.info["directory"]
        start = max(self.now, self.td_free[td])
        self.td_free[td] = start + self.td_interval
        self.td_wait += start - self.now
        self.schedule(start + self.lookup, self._line_queue, tx)

    def _line_queue(self, tx):
        tx.blocking_cause = "directory_lookup"
        i = tx.info
        state = self.line_state(i["address"])
        state["pending"].append(tx)
        if not state["busy"]:
            self._serve_line(state)
        elif (i["operation"] == "read" and not state["pending"][0].done
              and state["pending"][0] in state["active"]
              and all(q.info["operation"] == "read" for q in state["pending"])):
            # Compatible reads join the outstanding fill, once it is being served: a read that joined one
            # still in the queue would keep the line busy, and the two would wait for each other. Conflicting writes
            # keep FIFO order; no sharer or cache copy is installed early.
            primary = state["pending"][0]
            tx.waiting_for = [primary]
            state["active"].add(tx)
            i.update(source="merged_read", source_core=primary.info["core"],
                     response_path_hops=self.distance(self.placement[primary.info["core"]],
                                                     self.placement[i["core"]]))
            primary.then(lambda _: self._route(tx, self.placement[primary.info["core"]],
                         self.placement[i["core"]], "data", lambda: self._finish_line(tx, state)))

    def _serve_line(self, state):
        if not state["pending"]:
            state["busy"] = False
            return
        state["busy"] = True
        tx = state["pending"][0]
        tx.blocking_cause = "core_local_miss"
        state["active"] = {tx}
        i = tx.info
        core, td, op = i["core"], i["directory"], i["operation"]
        reqpos, tdpos = self.placement[core], self.td_positions[td]
        owner = state["owner"]
        source = owner if owner is not None else (min(state["sharers"], key=lambda c: (self.distance(self.placement[c], reqpos), c)) if state["sharers"] else None)
        if op == "writeback":
            i["source"] = "writeback"
            self._memory(tx, True, lambda: self._finish_line(tx, state))
        elif op == "no_read":
            i["source"] = "no_read"
            self._invalidate(tx, state, lambda: self._memory(tx, True, lambda: self._finish_line(tx, state)))
        elif source is not None:
            i["source"], i["source_core"] = ("local_l2" if source == core else "remote_l2"), source
            sourcepos = self.placement[source]
            i["response_path_hops"] = self.distance(reqpos, tdpos) + self.distance(tdpos, sourcepos) + self.distance(sourcepos, reqpos)
            latency = self.p.get("latency.l2_hit") + (self.remote_residual + self.remote_extra if source != core else 0)
            def sourced():
                tx.blocking_cause = "core_local_miss"
                self.schedule(self.now + latency, lambda: self._route(tx, sourcepos, reqpos, "data",
                              lambda: self._after_data(tx, state)))
            self._route(tx, tdpos, sourcepos, "address", sourced)
        else:
            i["source"] = "memory"
            self._memory(tx, False, lambda: self._after_data(tx, state))

    def _after_data(self, tx, state):
        if tx.info["operation"] == "write":
            self._invalidate(tx, state, lambda: self._finish_line(tx, state))
        else:
            self._finish_line(tx, state)

    def _invalidate(self, tx, state, callback):
        core = tx.info["core"]
        targets = sorted(state["sharers"] - {core})
        if not targets:
            callback()
            return
        left = [len(targets)]
        tdpos = self.td_positions[tx.info["directory"]]
        def ack():
            left[0] -= 1
            if not left[0]:
                callback()
        for other in targets:
            def invalidate(c=other):
                backend = self.backends.get(c)
                if backend:
                    backend.l1.remove(tx.info["address"])
                    backend.l2.remove(tx.info["address"])
                state["sharers"].discard(c)
                self._route(tx, self.placement[c], tdpos, "ack", ack)
            self._route(tx, tdpos, self.placement[other], "address", invalidate)

    def _memory(self, tx, write, callback):
        i = tx.info
        ch = i["channel"]
        mc = self.controller(ch)
        stat = self.controllers[mc]
        who = "background" if i["background"] else "detailed"
        stat[who + "_issued"] += 1
        stat["write_transactions" if write else "read_transactions"] += 1
        self.channel_lines[ch][1 if write else 0] += 1
        self.memory_lines_by_core[i["core"]] += 1
        i["memory_transactions"] += 1
        src = self.placement[i["core"]] if write else self.td_positions[i["directory"]]
        def arrival():
            start = max(self.now, self.channel_free[ch])
            tx.blocking_cause = "controller_queue_wait" if start > self.now else "core_local_miss"
            if start > self.now:
                self.schedule(start, lambda: setattr(tx, "blocking_cause", "core_local_miss"))
            stat["queue_wait_cycles"] += start - self.now
            # Fractional service is accumulated, not ceil-rounded for every line.
            self.channel_free[ch] = start + self.interval * (self.write_ratio if write else 1)
            self.channel_queued[ch] += 1
            stat["peak_queued"] = max(stat["peak_queued"], self.channel_queued[ch])
            def served():
                self.channel_queued[ch] -= 1
                stat[who + "_served"] += 1
                stat["physical_bytes"] += 64
                self._route(tx, self.mc_positions[mc], self.placement[i["core"]], "ack" if write else "data", callback)
            # a read returns after the controller, GDDR5 access and fill time; a written line is the
            # controller's once it starts on it, and the core's write-out entry is acknowledged then
            self.schedule(start + (self.write_accept if write else self.memory_residual), served)
        self._route(tx, src, self.mc_positions[mc], "data" if write else "address", arrival)

    def _finish_line(self, tx, state):
        i = tx.info
        core, op = i["core"], i["operation"]
        if op == "writeback":
            if state["owner"] == core:
                state["owner"] = None
            state["sharers"].discard(core)
            state["dirty"] = False
        else:
            state["sharers"].add(core)
            if op == "write":
                state["owner"], state["dirty"] = core, True
            elif op == "no_read":
                state["owner"], state["dirty"] = None, False
            elif len(state["sharers"]) == 1:
                state["owner"] = core       # the only holder: a later store needs no directory visit
            elif not state["dirty"]:
                state["owner"] = None       # shared and clean; a modified line stays its owner's to write back
            self.finished.append(self.now)
            if not i["background"]:
                self.finished_detailed.append(self.now)
            if self.on_line is not None:
                self.on_line(self.now, core, i["address"], op, i["background"])
        i["owner"] = state["owner"]
        self.sources[("background:" if i["background"] else "") + i["source"]] += 1
        self.completed_by_core[core] = max(self.completed_by_core[core], self.now)
        self.outstanding[core] -= 1
        tx.finish(self.now)
        # Data is usable now; the directory keeps the line's order until the acknowledgement.
        def acknowledged():
            self._td_release(i["directory"])
            state["pending"].remove(tx)
            state["active"].discard(tx)
            if not state["active"]:
                self._serve_line(state)
            if not state["pending"] and (i["background"] or not state["sharers"]):
                self.lines[i["directory"]].pop(i["address"], None)
        self.route(self.placement[core], self.td_positions[i["directory"]], "ack", acknowledged)

    def evict(self, core, address):
        state = self.line_state(address, create=False)
        if state is None:
            return
        if state["owner"] == core and state["dirty"]:
            self.request(core, address, "writeback")
            return
        if state["owner"] == core:
            state["owner"] = None
        state["sharers"].discard(core)
        if not state["sharers"] and not state["pending"]:
            self.lines[self.directory(address)].pop(address, None)

    def flush(self):
        for table in self.lines:
            for address, state in list(table.items()):
                if state["owner"] is not None and state["dirty"]:
                    self.request(state["owner"], address, "writeback")

    def rate(self, lo, hi, detailed=False):
        """Lines completed per cycle between two cycles (reads and writes, every core or the detailed ones)."""
        times = self.finished_detailed if detailed else self.finished
        if hi <= lo:
            return 0.0
        n = sum(1 for t in times if lo <= t < hi)
        return n / float(hi - lo)

    def describe(self):
        return dict(controllers=self.controllers, source_counts=dict(self.sources),
                    directory_slices=self.ntd, channels=self.nch, channel_map=self.ch_map,
                    directory_wait_cycles=self.td_wait,
                    ring_links=[dict(fabric=k[0], stop=k[1], direction=k[2], **v)
                                for k, v in sorted(self.link_stats.items())],
                    events_processed=self.event_count,
                    mirror_cores=[dict(core=m["core"], mirrors=m["mirrors"], stop=self.placement[m["core"]],
                                       address_offset=m["offset"], lag_requests=m["lag"], started_cycle=m["started"],
                                       requests=m["issued"], held_for_order=m["held"]) for m in self.mirror_cores],
                    detailed_look_ahead={str(c): {str(s): o["ahead"] for s, o in streams.items()}
                                         for c, streams in sorted(getattr(self, "order", {}).items()) if streams},
                    mirror_backlog_peak=self.mirror_backlog_peak,
                    background_drain_cycles=self.now)


class TileMemory(MemoryModel):
    """The core-scale cache, DTLB and prefetcher rules, with fills that complete through the fabric.

    The request limits are the core-scale ones: eight first-level fill slots, the off-core read
    window (prefetches wait for room, demand misses do not), the hardware prefetcher's share of it,
    and the write-out entries a no-read store holds until its controller takes the line."""
    def __init__(self, scenario, profile, assume, fabric, core):
        super().__init__(scenario, profile, lambda s: assume(s) if "no coherence" not in s else None)
        if self.type != "line_tracking":
            raise Unsupported("unit/ring memory accesses need line_tracking (fixed L1 is supported for register-only streams)")
        if self.sc["cold_level"] != "memory":
            raise Unsupported("unit/ring cold lines must start in memory; use warm ranges for resident L2")
        self.fabric, self.core = fabric, core
        self.stream = None      # the thread whose instruction is being retired
        self.page_stream = {}   # 4 KiB page -> the thread that last read it (its hardware prefetches are that thread's)
        self.pending = {}       # line -> off-core transaction that will put it in the L2
        self.l1_wait = {}       # line -> handle of the first-level fill on its way
        self.l1_fills = []      # handles holding first-level fill slots
        self.reads = 0          # lines on their way from off-core (the read window)
        self.hw_reads = 0       # of those, the hardware prefetcher's
        self.write_outs = 0     # write-out entries in use
        self.write_out_entries = profile.get("l2.write_out_entries_per_core")
        self.l2_hit = profile.get("latency.l2_hit")
        self.fill_times = []    # issue-to-arrival cycles of this core's lines from off-core
        fabric.backends[core] = self
        for cache_set in self.l2.data.values():
            for address in cache_set:
                state = fabric.line_state(address)
                state["sharers"].add(core)
                state["owner"] = core if len(state["sharers"]) == 1 else None

    # -- limits ------------------------------------------------------------------------------
    def can_take_fill(self, now, n):
        self.l1_fills = [h for h in self.l1_fills if not h.done]
        return len(self.l1_fills) + n <= self.max_outstanding

    def window_free(self, now):
        return self.reads < self.window

    def can_take_prefetch(self, la, level, now):
        if self.l1.lookup(la, False) is not None or la in self.l1_wait:
            return True
        in_l2 = self.l2.lookup(la, False) is not None or la in self.pending
        if level == "l2":
            return in_l2 or self.window_free(now)
        if not self.can_take_fill(now, 1):
            return False
        return in_l2 or self.window_free(now)

    def can_take_store(self, now):
        return self.write_outs < self.write_out_entries

    def plan_demand(self, lines, now, vector, is_store, ngo=False):
        worst, fills, waits = "l1", 0, False
        for la in lines:
            if self.l1.lookup(la, False) is not None:
                continue
            if la in self.l1_wait:
                waits = True
                continue
            if la in self.pending:
                waits = True
            level = "l2" if self.l2.lookup(la, False) is not None else "memory"
            if level == "memory" or worst == "l1":
                worst = level
            if not ngo:
                fills += 1
        return now, worst, fills, waits

    # -- cache state -------------------------------------------------------------------------
    def _install(self, la, l1=True):
        victim = self.l2.insert(la, self.fabric.now)
        if victim is not None:
            self.l1.remove(victim)
            self.fabric.evict(self.core, victim)
        if l1:
            self.l1.insert(la, self.fabric.now)

    def _fetch(self, la, operation, origin="demand"):
        """One line from off-core into the L2. Reads count in the read window until they arrive."""
        hw = origin == "hw"
        h = self.fabric.request(self.core, la, operation,
                                stream=self.page_stream.get(la // 4096, self.stream) if hw else self.stream)
        self.pending[la] = h
        self.reads += 1
        self.hw_reads += hw
        issued = self.fabric.now
        def filled(_):
            self.reads -= 1
            self.hw_reads -= hw
            if self.pending.get(la) is h:
                del self.pending[la]
            self.fill_times.append(self.fabric.now - issued)
            self._install(la, False)
            self._hwp_pump(self.fabric.now)     # a line that came back frees prefetcher room
        h.then(filled)
        return h

    def _slot(self, la, now):
        h = Transaction(issued_cycle=now)
        self.l1_wait[la] = h
        self.l1_fills.append(h)
        def landed(_):
            if self.l1_wait.get(la) is h:
                del self.l1_wait[la]
        h.then(landed)
        return h

    def _l1_after(self, la, slot, source, delay):
        """Finish slot (and put the line in the L1) delay cycles after source completes."""
        def arrived(_):
            at = self.fabric.now + delay
            def land():
                self._install(la)
                slot.finish(at)
            self.fabric.schedule(at, land)
        slot.waiting_for = [source]
        source.then(arrived)

    # -- demand access -----------------------------------------------------------------------
    def demand(self, lines, now, vector, is_store, loads=True, ngo=False):
        """is_store: the access needs the line for writing; loads: it also reads it (a load or a
        read-modify-write); ngo: False, "ordered" or "weak" for a no-read store."""
        _, worst, _, waits = self.plan_demand(lines, now, vector, is_store, ngo)
        self.stats["accesses"] += 1
        self.stats[{"l1": "l1_hits", "l2": "l2_hits", "memory": "memory"}[worst]] += 1
        self.stats["inflight_waits"] += int(waits)
        if is_store and worst != "l1":
            self.stats["store_misses"] += 1
        tlb = self._tlb_cost(lines)
        extra = max(0, self.latency("l1", vector) - self.p.get("latency.scalar_load_l1")) if loads else 0
        l1_time = self.latency("l1", vector) if loads else 0
        handles = []
        for la in lines:
            state = self.fabric.line_state(la, create=False)
            exclusive = state is not None and state["owner"] == self.core and not (state["sharers"] - {self.core})
            usable = not is_store or exclusive
            in_l1 = self.l1.lookup(la) is not None
            if in_l1:
                self.l2.lookup(la)      # keep the L2's recency in step, as at core scale: a line in constant
                                        # first-level use is not lost to second-level pressure
            if ngo and not in_l1:
                # no-read store: no line is read and no first-level fill is made; the line waits in a
                # write-out entry until its controller takes it, and is then left in the L2
                self.write_outs += 1
                w = self.fabric.request(self.core, la, "no_read", stream=self.stream)
                self.pending[la] = w
                def written(_, la=la, w=w):
                    self.write_outs -= 1
                    if self.pending.get(la) is w:
                        del self.pending[la]
                    self._install(la, False)
                w.then(written)
                if ngo == "weak":
                    h = Transaction(issued_cycle=now)
                    h.finish(now)
                else:
                    h = w
                handles.append(h)
                continue
            if in_l1 and usable:
                h = Transaction(issued_cycle=now)
                h.blocking_cause = "dependency"     # an L1 hit: the consumer waits for the load, not for a miss
                if is_store:
                    self.line_store_ready[la] = now + self.p.get("latency.store_to_load_same_line")
                    state["dirty"] = True
                at = now + l1_time + tlb
                self.fabric.schedule(at, h.finish, at)
            elif la in self.l1_wait and usable:
                # the first-level fill is already on its way: wait for it, no new slot
                first = self.l1_wait[la]
                h = Transaction(issued_cycle=now)
                h.waiting_for = [first]
                def joined(_, h=h):
                    at = self.fabric.now + extra
                    self.fabric.schedule(at, h.finish, at)
                first.then(joined)
            else:
                h = self._slot(la, now)
                if self.l2.lookup(la) is not None and usable:
                    at = now + tlb + self.l2_hit + extra
                    def local(h=h, la=la, at=at):
                        self._install(la)
                        h.finish(at)
                    self.fabric.schedule(at, local)
                elif la in self.pending and not is_store and self.pending[la].info["operation"] in ("read", "write"):
                    # on its way to the L2 for a prefetch: an L2 read once it is there
                    self._l1_after(la, h, self.pending[la], self.l2_hit + extra)
                else:
                    if tlb:
                        self.assume("a first-level TLB miss is not added to a fill from memory (S6-03 chain with a miss per hop against the 2 MiB-page chains)")
                    fetch = self._fetch(la, "write" if is_store else "read")
                    if is_store:
                        fetch.then(lambda _, la=la: self.fabric.line_state(la).__setitem__("dirty", True))
                    self._l1_after(la, h, fetch, extra)
                if not is_store or self.p.get("l2.hw_prefetch_trains_on_stores"):
                    self.page_stream[la // 4096] = self.stream
                    self._hwp_observe(la, now)      # only an access that reaches the L2 trains its prefetcher
            handles.append(h)
        self._hwp_pump(now)
        joined_all = Transaction(issued_cycle=now, level=worst)
        joined_all.waiting_for = handles
        def completed(_):
            if not joined_all.done and all(h.done for h in handles):
                joined_all.finish(max(h.info["completed_cycle"] for h in handles))
        for h in handles:
            h.then(completed)
        return joined_all, worst

    def commit_demand(self, lines, now, vector, is_store, ngo=False):
        # CoreSim's mem* stub path touches cache lines without modeling a callee.
        _, level = self.demand(lines, now, vector, is_store, loads=not is_store, ngo=False)
        return now, level

    # -- prefetches --------------------------------------------------------------------------
    def _hwp_wanted(self, st):
        stride = st.stride or 1
        depth = self.hwp_depth if st.stride is not None else 1
        cursor = st.cursor
        while 0 <= cursor < 4096 // 64 and (cursor - st.last) // stride <= depth:
            la = st.page * 4096 + cursor * 64
            if (self.l2.lookup(la, False) is None and self.l1.lookup(la, False) is None
                    and la not in self.pending):
                st.cursor = cursor
                return la
            cursor += stride
        st.cursor = cursor
        return None

    def _hwp_room(self, now):
        if self.hw_limit is not None and self.hw_reads >= self.hw_limit:
            self.stats["memory_service_waits"] += 1
            return False
        return self.reads < self.window

    def _hwp_start(self, la, st, now):
        self._fetch(la, "read", "hw")

    def _reap(self, now):
        pass

    def prefetch(self, la, level, now):
        self.stats["prefetches"] += 1
        tlb = self._tlb_cost([la])
        if self.l1.lookup(la, False) is not None or la in self.l1_wait:
            self.stats["prefetches_useless"] += 1
            return False
        in_l2 = self.l2.lookup(la, False) is not None
        if level == "l2":
            # second-level hint: one line on its way from off-core; no first-level fill slot
            if in_l2 or la in self.pending:
                self.stats["prefetches_useless"] += 1
                return False
            self._fetch(la, "read", "sw")
            return True
        # first-level hint: a first-level fill slot, plus the off-core request when the L2 has no copy
        h = self._slot(la, now)
        if in_l2:
            at = now + tlb + self.l2_hit
            def local():
                self._install(la)
                h.finish(at)
            self.fabric.schedule(at, local)
        elif la in self.pending:
            self._l1_after(la, h, self.pending[la], self.l2_hit)
        else:
            self._l1_after(la, h, self._fetch(la, "read", "sw"), 0)
        return True


class Tile(CoreSim):
    """Core issue selection is inherited; only off-core readiness is asynchronous."""
    def __init__(self, kernel, profile, traces, fabric, core, **kw):
        super().__init__(kernel, profile, traces, **kw)
        self.fabric, self.core = fabric, core
        self._grant = (0x9E3779B97F4A7C15 * (core + 1)) & 0xFFFFFFFFFFFFFFFF
        self.pending_regs, self.pending_deps, self.pending_stalls = {}, {}, {}
        for c in self.ctx:
            c.stalls.update({k: 0 for k in CAUSES})
        has_memory = any(ev.lines for c in self.ctx for ev in c.events)
        if has_memory:
            self.assumptions = [s for s in self.assumptions if "no coherence" not in s and "card-level sharing not modeled" not in s]
            self.mem = TileMemory(kernel.scenario, profile, self.assume, fabric, core)
        for c in self.ctx:
            for ev in c.events:
                if ev.insn.cls in ("locked_rmw", "fence", "vector_scatter"):
                    raise Unsupported("unit/ring does not simulate atomics, fences or scatter")

    def _blockers(self, cs, ev, now, l1_used, paired_with=None):
        pending = self.pending_stalls.get(cs.ctx)
        if pending is not None and not pending.done:
            return pending.cause()
        for r in sorted(_reads(ev.insn, ev) | ev.insn.addr_regs):
            h = self.pending_regs.get((cs.ctx, r))
            if h is not None and not h.done:
                return h.cause()
        for dep in ev.insn.explicit_deps:
            h = self.pending_deps.get((cs.ctx, dep))
            if h is not None and not h.done:
                return h.cause()
        if ev.insn.flags_r:
            h = self.pending_regs.get((cs.ctx, "flags"))
            if h is not None and not h.done:
                return h.cause()
        if (ev.lines and ev.stub is None and no_read_form(ev.insn)
                and self.mem.l1.lookup(ev.lines[0], False) is None and not self.mem.can_take_store(now)):
            return "outstanding_limit"      # every write-out entry is waiting for its controller
        return super()._blockers(cs, ev, now, l1_used, paired_with)

    def _retire(self, cs, ev, now, pipe):
        insn = ev.insn
        if ev.lines and isinstance(self.mem, TileMemory):
            self.mem.stream = cs.ctx
        if ev.stub is not None or not ev.lines or insn.cls in ("prefetch_l1", "prefetch_l2"):
            # A younger independent register write supersedes a pending load.
            for r in _writes(insn, ev):
                self.pending_regs.pop((cs.ctx, r), None)
            return super()._retire(cs, ev, now, pipe)
        if not (insn.is_load or insn.is_store or insn.folded_load):
            raise Unsupported("unit/ring unsupported memory instruction %s" % insn.op)
        ngo = no_read_form(insn)
        if ngo and (ev.nbytes != 64 or len(ev.lines) != 1 or ev.addr % 64 or insn.mask is not None):
            raise Unsupported("no-read requires one proven full unmasked aligned line")
        cs.issued += 1
        cs.last_issue_cycle = now
        if cs.first_issue is None:
            cs.first_issue = now
        handle, level = self.mem.demand(ev.lines, now, _vector_access(insn), insn.is_store,
                                        loads=insn.is_load or insn.folded_load, ngo=ngo)
        result = Transaction(issued_cycle=now)
        result.waiting_for = [handle]
        writes = _writes(insn, ev)
        for r in writes:
            self.pending_regs[(cs.ctx, r)] = result
            cs.reg_written_at[r] = now
        if insn.flags_w:
            self.pending_regs[(cs.ctx, "flags")] = result
        self.pending_deps[(cs.ctx, insn.id)] = result
        should_stall = (level != "l1" and (self.miss_stalls if not insn.is_store else self._param("l1.store_miss_stalls_context")))
        if insn.cls in ("x87_load", "x87_add", "x87_mul", "x87_div", "x87_sqrt"):
            should_stall = bool(self._param("x87.mem_operand_serializes")) or should_stall
        if insn.cls == "scalar_imul":
            should_stall = bool(self._param("imul.stalls_context")) or should_stall     # held until the product is complete
        if ngo == "weak":
            # the thread is not held; lines leave through the core's store path at the measured pace
            occ = self._param("store.ngo_occupancy_core_cycles")
            base = self.nr_store_free_at if 0 <= now - self.nr_store_free_at < 1 else now
            self.nr_store_free_at = base + occ
            should_stall = False
        elif ngo:
            should_stall = True
            self.nr_store_free_at = now + self._param("store.nr_occupancy_core_cycles")
        if should_stall:
            self.pending_stalls[cs.ctx] = result
            if insn.is_store and not insn.is_load and not ngo and level not in ("l1", "l2"):
                self.assume(STORE_FROM_MEMORY)
        if insn.is_store:
            self._note_store(cs, ev, now)
        log = dict(cycle=now, ctx=cs.ctx, id=insn.id, op=insn.op, pipe=pipe, done=None, level=level)
        if self.record_issue and len(self.issue_log) < 20000:
            self.issue_log.append(log)
        def ready(h):
            at = h.info["completed_cycle"]
            if insn.cls == "scalar_imul":
                # the multiply starts when its operand has arrived and the core's multiplier is free
                at = self._multiply(cs, max(now, at - self.mem.latency("l1", False)), self.latency_of(insn, ev))
            elif insn.folded_load:
                at = max(now + self.latency_of(insn, ev), at - self.mem.latency("l1", True) + self.latency_of(insn, ev))
            elif insn.cls == "scalar_rmw":
                at += self._param("latency.scalar_alu")
            elif insn.cls == "x87_load":
                at = max(now, at - self.mem.latency("l1", False)) + self._param("latency.x87_load")
            elif insn.cls.startswith("x87_"):
                at = max(now, at - self.mem.latency("l1", False)) + self._param("latency.x87_mem_operand_load") + self.latency_of(insn, ev)
            elif insn.cls == "vector_gather":
                at += max(0, self._param("latency.gather_first_line") - self.mem.latency("l1", True))
            elif not insn.is_store:
                at += self._extend_extra(insn)
            if ngo == "ordered":
                at = max(at, now + self._param("store.nr_stall_cycles_resident" if level in ("l1", "l2") else "store.nr_stall_cycles_memory"))
            def finish():
                for r in writes:
                    if self.pending_regs.get((cs.ctx, r)) is result:
                        cs.reg_ready[r] = at
                        del self.pending_regs[(cs.ctx, r)]
                if self.pending_regs.get((cs.ctx, "flags")) is result:
                    cs.flags_ready = at
                    del self.pending_regs[(cs.ctx, "flags")]
                cs.last_done[insn.id] = at
                cs.max_done = max(cs.max_done, at)
                log["done"] = at
                result.finish(at)
            self.fabric.schedule(at, finish)
        handle.then(ready)
        return None


BACKGROUND_KEYS = {"enabled", "active_cores", "address_stride_bytes", "mirrors"}
SCENARIO_KEYS = {"placement", "channel_interleave", "td_interleave", "td_positions", "controller_positions",
                 "background", "max_events", "max_pending", "detailed_cores_limit"}


def default_placement(profile, cores):
    """Each detailed core at its own ring stop when the profile lists the stops, else evenly spaced."""
    if profile.has("ring.core_stops"):
        stops = profile.get("ring.core_stops")
        if all(0 <= c < len(stops) for c in cores):
            return {c: stops[c] for c in cores}
    return {c: i * profile.get("ring.positions") // len(cores) for i, c in enumerate(cores)}


def simulate(kernel, profile, traces, scale, max_cycles, deadline, record_issue=True, on_line=None):
    """on_line(cycle, core, address, operation, background) is called for every line that reaches its
    core (a read) or its controller (a store's line), write-backs of evicted lines excluded."""
    cores = sorted({s.core for s in kernel.streams})
    usable = profile.get("card.usable_cores")
    sc = copy.deepcopy(kernel.scenario.get("multicore", {}))
    if set(sc) - SCENARIO_KEYS:
        raise InvalidInput("unknown multicore scenario keys %s" % sorted(set(sc) - SCENARIO_KEYS))
    # Eight detailed cores is the supported size; a scenario may ask for more (whole-card checks, slow).
    limit = sc.get("detailed_cores_limit", 8)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= usable:
        raise InvalidInput("detailed_cores_limit must be 1..%d" % usable)
    if not 1 <= len(cores) <= limit:
        raise InvalidInput("unit/ring needs 1..%d detailed cores" % limit)
    placement = sc.get("placement")
    if placement is None:
        placement = default_placement(profile, cores)
    try:
        placement = {int(k): v for k, v in placement.items()}
    except (ValueError, AttributeError):
        raise InvalidInput("placement must map core IDs to stops")
    if set(placement) != set(cores):
        raise InvalidInput("placement must name every detailed core exactly once")
    bg = sc.setdefault("background", {})
    if not isinstance(bg, dict) or set(bg) - BACKGROUND_KEYS:
        raise InvalidInput("unknown multicore background keys %s" % sorted(set(bg) - BACKGROUND_KEYS))
    enabled = bg.setdefault("enabled", scale == "ring")
    active = bg.setdefault("active_cores", usable)
    stride = bg.setdefault("address_stride_bytes", profile.get("multicore.mirror_address_stride_bytes"))
    sc["placement"] = {str(k): v for k, v in placement.items()}
    kernel.scenario["multicore"] = sc
    has_memory = any(ev.lines for events in traces.values() for ev in events)
    fabric = Fabric(profile, placement, background=enabled, scenario=sc,
                    max_events=sc.get("max_events", 20000000), max_pending=sc.get("max_pending", 400000),
                    max_cycles=max_cycles, deadline=deadline)
    fabric.on_line = on_line
    # record_issue: True, False, or the cores whose issue log is kept
    keep = (lambda c: record_issue) if isinstance(record_issue, bool) else (lambda c: c in record_issue)
    tiles = [Tile(kernel, profile, {s.context: traces[s.context] for s in kernel.streams if s.core == c},
                  fabric, c, max_cycles=max_cycles, deadline=deadline, record_issue=keep(c)) for c in cores]
    if enabled and has_memory:
        fabric.start_mirrors(cores, active, stride, bg.get("mirrors"))
    start = time.time()
    cycle = 0
    live = list(tiles)
    while live:
        if max_cycles is not None and cycle > max_cycles:
            raise BudgetExhausted("multicore cycle budget exhausted", partial=fabric.partial(), budget="cycles")
        if deadline is not None and cycle % 1024 == 0 and time.time() > deadline:
            raise BudgetExhausted("multicore wall-time budget exhausted", partial=fabric.partial(), budget="seconds")
        fabric.advance(cycle)
        for tile in live:
            tile.cycle = cycle
            tile.step()
        fabric.advance(cycle)
        cycle += 1
        if cycle % 64 == 0:
            live = [t for t in live if not all(c.done for c in t.ctx)]
        elif all(all(c.done for c in t.ctx) for t in live):
            live = []
    last_issue = cycle
    fabric.stop_mirrors()
    fabric.drain()
    fabric.flush()
    fabric.drain()
    rows = []
    fills = []
    for tile in tiles:
        end = max((c.last_issue_cycle or 0) for c in tile.ctx) + 1
        completion = max(end, max(c.max_done for c in tile.ctx), fabric.completed_by_core[tile.core])
        tile.python_seconds = time.time() - start
        row = tile._result(end, completion, sum(len(c.events) for c in tile.ctx))
        row.update(core=tile.core, predicted_cycles=completion, placement=placement[tile.core])
        if isinstance(tile.mem, TileMemory) and tile.mem.fill_times:
            row["mean_fill_cycles"] = sum(tile.mem.fill_times) / float(len(tile.mem.fill_times))
            fills.extend(tile.mem.fill_times)
        rows.append(row)
    envelope = max(max(r["completion_cycles"] for r in rows), fabric.now if has_memory else 0)
    useful = sum(ev.nbytes for ts in traces.values() for ev in ts if ev.insn.cls not in ("prefetch_l1", "prefetch_l2"))
    clock = profile.get("card.clock_hz")
    # steady state: from a quarter of the way (and not before every mirror has started) to the moment the
    # first context that touches memory runs out of work
    ends = [(c.last_issue_cycle or 0) + 1 for t in tiles for c in t.ctx if any(ev.lines for ev in c.events)]
    hi = min(ends) if ends else last_issue
    lo = hi // 4
    late = [m for m in fabric.mirror_cores if m["started"] is None or m["started"] >= hi]
    if late:
        raise InvalidInput("background mirror core %d never started: lag_requests is more than the requests its "
                           "detailed core makes before the first thread ends" % late[0]["core"])
    if fabric.mirror_cores:
        lo = max(lo, int(max(m["started"] for m in fabric.mirror_cores)) + 1)
    steady = dict(from_cycle=lo, to_cycle=hi,
                  card_lines_per_cycle=fabric.rate(lo, hi), detailed_lines_per_cycle=fabric.rate(lo, hi, True),
                  rule="lines that reached their core or controller between a quarter of the way (not before the last mirror core started) and the cycle the first context with memory accesses ran out of work")
    steady["card_gbs"] = steady["card_lines_per_cycle"] * 64 * clock / 1e9
    steady["detailed_gbs"] = steady["detailed_lines_per_cycle"] * 64 * clock / 1e9
    if fills:
        steady["mean_fill_cycles"] = sum(fills) / float(len(fills))
        steady["mean_fill_ns"] = steady["mean_fill_cycles"] / clock * 1e9
    mirrors = len(fabric.mirror_cores)
    pred = dict(predicted_cycles=envelope, predicted_cycles_per_unit=envelope / kernel.unit_count,
                issue_span_cycles=last_issue, unit_count=kernel.unit_count, unit_of_work=kernel.unit_of_work.get("description"),
                dynamic_instructions=sum(r["dynamic_instructions"] for r in rows),
                issue_events=sum(r["issue_events"] for r in rows), cores=rows, memory=fabric.describe(),
                steady_state=steady,
                detailed_useful_bytes=useful, detailed_bytes_per_cycle=useful / max(1, envelope),
                background=dict(enabled=enabled, cores=mirrors, stop_cycle=last_issue, drain_cycle=fabric.now,
                                address_stride_bytes=stride if mirrors else None,
                                backlog_peak=fabric.mirror_backlog_peak,
                                approximation="each other active core repeats one detailed core's off-core requests at the same cycle, from its own ring stop and on its own addresses, inside its own request limits"))
    pred["result_class"] = result_class(profile, fabric, tiles, sc, enabled, mirrors, kernel.scenario.get("memory"),
                                        steady_cycles=hi - lo)
    costs = {}
    for row in rows:
        for name, cost in row["stub_costs"].items():
            total = costs.setdefault(name, dict(calls=0, cycles_total=0))
            for key in total:
                total[key] += cost[key]
    if costs:
        pred["stub_cycles_total"] = sum(c["cycles_total"] for c in costs.values())
        pred["stub_calls"] = {name: dict(cost, cycles_each=kernel.calls[name].get("cycles"),
                                       cycles_per_byte=kernel.calls[name].get("cycles_per_byte", 0),
                                       model=kernel.calls[name].get("model", "none"),
                                       status=kernel.calls[name].get("status", "assumed"),
                                       source=kernel.calls[name].get("source")) for name, cost in costs.items()}
    counts = Counter({k: 0 for k in CAUSES})
    for row in rows:
        for context in row["per_context"].values():
            # Core diagnostics precharge branch_penalty at branch issue. Actual
            # blocked cycles are already counted by step() as spacing/core_busy;
            # adding the precharge would count them twice (including after exit).
            counts.update({k: v for k, v in context["stall_cycles"].items() if k != "branch_penalty"})
    total = sum(counts.values())
    pred["stall_attribution"] = dict(cycles=dict(counts), total_cycles=total,
                                     shares={k: v / max(1, total) for k, v in counts.items()},
                                     rule="first blocking cause per context per issue cycle; transaction queue totals overlap and are not stall shares")
    if enabled:
        pred["symmetry_full_card_bytes_per_cycle"] = useful / max(1, envelope) * active / len(tiles)
    assumptions = ["ring of %d stops with the cores, memory controllers and tag directories at the stops the profile lists; virtual addresses stand for physical ones" % fabric.positions,
                   "separate address, data and acknowledgement fabrics; a message takes the shorter way round and each link passes one message per service time in each direction",
                   "private inclusive LRU caches; reduced owner/sharer protocol; compatible pending reads share a fill and forward its data",
                   "a tag directory starts one request per td.lookup_cycles and a channel one line per its service time; banks, refresh and bus turnaround are inside those service times"]
    if mirrors:
        assumptions.append("the %d other active cores repeat the detailed cores' requests (not additional executed work); symmetry between cores is assumed, the largest mirror backlog was %d requests" % (mirrors, fabric.mirror_backlog_peak))
    for tile in tiles:
        assumptions.extend(s for s in tile.assumptions if s not in assumptions)
    return pred, assumptions, time.time() - start, [dict(e, core=t.core) for t in tiles for e in t.issue_log]


FEATURE_TEXT = {"one_core": "one core", "stream_read": "reads by several cores", "stream_write": "no-read stores by several cores",
                "mixed_read_write": "reads and stores together", "shared_lines": "lines shared between cores"}


def validation_block(profile):
    """The validation block of the ring layer (profiles/ring-7120.json), or of a profile that replaces it."""
    block = {}
    for raw in profile.chain:
        block = raw.get("validation", block)
    layer = load_profile(RING_LAYER)
    for raw in layer.chain:
        block = raw.get("validation", block) or block
    return block


def card_state(profile, block):
    """The card state a profile describes, among the states the validation block lists: each state is
    the set of values the parameters that change with it have (clock, idle memory latency, channel
    service times). None for any other clock, card or channel timing."""
    for sid, state in sorted(block.get("states", {}).items()):
        values = state.get("values", {})
        if values and all(profile.has(k) and abs(profile.get(k) - v) <= 1e-9 * max(1.0, abs(v)) for k, v in values.items()):
            return sid
    return None


def scope_failures(requires, observed, states=None):
    """Why a run is outside a scope: one sentence for every condition of the scope it does not meet.

    requires.compared names the card states the scope was compared in, each with the core counts
    compared there (null: any); requires.core_ranges is the same list for a scope without states.
    states: the validation block's state table, for the words."""
    out = []
    states = states or {}
    n, t, crowd = observed["active_cores"], observed["threads_per_core"], observed["cores_per_channel"]
    ranges = requires.get("core_ranges")
    compared = requires.get("compared")
    if compared is not None:
        sid = observed.get("card_state")
        where = " and ".join(states.get(k, {}).get("text", "state %s" % k) for k in sorted(compared))
        if sid not in compared:
            what = states.get(sid, {}).get("text", "state %s" % sid) if sid else "a card state that is not among the measured ones (another clock, card or channel timing)"
            out.append("%s: this kind of run was compared with the card in these states only: %s" % (what, where))
            ranges = None
        else:
            ranges = compared[sid]
    pages = requires.get("page_bytes")
    if pages and observed.get("page_bytes") not in pages:
        out.append("%s-byte pages: the card was compared with %s-byte pages only" % (
            observed.get("page_bytes"), " or ".join(str(p) for p in pages)))
    if ranges and not any(lo <= n <= hi for lo, hi in ranges):
        out.append("%d active cores: the card was compared for %s" % (n, " or ".join(
            "%d" % lo if lo == hi else "%d to %d" % (lo, hi) for lo, hi in ranges)))
    most = requires.get("max_threads_per_core")
    if most is not None and t > most:
        out.append("%d threads on a core touch memory: the card was compared with at most %d" % (t, most))
    most = requires.get("max_cores_per_channel")
    if most is not None and crowd > most * 1.05:
        out.append("about %.1f cores use one channel at a time: the card was compared with at most %d (with more, a channel "
                   "of the card delivers less than its capacity)" % (crowd, most))
    if requires.get("software_hints") and not observed["software_hints"]:
        out.append("no software prefetch hints: on more than one core the card was compared with hinted streams only")
    most = requires.get("max_instructions_per_line")
    if most is not None:
        work = observed.get("instructions_per_line")
        if work is None:
            out.append("the run does not state its instructions per line from memory: the runs compared with the card had at most %g" % most)
        elif work > most:
            out.append("%.1f instructions for every line from memory: the card was compared with threads that do nothing but read "
                       "(the bandwidth probe's loop, at most %g instructions a line); a kernel that computes on what it reads "
                       "has not been compared on more than one core" % (work, most))
    least = requires.get("min_steady_cycles")
    if least is not None:
        window = observed.get("steady_cycles")
        if window is None:
            out.append("the run does not state its steady-state window: the runs compared with the card had one of at least %d core cycles" % least)
        elif window < least:
            out.append("the steady-state window of the run is %d core cycles: the runs compared with the card had at least %d "
                       "(a shorter run still shows its start; give the threads more work)" % (window, least))
    return out


def latency_class(block, rc, core=None):
    """The class of a read latency taken from a run (a pointer chase on one core). The run itself must
    be a forecast, the latency scope must have been compared in the run's card state and page size,
    and the loads must run on a core the latency was measured from ("load_cores": the ring geometry
    is a fit to the paths of those cores and has no measurement from any other). The tolerance,
    evidence and conditions are then the latency scope's.
    core: the core the timed loads run on (None: not stated)."""
    if not isinstance(rc, dict) or rc.get("class") != "calibrated_forecast":
        return rc
    scope = block.get("scopes", {}).get("latency")
    observed = rc.get("observed", {})
    if scope is None:
        failed = ["no card measurement was compared"]
    else:
        req = {k: v for k, v in scope.get("requires", {}).items() if k in ("compared", "page_bytes")}
        failed = scope_failures(req, dict(dict(active_cores=0, threads_per_core=0, cores_per_channel=0), **observed), block.get("states"))
        measured = scope.get("requires", {}).get("load_cores")
        if measured is not None and core not in measured:
            failed.append("the loads run on %s: the latency was measured from cores %s only, and the ring geometry is a fit to "
                          "the paths of those cores" % ("core %d" % core if core is not None else "a core that is not stated",
                                                        " and ".join(str(c) for c in measured)))
    if failed:
        return {"class": "unvalidated_scenario_estimate", "shape": "latency", "observed": observed,
                "reasons": ["read latency: %s" % f for f in failed]}
    return dict(rc, shape="latency", tolerance_percent=scope.get("tolerance_percent"), evidence=scope.get("evidence"),
                conditions=scope.get("conditions"))


def result_class(profile, fabric, tiles, sc, enabled, mirrors, memory=None, steady_cycles=None):
    """calibrated_forecast only for a run inside a scope the ring layer's validation block names: the
    scope's conditions ("requires") are checked against what the run did and against the card state
    the profile describes. Anything else is an unvalidated_scenario_estimate; the reasons name the
    condition that failed and, where the card was measured, the error found there.
    memory: the kernel's memory scenario (page size and sub-model switches).
    steady_cycles: the length of the run's steady-state window in core cycles."""
    block = validation_block(profile)
    scopes, known = block.get("scopes", {}), block.get("known_errors", {})
    memory = memory or {}
    reasons = []
    if profile.synthetic:
        reasons.append("the profile is synthetic")
    if any(k in sc for k in ("channel_interleave", "td_interleave", "td_positions", "controller_positions")):
        reasons.append("the scenario replaces the measured channel map or ring layout")
    off = [k for k in ("tlb", "hardware_prefetcher") if memory.get(k) == "off"]
    if off:
        reasons.append("the scenario switches off %s: the comparison with the card ran with the sub-model%s on" % (
            " and ".join(off), "s" if len(off) > 1 else ""))
    sources = fabric.sources
    remote = sum(v for k, v in sources.items() if k.endswith("remote_l2") or k.endswith("merged_read"))
    reads = sum(c[0] for c in fabric.channel_lines)
    writes = sum(c[1] for c in fabric.channel_lines)
    threads = max([sum(1 for c in t.ctx if any(ev.lines for ev in c.events)) for t in tiles] or [0])
    active = len(fabric.memory_lines_by_core)
    busiest = max([sum(c) for c in fabric.channel_lines] or [0])
    # the work the detailed cores do for a line: instructions issued over lines that came from (or went to) memory
    issued = sum(c.issued for t in tiles for c in t.ctx)
    own_lines = sum(fabric.memory_lines_by_core.get(t.core, 0) for t in tiles)
    observed = dict(active_cores=active, threads_per_core=threads,
                    instructions_per_line=round(issued / float(own_lines), 2) if own_lines else None,
                    cores_per_channel=round(active * busiest / float(reads + writes), 2) if reads + writes else 0.0,
                    software_hints=any(ev.insn.cls in ("prefetch_l1", "prefetch_l2") for t in tiles for c in t.ctx for ev in c.events),
                    memory_reads=reads, memory_writes=writes, lines_from_another_core=remote,
                    card_state=card_state(profile, block), page_bytes=memory.get("page_bytes"),
                    steady_cycles=steady_cycles)
    # a kind of traffic counts from a twentieth of the lines on: the few stack lines a thread writes back
    # and the lines two neighbours both touch at the edge of their ranges do not make a run "mixed" or "shared"
    total = float(reads + writes)
    some = lambda n: total and n >= 0.05 * total    # noqa: E731
    feature = None
    if some(remote):
        feature = "shared_lines"
    elif some(writes) and some(reads):
        feature = "mixed_read_write"
    elif some(writes):
        feature = "stream_write"
    elif total:
        feature = "stream_read"
    if feature in ("stream_read", "stream_write") and active == 1:
        feature = "one_core"
    if feature is None:
        reasons.append("no line left the detailed cores, so nothing the ring model was compared on was exercised")
    elif feature not in scopes:
        reasons.append("%s: outside the validated scope of the ring model. %s" % (
            FEATURE_TEXT.get(feature, feature), known.get(feature, "No card measurement was compared.")))
    else:
        failed = scope_failures(scopes[feature].get("requires", {}), observed, block.get("states"))
        if failed:
            reasons.extend(failed)
            if known.get(feature):
                reasons.append(known[feature])
    if reasons:
        return {"class": "unvalidated_scenario_estimate", "reasons": reasons, "shape": feature, "observed": observed}
    scope = scopes[feature]
    return {"class": "calibrated_forecast", "shape": feature, "tolerance_percent": scope.get("tolerance_percent"),
            "evidence": scope.get("evidence"), "conditions": scope.get("conditions"), "observed": observed}
