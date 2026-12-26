# Capability and acceptance-gap report, knc-twin 0.5.5

Machine-readable: `python scripts/knc_twin.py capabilities --out <dir>` (`capabilities.json`);
coverage of real compiler output: `AUDIT.md` / `AUDIT.json` (the 0.3 audit); hardware agreement,
the decision bar and the open misses: `references/validation.md`; several cores against the card,
row by row: `references/card-validation.md`; what to measure next: `knc_twin.py calibration-plan`;
every change since 0.4.0: `CHANGELOG.md`.

## 0. Where 0.5.5 stands

| scale | what runs | compared with the card | result |
|---|---|---|---|
| instruction, region, core | one core, one to four threads, instruction by instruction | 119 characterization rows; 97 held-out rows of compiled code from the binaries that ran on the card | compiled code: median error 3.2%, largest 17.9%, 79 of 97 within 10%, right winner in 27 of 27 pairs more than 5% apart. The breadth criterion of the decision bar is not met (HPCG, the only M4 program, and two microbenchmark families; the bar asks for five M4 programs) |
| unit, ring (`--scale unit\|ring`) | up to eight cores in detail on the 7120's ring, with its tag directories, memory controllers and GDDR5 channels; at ring scale the other active cores repeat a detailed core's requests | 140 measurements of whole programs (bandwidth probe, power demo) | 76 rows inside a scope and within its tolerance, 28 calibration rows, 36 outside every scope with errors from -60% to +35% |
| pair, card (analytical) | formulas on measured bandwidths | four card-scale stand-in cases, reported apart | estimates only |

A unit or ring result is a `calibrated_forecast` only inside four scopes, all with 2 MiB pages:
one core that reads or stores whole lines in address order (within 10%), read streams with hints
on 2 to 16 or 48 to 60 cores whose threads only read (within 11%), the read latency of a
dependent load on core 29 or 59 (within 6%), and arithmetic without memory traffic on every core
(within 5%). Everything else is an `unvalidated_scenario_estimate` with the reason in the
result: three or four threads per core, a kernel that computes on what it reads on more than
one core, no-read stores by several cores, readers beside writers, 17 to 47 cores, more than
eight cores on one channel, streams without hints, lines that move between cores, 4 KiB pages,
other card states, a raised clock, the other card models and the 7120A.

The several-core comparison is in-sample: every row was on file while the model was built, and
the tolerances are the envelope of the rows that agree. Sixteen card requests with the twin's
figure for every row, written down before any run, are the independent test
(`references/validation.md`, "Open card requests"). Two things the card shows are not in the
model and are named there: the time of a line grows with the number of cores walking a buffer,
and what limits the whole card's read rate (a tag-directory stand-in reproduces it).

Sections 1 and 1b below are the record of earlier releases and are kept as written.

## 1. What changed from 0.2 to 0.3 and why

Two projects declined 0.2 because it was accurate on microbenchmarks but 17 to 32% off on real
loops and ranked the S12-31 variants wrongly. The six causes they named, and what 0.3 does:

| gap named | 0.3 |
|---|---|
| no front end: padding, slow NOP prefixes, alignment invisible | the binary adapter (`scripts/from_binary.py`) converts the function as built, with every instruction's bytes; the engine charges two decode cycles per 66/67/lock/segment/rep prefix after the first (R02 p.56; S12-31 padding rows 0 to 15 bytes all within 3%), executes padding NOPs (never paired), refuses to pair prefixed instructions, charges a core cycle per taken forward branch at several threads, and has an optional instruction-cache scenario. The S12-31 order and padding rankings are reproduced 22 of 22 |
| store path misses (independent store/reload +78 to +161%, stores without prefetcher 8x, scattered gathers -32%, four-thread streams +10%) | a load issues 4 cycles after any store of its context and pairs with a store (spill_reload.rt 4.1 vs 4.2 measured); TLB, L2 hardware prefetcher and memory service are on by default (memory.store_normal 34.6/47.0/85.1 vs 38.3/48.9/79.8); gathers and scatters complete one cache line per execution and re-executions wait for the previous data (gather_scattered.rt 176 vs 175); the four-thread stream stays 7 to 10% high (open) |
| coverage: calls, `vpmadd231d`, returns in loops, TLS, lock prefixes, no timing for sqrt/idiv/scatter/fence/x87 control; loop body only | calls and returns run (callees in the region are executed; others are costed stubs that never get a default cost); `vpmadd231d`, `fxam`, `ftst`, `frndint`, `sahf`, `xchg`, the lock family, `%fs:` TLS, symbolic immediates; sqrt, idiv and x87 control carry labelled Pentium priors (status assumed); fence and scatter still stop with `missing_parameter` (staged microbenchmarks). The whole function, not the loop body, is the unit. Audit: 341 of 357 innermost loops of the S12-30/HPCG/CG/characterization files timing-complete (was 294 of 317); the 16 left need the fence or scatter measurement |
| different inputs than the card run | `init.memory` file blocks bind the run's arrays (SHA-256 recorded); the S12-31 cases use the bench's own data; the S12-30 cases use the gate's generator and report the spread over input instances (2.5 to 6%) because the card's generator state is not reproducible |
| validation on real compiled code, separate from calibration | 105 held-out compiled rows from the binaries and objects that ran on the card (68 S12-31 row-loop variants, 16 HPCG toy kernels, 8 memory-bound HPCG SpMV builds, 16 S12-30 sparse products), 3 calibration rows named; results in `references/validation.md` |
| a bar and a habit | `validate_heldout.py` reports the bar (median error at most 10%, right winner in at least 90% of pairs more than 5% apart, at least 50 loops from at least 5 M4 programs); `calibration-plan` lists the microbenchmarks that settle each assumed value, the open misses and the held-out cases to add; `references/calibration.md` is the habit. The 3120 and 5110P profiles inherit the measured core layer as transferred values and say so |

