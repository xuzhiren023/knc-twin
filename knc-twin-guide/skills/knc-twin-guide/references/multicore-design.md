# The multi-core model (`--scale unit|ring`)

*Copied from knc-twin 0.5.2 for the knc-twin guide. Files it names under `scripts/`, `profiles/`, `fixtures/`, `tests/` and other `references/` documents are in the project repository.*

Engine 0.5.2. This file says what the unit and ring scales simulate, where each number comes
from, and how to read a result. What was compared with the card, row by row, is
`references/card-validation.md`; the summary and the limits are in `references/validation.md`.

Sources are named as in `references/sources.md` (R01, R02, R08, R22) with page or slide numbers.
"S15-68" is the gcc_knc project's bandwidth probe on its Xeon Phi 7120P; its phases (map, pool,
fronts, latency, fixed) are the measurements the card parameters come from.

## What it is for

Up to eight cores are simulated in detail: each is the core-scale engine (issue, pairing, x87,
caches, DTLB, prefetchers) with its real limits on requests that leave the core. They share one
ring, 64 tag directories and 16 GDDR5 channels.

- `--scale unit`: only the detailed cores exist. Two to eight cores of a larger job, or the
  whole job when it has eight cores or fewer.
- `--scale ring`: the rest of the card is busy too. Every other active core repeats the off-core
  requests of one detailed core, on its own lines and from its own ring stop (a "mirror" core,
  below). The result is a whole-card figure with eight cores simulated instruction by
  instruction.

Every result carries a `result_class`. It is a `calibrated_forecast`, with a tolerance, only for
the kinds of run that were compared with the card and agreed; anything else is an
`unvalidated_scenario_estimate` whose reasons say which condition failed and, where the card was
measured, how large the error was there. See "What is validated" below.

## What is simulated

### Cores

A detailed core is the one-core engine unchanged (`references/architecture-model.md`), except
that a line from outside the core arrives when the ring, the directory and the channel deliver
it, not after a fixed latency. Its limits on requests in flight are the core-scale ones:

| limit | value | source |
|---|---|---|
| first-level fills (demand misses and first-level hints) | 8 per core | R08 (eight outstanding L1 misses); S15-68 pool phase (bursts of hints finish eight lines per fill time) |
| lines on their way from outside the core (the read window) | 24 per core | S15-68 one-core streams (23.0 lines in flight at the 276 ns fill time; 24.1 to 24.3 with the card loaded); R01 p.19 gives about 38 requests per core in all, R02 p.68 32 read buffers |
| of those, lines the hardware prefetcher may hold | 18 per core | S6-03 one-core streams without hints at 1.238 GHz (18.3 lines in flight with four threads, 14.9 with two) |
| write-out entries (a no-read store holds one until its controller takes the line) | 12 per core | R02 p.68: 16-entry write-out and snoop-out buffer, at least 4 kept for snoops |
| hardware prefetcher | 16 streams, each inside one 4 KiB page | R01 p.19 |

Software and hardware prefetches wait for room in the read window; a demand miss never waits for
it. When several threads of a core wait for a freed read-request entry, the entry goes to one of
them at random (`l2.request_entry_grant`; the alternative `oldest` keeps the threads in step).
That choice reproduces the 6% a whole-card block walk loses with two threads per core, and is not
measured directly (LEAD-REQUEST request 6).

### Ring

One bidirectional ring of 78 stops (`ring.positions`): 61 core stops, 8 memory-controller stops,
4 empty stops at the PCIe interface and 5 between the two controllers on the outer edge. The
order follows R08 slide 40 (four rows of cores, a pair of controllers at each row end); the two
empty-stop counts and the assignment of controllers to stops were fitted to idle fill times
measured per channel from cores 59 and 29 (S15-68 latency phase, rms 2.2 ns).

- Three independent fabrics, address, data and acknowledgement, one ring of each in each
  direction (R02 p.67). The data ring is 64 bytes wide, so a line is one message.