What the report does not claim: the bar's breadth criterion is not met (the compiled rows come from
HPCG and one sparse microbenchmark family); the twin is a region model, not a system emulator; the
card scale is formulas on measured bandwidths.

## 1b. PhiWeather's WRF hot routines (S14-11, engine 0.3.1)

The binary adapter now resolves relocated switch tables, accepts the low-eight-lane YMM
source of `vcvtps2pd`, and supplies loop extraction, innermost-loop lists and complete per-line
reports. The driver and sixth-order-diffusion entries point to their actual objects.
Read-only coverage of the brief's patched WRF build:

| routine | instructions | innermost loops | timing-complete loops | functional coverage |
|---|---:|---:|---:|---|
| mynn_tendencies | 28536 | 653 | 516 | complete |
| mynnedmf_driver | 14248 | 134 | 122 | complete |
| dmp_mf | 17311 | 347 | 256 | complete |
| mp_thompson | 32873 | 135 | 135 | complete |
| mp_gt_driver | 5441 | 36 | 29 | complete |
| rslf | 48 | 0 | 0 | complete |
| advect_scalar | 29414 | 534 | 462 | complete |
| advect_scalar_pd | 61270 | 286 | 259 | complete |
| advance_uv | 7532 | 154 | 136 | complete |
| advance_mu_t | 3847 | 85 | 71 | complete |
| horizontal_diffusion_s | 10122 | 148 | 126 | complete |
| sixth_order_diffusion | 1902 | 12 | 12 | complete |
| rk_update_scalar | 3585 | 62 | 49 | complete |

All 13 routines convert whole. The only missing instruction-timing parameter in this
coverage run was `occupancy.scatter_cycles_per_line` (measured since, 0.4.0); coverage is not
native execution or proof of exact whole-function results. Calls still require stubs or included bodies, real
inputs must replace live-in placeholders, and reciprocal instructions use approximate
stand-ins until captures are selected.

`import-native` accepts isolated scatter occupancy rows and reciprocal/rsqrt captures.
Captures live under `fixtures/tables/`, load lazily, and are selected explicitly through the
kernel numerical policy; no measured table or new timing value is bundled. Synthetic table
tests establish importer and lookup behavior, not hardware agreement. The WRF call template
is `fixtures/wrf-calls.json`, with assumed illustrative costs and explicit functional models.
Heap calls now use a declared `init.heap` bump allocator: aligned distinct addresses,
calloc zero filling, realloc copying, and no-op free. Allocation sizes and summed charged
stub cycles are reported. Costs remain assumed and results using stubs remain unvalidated
scenario estimates. The `libc-calls` plan and `fixtures/libc-calls.json` stage a post-M4
native smoke request; separate measurements are still needed for each call and byte cost.
See `references/input-format.md` for report fields, loop selection, indirect-branch assumptions
and capture format.

## 2. Where native test time goes, and what the twin covers

Regions that consume repeated native testing in gcc_knc: the M4 programs (HPCG and its CSR/SymGS
shapes, STREAM, PolyBench, NPB), the characterization and gate microbenchmarks (S6-03/S8 catalog,
S12-30 gate variants, S12-31 layout tests), and the A/B windows of each tuning ticket. Audit of 13
real files at engine 0.3 (seven S12-30 gate variants, the HPCG shapes file, the CG application,
SpMV/SymGS applications, the 364-kernel catalog, the compiled fixtures):

| what | count | functional exact | timing complete |
|---|---:|---:|---:|
| functions | 455 | | |
| innermost loops | 357 | 357 | 341 |
| instructions in innermost loops | 7209 | | 5751 (80%) |

The 16 loops left at that audit were NPB CG's scatter loops and one `lock`-fenced loop. The
scatter cost was measured for 0.4.0 (`occupancy.scatter_cycles_per_line_by_contexts`), so the
scatter loops are timed today; `latency.fence` is still unmeasured and a region that needs it
stops with `missing_parameter`. The audit was not run again: its inputs are build outputs of the
repository.

Native time displaced so far (engine 0.5.0 figures, the same at 0.5.1 to 0.5.5): the S12-31 microbench window (68 variants,
one card window) is reproduced to 2 to 4% and its two rankings fully; the S12-31 HPCG toy
kernels to 2 to 11% (SpMV 2 to 4%, SymGS 8 to 11%) with every ranking right; the memory-bound
104-cubed SpMV builds within 1.2% (they are calibration rows now); the S12-30 gate's small cases
are 12 to 18% high but ranked right where the builds differ by more than 5%. A new variant of
these shapes gets a first answer off-card in seconds to minutes. A read stream on several cores
inside the scopes above gets a whole-card figure in one to seventeen minutes of host time. The
M4 gate itself (15 to 21 hours of card time) is not displaced: it runs whole programs, outside
the region model.

## 3. Implemented

**Inputs**: K1OM object files and linked executables with their `objdump -dr` listing
(`scripts/from_binary.py`: layout, padding, prefixes, calls, returns, constants, TLS, string
addresses); GCC-KNC and GCC 5.1.1 assembly (`scripts/from_gcc_s.py`: function or loop regions,
coverage audit); hand-written JSON records; the GAS subset inline; measured-run arrays as file
blocks. Nothing is simplified: unsupported instructions are kept and reported.

**Functional (exact)**: x87 add, subtract, multiply, divide, and square root round once to the control-word precision with the extended exponent range; stores then convert to the destination format. Scalar integer ALU in 8/16/32/64 bits with flags, shifts, popcnt, lzcnt, tzcnt, imul, idiv,
extensions, lea, moves, push/pop/leave, xchg, the lock family (xadd, cmpxchg, ...), sahf,
conditional branches, setcc, call/ret with the stack, mask ops; int32 vector ops, int64 logic,
`vpmadd231d`, `vpmadd233d`, `vfmadd233ps`, the carry, borrow and sign-setting forms; f32/f64 add/sub/subr/mul/max/min and all FMA forms with one rounding in four modes,
FTZ/DAZ, NaN propagation; compares, blends, conversions, swizzles, broadcasts, up/down conversions,
masked loads/stores, vloadunpack/vpackstore, gather/scatter with the hardware's one-line-per-
execution completion, vpermd, vpermf32x4; the x87 stack with extended precision, control word,
loads, stores, integer conversions, fxch, fchs, fabs, fsqrt, fcom/fucom/fcomi, fxam, ftst, frndint,
fnstsw, fldcw, fnstcw. Stubs: memcpy/memmove/memset exact; libm sqrt/fabs/floor/ceil/trunc/
fmin/fmax/copysign exact, other libm functions from the host library and marked approximate.

**Timing (core scale)**: 1-4 in-order contexts, U/V pairing with the measured rules (cmp/jcc
pairs; nop, jmp and x87 issue alone; an instruction with a two-cycle prefix does not pair; a load
and a store may issue together, two loads or two stores may not), 2-cycle same-context spacing,
prefix decode delay, round-robin picker, register/flag/mask/x87 scoreboard, 3-cycle AGI,
store-to-load interlock and forwarding, demand-miss and store-miss stalls, nonblocking software
prefetch, 8-entry outstanding-miss limit, LRU L1/L2 line tracking, DTLB, streaming L2 hardware
prefetcher, per-core memory service, no-read store costs, gather unit occupancy, x87 memory-operand
serialization, x87 multiplier/divider occupancy, integer multiplies one at a time in the same unit
(nine cycles each on the 7120, measured with one thread), L2-prefetch issue rate, fence and
locked-instruction serialization, costed stubs, taken-forward-branch core bubble, optional
instruction cache. Lines declared warm that do not fit their cache sets are counted and named.

**Timing (several cores, `--scale unit|ring`)**: up to eight detailed cores, each the core-scale
engine with its limits on requests in flight (8 first-level fills, a read window of 24 lines of
which the hardware prefetcher may hold 18, 12 write-out entries); one bidirectional slotted ring
of 78 stops with separate address, data and acknowledgement fabrics; 64 tag directories with a
lookup time and a bound on transactions in hand; 8 memory controllers with two GDDR5 channels
each, lines assigned in runs of 62, a service time per channel for reads and for stores with ECC
on and off; lines fetched from another core's cache; mirror cores for the rest of the card at
ring scale; card states (Turbo, ECC, page size) as overlays. Every parameter has its source in
`references/parameters.md` and `references/multicore-design.md`: published facts with page
numbers, card measurements, or a named assumption.