- A message takes the shorter way round. Each fabric and direction is a train of slots that
  passes every stop; a message waits at its source for an empty slot and is not held on the way
  (R01 p.16: the rings do not queue). Messages that are refused at their destination and go round
  again are not modeled.
- One stop takes 1.241 ns (`ring.hop_cycles` 1.654 cycles at 1.333 GHz), from the same fit.
  Whether the time of a stop follows the core clock is not known; it was measured at one clock.

### Tag directories

64 directories (R08; R22 p.2), each holding the state of 1/64 of memory. Which directory owns a
line is an unpublished hash of the physical address (R22 p.2); the twin spreads lines evenly and
without pattern (`td.interleave: hash`) and spreads the directories evenly round the ring
(`ring.td_stops`, assumed: their stops are not published).

Every request that leaves a core goes to the directory of its line first (R02 p.69). A directory
starts one lookup at a time (`td.lookup_cycles` 20) and has at most 16 transactions in hand, from
lookup to acknowledgement (`td.entries`); a request that finds them taken waits at the
directory. **These two numbers are a fitted stand-in, not an identified mechanism.** The card
shows a whole-card read limit near 2.6 lines per core cycle and loses 11% to 15% when the
workers' channels are assigned at random; the pair was set on three rows (B.comb, B.c48.comb,
B.shuffle.comb) so that the twin shows both. Refused messages that go round the ring again
(R01 p.16) would act alike. From 48 to 60 cores the card gains 5.7% to 10.5% on the four
pairs of rows on file and the twin 0.6% to 2.6%: the twin's whole-card rate is nearly flat there.

### Line state

A reduced owner and sharer protocol, not a complete coherence engine:

- A line nobody holds is read from its channel. A line another core holds is read from that
  core's L2, clean or modified, through the directory (request, forward, data, acknowledgement).
  The mean cost of that path is anchored to one card figure (`latency.remote_l2_line_ns`, 192 ns)
  and nothing else was compared: runs that move lines between cores have no validated scope.
- Reads of one line that arrive while a fill is on its way share that fill.
- A store to a line needs the line for writing: other holders are invalidated and acknowledge
  first. The only holder of a line writes it with no directory visit.
- A no-read store (`vmovnrngoaps`, `vmovnrngoapd`, `vmovnraps`, `vmovnrapd`) reads nothing. The
  line waits in a write-out entry until its controller takes it.
- A modified line that leaves a core's L2 is written back through its channel.

Two threads of different cores that write the same line cannot be executed functionally (each
thread's trace is computed alone), and such a kernel is refused. Atomics, fences and scatter are
refused at these scales as well (no measured cost for the lock prefix).

### Memory controllers and channels

Eight controllers with two GDDR5 channels each (R01 p.13, R02 p.72). Consecutive physical lines
rotate over the 16 channels in runs of 62 lines; channels c and c+8 belong to controller c
(S15-68 map phase, measured with ECC on and off; R02 p.72 gives the interleave as 4 KiB at a
time, which the card does not show). Virtual addresses stand for physical ones: with 2 MiB pages
the runs inside a page are exact, and the phase of each page is taken as zero.

A channel starts one line per service time, read or write, however many cores wait:

| state | read | write | measured on |
|---|---|---|---|
| ECC on | 4.1443 ns per line (15.44 GB/s) | 5.0561 ns (12.66 GB/s) | eight cores on one channel (`conc1@8`, `wconc1@8`) |
| ECC off | 3.7372 ns (17.13 GB/s) | 4.2556 ns (15.04 GB/s) | the same cases with ECC off |

Sixteen channels at those rates would deliver 247 GB/s (ECC on) and 274 GB/s (ECC off); the
card stops near 220, which is the directory stand-in above, not the channels. The documented
352 GB/s (R01 p.13: 16 channels at 5.5 GT/s) is the electrical limit and is not reached.

A read returns after the idle memory latency less the modeled route (controller, GDDR5 access
and fill: the remainder is one constant). The idle latency is 368 cycles at 1.333 GHz (276 ns)
and 357 cycles at 1.238 GHz (288 ns), measured; it is neither constant in cycles nor in ns. A
written line belongs to its controller once the channel starts on it, and the core's write-out
entry is free `memory.write_accept_ns` (22.4 ns) later; that time was set on one row (one core,
two threads of no-read stores).

The card has losses the channel model does not: with more than eight cores on one channel a
channel delivers less than its capacity (13.5 GB/s for 16 to 60 readers with ECC on, 11.5 for
120 threads). Runs like that are outside the validated scope.

### Mirror cores (`--scale ring`)

With `background.enabled` (the default at ring scale), every active core that is not simulated
in detail is a mirror of one detailed core. A mirror

- sits at its own ring stop and uses its own lines (the detailed core's address plus an offset),
  so it loads the directories, the ring and the channels as a real core would;
- makes the requests its detailed core makes, in the same order per thread, inside its own
  limits (24 reads, 12 write-outs, the same grant rule); a request that finds them full waits;
- can be given a start lag (`lag_requests`), so that it works through its requests at its own
  pace instead of in step with its detailed core.

Mirrors execute no instructions and add no work to the result: they are load. The approximation
is that the cores of the card behave alike. `scripts/validate_card.py` checks it on six cases
by simulating every core in detail as well (`--mode check`); the two ways differ by at most 0.7
points on four of them, by 3.8 points on one (30 cores walking their blocks) and by 3.6 points on
one (30 cores storing to their blocks).

## Card states

Core timing is in cycles; the channels and the idle memory latency are in wall time and depend
on the card's state. A state is a pair of overlays over `card-7120-measured`:

| state | overlays | clock | measured in that state |
|---|---|---|---|
| Turbo off, ECC on | none | 1.238 GHz | core timing (the characterization runs); no multi-core row was rebuilt |
| Turbo on, ECC on ("B") | `state-turbo-on` | 1.333 GHz | the channel map and service times, the idle latency by channel, one-core rows, reads, stores, mixed rows |
| Turbo off, ECC off ("C") | `state-ecc-off` | 1.238 GHz | channel service times, reads, stores |
| Turbo on, ECC off ("D") | both | 1.333 GHz | two whole-card reads and the power demo |

A raised reference clock (overclock) has no overlay: nothing was measured in it, and whether the
channels and the idle latency follow the reference clock is not known. A profile whose clock,
idle latency or channel times are not those of a state above is in no state the engine knows,
and every run on it is an estimate (`--clock-hz` of `validate_card.py --predict` changes the
core clock alone). The 7120A is assumed to equal the 7120P; no row from it was compared, so a
forecast applied to that card is an estimate until rows from it agree (request 13).

## Running a case

Streams name their core and thread: `"core": 0..`, `"context": 0..3`. The scenario:

```json
"scenario": {
  "memory": {"type": "line_tracking", "cold_level": "memory", "page_bytes": 2097152},
  "multicore": {
    "placement": {"0": 0, "1": 31},
    "background": {"enabled": true, "active_cores": 60},
    "detailed_cores_limit": 8
  }
}
```

| key | meaning |
|---|---|
| `placement` | ring stop of each detailed core. Default: the core's own stop (`ring.core_stops`). |
| `background.enabled` | mirror cores on (default at `ring`) or off (default at `unit`). |
| `background.active_cores` | cores at work, detailed ones included (default `card.usable_cores`, 60). |
| `background.mirrors` | an explicit list: `{"core": id, "of": detailed core, "offset_bytes": n, "lag_requests": n}`. Without it the mirrors are spread over the free core stops. |
| `background.address_stride_bytes` | address distance between a detailed core and its mirrors when no list is given. |
| `detailed_cores_limit` | more than eight detailed cores (up to 60) for a check; slow. |
| `channel_interleave`, `td_interleave`, `td_positions`, `controller_positions` | replace the measured maps (`runs`, `hash`) by a synthetic one (`line_modulo`, `xor`, `page`, `single_channel`, `single_slice`). The result is then never a forecast. |
| `max_events`, `max_pending` | budgets; exceeding one ends the run `budget_exhausted`, never with a number. |

Use 2 MiB pages (`"page_bytes": 2097152`) to stay inside the compared conditions; the default
is 4 KiB.

**Budgets.** A run at these scales can be long: the compared runs take up to 104 seconds of host
time each and one of them 17 minutes (the power demo's mixed row), and a kernel that computes on
its lines takes several minutes. `--max-seconds` is therefore 3600 by default at `unit` and
`ring` (120 at the core scales; 0 for no limit).
`--max-cycles` (20,000,000 simulated core cycles) and the scenario keys `max_events` and
`max_pending` are the other limits. A run that reaches one ends with status `budget_exhausted`
and exit code 5 and has no prediction: `message` starts with `TRUNCATED RUN, NO PREDICTION` and
names what set the limit, and `truncated` holds the limit, how far the run got (`reached`) and
how to run it to the end (`to_finish`). Up to 0.5.0 these scales had the 120 seconds of the
core scales, no document said so, and the message named no option.

The result (`prediction`) holds, besides the per-core rows of the core scale:

- `steady_state`: lines per cycle and GB/s of the card (`card_gbs`) and of the detailed cores
  between a quarter of the way and the cycle the first thread with memory accesses ran out of
  work, and the mean fill time. This is the figure to compare with a measured bandwidth.
- `predicted_cycles`: the completion envelope of the finite run (start-up and drain included).
- `memory`: per controller queues and bytes, sources of the lines (memory, another core, shared
  fills), ring traffic per stop, the mirror cores and their backlog.
- `stall_attribution`: the first blocking cause per thread and issue cycle (`ring_hops`,
  `directory_lookup`, `controller_queue_wait`, `core_local_miss`). Shares of blocked issue
  cycles, not of wall time.
- `result_class`: class, shape, and either tolerance, evidence and conditions (a forecast) or
  the reasons (an estimate); `observed` lists what the run did (active cores, threads per core,
  cores per channel, hints, lines from memory and from other cores, the instructions the
  detailed cores issued for every line they exchanged with memory, card state, page size, the
  length of the steady-state window).

`scripts/validate_card.py --predict CASE ...` builds and runs any case of the S15-68 probe's
grammar (block and class walks, stores, mixed teams, a pointer chase beside a load) for a card
state, a core count, a page size or a clock, and prints the figure with its class.

## What is validated

The scopes, their conditions and tolerances are data: the `validation` block of
`profiles/ring-7120.json`. The engine checks every run against them (`multicore.result_class`),
and `scripts/validate_card.py --report` fails when a run the engine calls a forecast is outside
its tolerance, or when a stored verdict no longer matches the scopes.

A scope holds for the card states and core counts it has rows in, with 2 MiB pages, the TLB and
hardware-prefetcher sub-models on, the measured maps, and a run long enough to show a steady
state: the steady-state window must hold at least 50,000 core cycles on one core and 100,000 on
several (`requires.min_steady_cycles`: the shortest among the compared runs, which had 50,900
and 102,600). A shorter run still shows its start: two threads of one core read 4.46 GB/s with
a window of 11,000 cycles and 5.38 with 50,400, where the card reads 5.33; eight cores read
29.8 GB/s with 7,300 cycles, 42.3 with 27,300 and 43.1 with 97,900. Figures are those of
`references/card-validation.md`:

| scope | conditions | tolerance | rows | median error | largest |
|---|---|---|---|---|---|
| `one_core` | one core, one or two threads, reads or stores of whole lines in address order, any hints; Turbo on, ECC on | 10% | 11 | 2.5% | 9.3% |
| `stream_read` | 2 to 16 or 48 to 60 cores that only read (at most 13 instructions for every line from memory), hinted streams, one or two threads per core, at most eight cores per channel; Turbo on with ECC on, Turbo off with ECC off; 60 cores with Turbo on and ECC off | 11% | 46 | 3.7% | 9.3% |
| `latency` | a dependent load from memory on core 29 or 59, card idle or beside a read load inside `stream_read`; Turbo on, ECC on | 6% | 18 | 1.6% | 5.9% |
| `compute` | arithmetic without memory traffic on every core (the core model times the core count; one row) | 5% | 1 | 2.0% | 2.0% |

**Work per line.** The 46 read rows are loops that only read. A block walk issues 5.8 to 5.9
instructions for every line its core exchanges with memory and a class walk 12.1 to 12.2
(`result_class.observed.instructions_per_line`), so the scope ends at 13
(`requires.max_instructions_per_line`): no kernel that computes on what it reads was compared on
more than one core. 0.5.0 had no such condition and called every hinted read kernel inside the
other conditions a forecast within 11%. Three decode kernels of the project (16 to 17
instructions a line, 60 cores, two threads each) were called forecasts that way and stood 17%
and 25% to 32% below, and 2% to 8% above, the card rates on file for those formats. Those rates
come from later builds of the kernels and were taken during whole decode runs, so the
comparison is not like for like and counts neither as a miss nor as agreement. Request 16 of
the card requests asks for the like-for-like rows; until they agree such a run is an estimate.

**How far the agreement goes.** The comparison is in-sample: every one of the 140 rows was on file
while the model was built. The tolerances are the envelope of the rows that agree, rounded up, and
the scopes were drawn with the errors in view; they are a statement about the measured cases, not
a guarantee for a new one. Three kinds of rows count for nothing and are marked calibration rows
(28 in all):

- rows that fixed a number: the channel service times (four one-channel rows), the acceptance
  time of a stored line (one row), the tag-directory stand-in (three whole-card rows), the idle
  memory latency and the ring geometry (the all-channel latency and all sixteen
  core-to-controller latencies on file, from cores 59 and 29);
- rows that chose between rules: three one-core class walks decided which loads wait after a
  scalar store (`store.load_after_store_interlock_scope`: -17.4%, -5.9% and -3.1% with the 0.4.0
  rule, -8.1%, +0.7% and -0.2% with the chosen one).

One rule was chosen with rows of a scope in view without deciding them: who gets a freed request
entry (`l2.request_entry_grant`). With the other rule the 46 read rows of several cores move by
2.8 points at most and none leaves its tolerance (what-if run of all 46).

The store rows respond to the phase in which the threads of a core start. The probe's store
worker multiplies once in its start-up code. When the core model gave the integer multiply its
measured nine cycles and made the threads of a core take turns at the one multiplier (K27 in
`CHANGELOG.md`), the two threads of every storing core started nine cycles apart instead of
together, and nothing else changed. The 23 rows with storing cores moved, the read rows did not:
15 cores storing to their blocks by 3.1% (83.6 to 81.0 GB/s, against 73.4 measured), four more
rows by 1.2% to 1.8%, the rest by under 1%. A what-if run with the earlier multiply gives the
earlier figures back exactly. Nineteen of the 23 are outside every scope; the one validated row
(one thread storing from one core) moved by 0.005% and the three calibration rows by 0.3% at
most. So a figure for no-read stores by several cores carries up to about 3% from the start
phase alone, besides the errors in the table below.

What the latency rows show is narrower than their number suggests. Sixteen of the eighteen are
idle latencies on the second channel of each controller from cores 59 and 29: they share their
ring paths with the rows the geometry was fitted to, so they show that the two channels of a
controller answer alike. A fit of the geometry without four of its sixteen rows gives the same
stops and predicts the four within 1.1% (`tests/test_v05_card.py`, TestLatencyEvidence), but no
third core was measured, so the engine calls a latency from any other core an estimate. The two
loaded rows (the chase beside 59 reading cores, +1.6% and +5.9%) set the tolerance.

The test the model could not have been fitted to is `LEAD-REQUEST.md` of the development copy:
sixteen card requests (fourteen for this model, two for the core model), each row with the twin's
figure written down before the run
(`references/validation.md`, "Open card requests").

Outside every scope, with the error measured where a measurement exists:

| kind of run | twin against card |
|---|---|
| reads by 17 to 47 cores | +15.0% on 30 cores walking their blocks; -2.2% to +2.7% on class walks (three rows) |
| more than eight cores reading one channel | +14% to +35% with ECC on, +3% to +26% with ECC off |
| more than two threads per core | +17.9% and +5.1% on the two power-demo rows (four threads per core, no hints). Reported by the project and no rows of this record: its inference kernels on 59 cores with four threads each were 4% to 14% from the card, one-row tiles slower in the twin and wider tiles faster (S18-033) |
| reads without software hints on several cores | the two power-demo rows above; no row with one or two threads per core |
| a kernel that computes on what it reads (more than 13 instructions for every line from memory) | not compared like for like; reported against rates of later builds: -17%, -25% to -32% and +2% to +8% (request 16) |
| a raised core clock | not measured: no overlay, and every run in a state the engine does not know is an estimate |
| the Xeon Phi 7120A | not measured; assumed to equal the 7120P (request 13) |
| no-read stores by several cores | -15% to +28% over 15 rows; block walks +10% (15 cores) to +28% (60 cores) |
| readers beside writers | -16% to +31% over three rows |
| read latency beside stores | -60% on the one row; beside 16 cores on one channel +12% on the loaded channel |
| lines that move between cores | not compared |
| read latency from a core other than 29 and 59 | not measured |
| one core, or read latency, with ECC off or Turbo off | not measured in those states |
| 4 KiB pages | not rebuilt |
| a run with a steady-state window shorter than the compared runs had | not a steady state (figures above) |

## What the card shows that the model does not have

- **Block walks slow down with every core that joins.** The time one line takes on the card
  grows from 276 ns with one core to 344 ns with 16, 427 with 30 and 466 with 60; in the twin the
  cores settle one channel run apart and the time stays near the one-core value until the
  directory limit binds. The card behaves as if the cores sat on the channels at random; no
  mechanism tested reproduces it. This is the source of the errors on 17 to 47 cores and on every
  multi-core store walk (LEAD-REQUEST requests 1 and 5).
- **A channel with more than eight cores on it delivers less than its capacity** (request 10).
- **The whole-card read limit** is imitated, not explained (requests 2 and 5).
- **No-read stores from one core**: two measurements 8% to 13% apart are not reconciled
  (request 9).

## Known simplifications

- The directory hash, the directory stops and the phase of physical pages are not known; the
  twin's choices are stated above.
- DRAM banks, refresh and bus turnaround are inside the channel service times.
- True LRU replaces the hardware's pseudo-LRU in the private caches.
- The operating system (timer ticks, page faults, thread migration) does not exist.
- Mirror cores assume the cores of the card behave alike.

## History

0.4.0 shipped a ring model with assumed maps (a 61-position ring, `line_modulo` channels, a
channel service time derived from the card plateau by equal sharing) and open-loop background
traffic replayed from the previous epoch; every result was an unvalidated estimate and no
comparison with the card was planned. 0.5.0 replaced the geometry, the channel map, the service
times, the request limits and the background by the ones above, added the steady-state rate, and
compared 140 rows with the card. `CHANGELOG.md` lists each change; the scenario keys
`background.epoch_cycles` and `seed` no longer exist. 0.5.1 changed no figure of this model: it
narrowed the read scope by the work per line, gave these scales their own wall-time budget and
made a truncated run say so.