**Bounds**: trace bounds, loop MII (ResMII, RecMII, iteration critical path), exhaustive reorder
search. **Scales**: instruction, region, core, unit and ring simulated; pair and card analytical.

**Workflow**: result classes on every number, `compare`/`batch`/`rollup` with a frozen profile
hash, native requests for anything the model cannot rank, `prepare-native`/`import-native`,
`calibration-plan`, the held-out harness with the decision bar, and the card harness
(`scripts/validate_card.py`), which refuses to write its report when a run the engine calls a
forecast misses its tolerance.

**Host execution**: independent simulations run in worker processes (`--jobs N|auto|max` or
`KNC_TWIN_JOBS` on `batch`, `rollup`, `selftest`, `scripts/validate_card.py` and
`scripts/validate_heldout.py`; the default uses the host's processors, eight at most). The
results do not depend on the number of processes; a run falls back to one process when no worker
can start. One simulation is one sequential event loop.

## 4. Not implemented (explicit)

- Mnemonics outside the table (rejected, never costed); indirect jumps and calls; `rep` string
  instructions; segments other than fs/gs; exact bit patterns of `vrcp23ps`, `vrsqrt23ps`,
  `vexp223ps` (approximate); `vlog2ps` (timing only).
- Unknown in every bundled profile: `latency.fence` (lock prefix, mfence): a region using it
  stops with `missing_parameter`; at unit and ring scale atomics, fences and scatters are
  refused. The scatter cost is a fit to one kernel at one, two and four threads. Priors, not
  measurements: `popcnt`, `lzcnt`, `tzcnt` with more than one thread (S18-277 timed one), `fsqrt`, `idiv`, x87 control (Pentium timings, labelled), `movslq` cost, x87
  pairing with scalar instructions other than the jump.
- No operating system, system calls, files, MPI or shared-memory processes; no whole-program runs;
  callees outside the region are stubs; no barriers or locks between the threads of a
  several-core run. Second-level TLB and page walks, frequency and thermal effects, pseudo-LRU
  replacement.
- Several cores: more than eight detailed cores; ring messages that are refused and go round
  again; the tag directories' real hash, stops and capacity (a stand-in fitted to three rows);
  whatever makes the time of a line grow with the number of cores that walk a buffer (the twin
  reads 15% high on 30 cores and up to 28% high on no-read stores by several cores); readers
  beside writers (-16% to +31%).
- Pair and card scales are formulas on measured bandwidths and stay estimates. The simulated
  unit and ring scales are compared with the card (section 0).
- The decision bar's breadth: compiled rows from HPCG and one sparse microbenchmark family, not
  from five M4 programs; the 3120 and the 5110P have no measurement of their own, the 7120A only tests of single instructions.

## 5. Result classes

`bounds` results are conditional bounds under the model's listed assumptions; `simulate` results
are unvalidated scenario estimates unless the kernel declares a validated shape
(`references/validation.md`), in which case the result is a calibrated forecast with that shape's
error band; a result with stub calls is never a calibrated forecast; a unit or ring result is a
calibrated forecast only when it meets every condition of a scope in the ring profile's
validation block (section 0), with that scope's tolerance, and otherwise names the condition
that failed; analytical pair/card totals and roll-ups over unvalidated regions are unvalidated
scenario estimates.

## 6. Known model uncertainties carried as alternatives

`latency.vector_load_l1` 5 derived (R08: 3; overlay with 12); `latency.l2_hit` 24 vs 11 (R17);
`l2.hw_prefetch_depth_lines` 16 derived (8, 24);
`latency.branch_mispredict_penalty` 5 per branch (the four-thread random row is 34% under);
`store.load_after_store_interlock_cycles` 4 (one-thread row says 5) and
`store.load_after_store_interlock_scope` (a rule chosen on three one-core class walks);
`latency.x87_load` 3 and `latency.x87_mem_operand_load` 1 (only the sum 7 is measured; the row
loops are 3% slow); `frontend.taken_branch_core_bubble_cycles` 1 for forward transfers (one
four-thread row); `latency.memory` 357 measured at 1.238 GHz with 4 KiB and with 2 MiB pages (328,
361; 368 with Turbo on); `l2.outstanding_read_requests_per_core` 24 (23, 32); `l2.request_entry_grant` random
vs oldest (moves the compared read rows by 2.8 points at most); `fp.ftz_rule` tiny vs
tiny_and_inexact. Several cores: `td.lookup_cycles` 20 and `td.entries` 16 (a stand-in fitted to
three rows), `ring.td_stops` and the directory hash (assumed), `ring.hop_cycles` (fitted at one
clock from two cores).
