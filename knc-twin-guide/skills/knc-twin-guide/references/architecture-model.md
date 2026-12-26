# The core model

*Copied from knc-twin 0.5.5 for the knc-twin guide. Files it names under `scripts/`, `profiles/`, `fixtures/`, `tests/` and other `references/` documents are in the project repository.*

Target: one Knights Corner core (K1OM, IMCI). Not Knights Landing, not AVX-512, not an
out-of-order x86. Source ids (R01, R02, ...) are listed in `sources.md`; measured values
come from the gcc_knc characterization runs named in `profiles/card-7120-measured.json`
and are checked row by row in `validation.md`.

## Contexts and issue

- Four hardware contexts; the kernel activates 1-4 of them (`streams`). Each context is a
  strictly in-order instruction stream (R01 §2.1, R17 slide 10).
- Per cycle the core issues at most two instructions, both from the same context: the first on
  the U pipe, the second on the V pipe if the pairing rules allow (R01 §2.1, R02 p.34).
- A context cannot issue in consecutive cycles: after an issue event its next issue is at least
  `core.min_issue_gap_same_context` (2) cycles later (R02 ch.4, R17 slide 11; measured 2.08
  ticks per independent op at one thread). Two or more contexts can fill every cycle.
- Context selection: among contexts that are eligible this cycle (not spaced out, not stalled,
  head instruction's operands ready, resources free), the one that issued least recently wins;
  ties go to the lower context number (round-robin picker, R02 ch.4, R17 slide 10). A context
  that is stalled never issues out of order and never lets later instructions bypass the head.
- Front end (0.3.0). With code layout (records carrying `encoding` from `scripts/from_binary.py`):
  an instruction with k two-cycle prefixes (66, 67, lock, segment, rep: R02 p.56) cannot issue
  before `frontend.slow_prefix_decode_cycles` x k cycles after its context's previous issue, so
  one such prefix is hidden by the two-cycle spacing and each further one costs two cycles
  (S12-31 padding rows: the assembler's 10- to 15-byte NOPs with 66/2e prefixes); such an
  instruction does not pair. Alignment padding executes as the NOPs it is. The loop-top offset
  and 16- or 64-byte boundary crossings cost nothing (S12-31 mis_4..mis_60 within 0.45 ns per
  row). Without layout these effects are not modeled and the result says so.
- Each taken branch costs the core `frontend.taken_branch_core_bubble_cycles` (1, derived from
  the S8-01 C10 fixed-direction row at four threads: 17.02 vs 12.4 without it) for the
  prefetch-buffer refill (R02 ch.4); at one thread the same-context spacing hides it.
- Instruction cache: assumed resident (hot region). `scenario.frontend.icache` `cold_l2` or
  `cold_memory` adds a 32 KiB 8-way instruction cache whose first touch of each code line stalls
  the context for the data-side L2 or memory latency (assumed equal for code).

## Pairing (V pipe)

- V-eligible classes (`pairing.v_eligible_classes`, from R02 Table 3-1 p.34): scalar ALU and
  read-modify-write, scalar load/store, branch, mask ops, vector stores, packstores, prefetches.
  Vector arithmetic, vector loads, gathers, scatters, x87 and fences are U-only. Two vector
  arithmetic instructions never pair (S6-03 pair.vector_vector).
- A pair must have no register, address, mask or flag dependency between its members, except
  `cmp/jcc` and `test/jcc` (R02 p.56). `dec/jnz` and `sub/jnz` are not paired (not documented;
  native request candidate).
- Two `lzcnt` never issue together; two `popcnt` or two `tzcnt` do, and each of the three pairs with an add behind it
  (S18-277, one Xeon Phi 7120A, one thread). An `lzcnt` behind another instruction: R02 p.34, not measured.
- A `nop` takes no partner on either side (S6-03 agi.gap1-4; S12-31 one_15: fifteen
  single-byte NOPs cost one issue each); an unconditional `jmp` does not issue in the V slot
  (S8-01 C10 fixed row: cmp/je, add, jmp are three issue events). Conditional branches do pair as
  `cmp/jcc`.
- An x87 instruction issues alone (`pairing.x87_pairs_with_scalar` false): S12-31 measured
  `fmull; add; cmp; faddp; jg` at five issues per iteration and `fmull; faddp; add; cmp; jg` at
  four (44.8 ns per 27-product row, one issue per iteration); the compare must be the first of
  its pair (an independent instruction before it takes it as partner, mov_adj_0). Whether other
  scalar instructions pair with x87 is not measured (calibration-plan x87-pairing).
- A load and a store can issue together (`pairing.load_store_pair`, derived from spill_reload.rt
  at four threads: 1.07 cycles per store plus reload); the L1 port limit counts loads.
- Encoding rules (R02 p.56: at most 8 bytes, not displacement and immediate together, no
  MVEX/VEX form with a 32-bit displacement) apply when a record carries `encoding` hints;
  otherwise the record is assumed pairable and the assumption is recorded.
- The instruction after a branch is not paired with it (model assumption).

## Latencies and resources

- A register result is ready `latency` cycles after issue; a dependent instruction may issue in
  that cycle. Classes: scalar ALU 1, mask 1 (assumed), vector arithmetic 4, long vector
  (permute/swizzle/vrcp23ps) 6, pd->dq and ps<->pd conversions 7, scalar imul 9 on the 7120
  (measured; R02 p.56 documents 10, which `knc-common` keeps),
  x87 add/mul 3, x87 div 38 (occupancy 38), x87 mul occupancy 2, x87 move/compare 3 (assumed).
  A swizzled register source raises a vector arithmetic instruction to the long latency
  (S6-03 swizzle rows).
- Integer multiplies do not overlap. A scalar `imul` (register or memory source, 32 or 64 bits)
  holds the core's multiplier, which is the x87 unit's (R02 p.56), for `occupancy.scalar_imul`
  cycles: the card gave 9.06 to 9.08 timer ticks per multiply for one dependent chain and the same
  for eight independent chains (S12-21 phase 1: 64 multiplies per pass, one thread, siblings
  idle). x87 multiplies, divides and square roots wait for the same unit. Three things were not
  measured and are stated as assumptions in every run that multiplies: the multiplying thread
  issues nothing else until the multiply has left the unit (`imul.stalls_context`, with the
  opposite as the alternative: the one-thread measurement fits both to within its clock
  uncertainty), the other threads of the core keep issuing, and the multiplies of all threads of
  a core take turns at the one unit. The 8- and 16-bit forms and the one-operand forms (`mul`,
  `imul` into rdx:rax, which the twin refuses) were not measured. Card request 14 in the
  calibration plan decides the three assumptions.
- Loads: result ready after the level latency: L1 scalar 3 (measured), L1 plain vector 5
  (derived from the spill/reload chain; R08 documents 3; overlay with 12 provided), merge or
  converting vector forms the same 5 (the masked and converting chains measure the same 12 as
  the plain spill/reload chain), L2 24, memory 357 (one thread, idle); beyond L1 the difference
  between the form's L1 latency and the scalar L1 latency is added. x87 loads deliver at the
  scalar load latency.
- A vector arithmetic instruction with a memory source ("folded load") pays no extra latency on
  an L1 hit (S6-03 C9) and stalls like a load otherwise.
- Stores and loads: a load may have to wait `store.load_after_store_interlock_cycles` (4,
  derived from spill_reload.rt at two and four threads and the C9 memory chains at one thread)
  after a store of its context. Which loads wait is `store.load_after_store_interlock_scope`
  (0.5.0), by kind of store: after an ordinary store from a vector register (`vmovaps` and the
  like, pack-stores) every load of the context waits, whatever line it reads (C9 chains on
  neighbouring lines: 8.56 and 8.30 ticks per update against 8.0 with the rule and 7.0 and 6.5
  when only the stored line waits); after a scalar, x87 or no-read store only a load of a line
  that store wrote (five one-core rows of the bandwidth probe, whose worker loop spills scalars
  beside its loads: +0.9%, -0.1%, -8.1%, +0.7% and -0.2% with the rule; the last three are
  -17.4%, -5.9% and -3.1% when every load waits). `any` (every load after every store, the rule
  up to 0.4.0) and `same_line` are the alternatives. A load of
  a line stored recently gets the stored data `latency.store_to_load_same_line` (7) cycles after
  the store plus the load latency, without blocking issue. Open: spill_reload.rt at one thread
  is 5.09 (one cycle more), the two-thread C9 chains measure 12.0/11.0 against 8 modeled, and no
  instruction-level row separates x87 stores, no-read stores or a scalar load after a vector
  store.
- Address-generation interlock: a register written at cycle t can be used as an address from
  t + 3 (R01 p.19, R17 slide 13; S6-03 agi.gap0).
- L1 data port: `l1.accesses_per_cycle` (1, R17 slide 13; alternative 2) loads+stores per cycle.
- Gathers and scatters complete one cache line per execution (R05 section V.D): the lanes that
  share the line of the lowest pending lane are done and the others stay in the mask, so the
  `jknzd` loop the compiler emits re-executes the instruction once per line. Each execution
  occupies the gather unit `occupancy.gather_cycles_per_line` (7) cycles; its data is ready
  after `latency.gather_first_line` (11, derived from gather_all.lat minus the index operation)
  and a re-execution waits for it because the lanes merge into the destination, which gives the
  measured 175 cycles for sixteen lines (16 x 11, gather_scattered.rt). The completion mask is
  readable after `latency.gather_mask_cycles` (2). `numerical_policy.gather_completion` `all`
  restores one-shot completion for hand-written kernels. Scatters occupy the same unit for
  `occupancy.scatter_cycles_per_line_by_contexts` cycles per line: 11.2 at one context (measured
  in window 11) and about 8 at two and four (7.35 and 7.96, fitted to the two catalog rows they
  are checked against, so not held-out evidence).
- Software hints (R01 p.164): `vprefetch0`, `vprefetche0`, `vprefetchnta` and `vprefetchenta`
  fill the first level and cost only their issue slot; `vprefetch1`, `vprefetch2` and their
  exclusive forms fill the second level and issue at most one per
  `occupancy.vprefetch_l2_core_cycles` (2) core cycles (S8-01 C2 measured 2.25). Up to 0.4.0 the
  non-temporal hints were classed as second-level hints.
- No-read stores, globally ordered (`vmovnraps`, `vmovnrapd`): stall their context
  `store.nr_stall_cycles_resident` (27) cycles when the line is in L1 or L2 and
  `store.nr_stall_cycles_memory` (157) otherwise, and occupy a shared store path for
  `store.nr_occupancy_core_cycles` (9) (S6-03 store_stream rows). Non-globally-ordered
  (`vmovnrngoaps`, `vmovnrngoapd`): the thread is not held; the core completes one such line
  per `store.ngo_occupancy_core_cycles` (12.43, S8-01 C1: 12.43 ticks per line at one thread,
  12.5 per core at four), measured on arrays larger than the L2 and assumed for resident lines.
  Up to 0.4.0 both forms were charged the ordered form's stall, which made a streaming write
  about ten times slow. A non-resident line written by a no-read store is left in L2 (assumed).
- `fsqrt` (70), `idiv`/`div` (46) and `fldcw/fnstcw/fnstsw` (7) carry labelled priors from the
  published Pentium (P5) instruction timings in `knc-common` (status assumed; the P5 figures that
  could be checked on the card agree: FDIV 39, IMUL 10); the calibration plan stages the
  microbenchmarks that replace them. Fences and locked read-modify-write instructions (`lock
  add/sub/and/or/xor/inc/dec/xadd/cmpxchg/xchg`) need `latency.fence`, unknown in every bundled
  profile: a region using them stops with `missing_parameter`.
- Calls and returns (0.3.0). A `call` to a label in the region pushes the return address and
  continues there; `ret` pops it and continues at the return site (or ends the stream at the
  entry sentinel when the kernel's `entry` is `function`). A call to a callee outside the region
  needs a costed stub in the kernel's `calls`: the context stalls for the declared cycles (plus
  `cycles_per_byte` for mem* models), the callee's own cache and resource use is not modeled,
  and a result with stub calls is never a calibrated forecast. A direct call is never
  mispredicted; a `ret` is predicted when it returns where it returned last time (assumed).

## x87

The x87 stack is modeled exactly: eight physical registers with TOP, push/pop, `fxch`, the
control word's rounding and precision control, extended-precision arithmetic with one rounding,
`fld/fst` of binary32/64/80 and integers, `fistp/fisttp`, `fsqrt`, `fcom*` condition codes and
`fnstsw`. GAS AT&T operand conventions are followed (`fsub %st(1),%st` = st0-st1;
`fsubrp %st,%st(1)` = st1-st0; `fsubrl m` = m-st0), checked against GCC-KNC output
(`fixtures/gcc/x87test.s`). The functional trace gives the timing engine the physical registers
each instruction reads and writes, so x87 chains are scoreboarded like vector chains; a static
trace falls back to serializing x87 instructions. x87 instructions issue on U only and alone.
An x87 instruction with a memory operand holds its context until its result is complete
(`x87.mem_operand_serializes`, derived from the S12-31 loop-body orders): `fldl m` delivers
after `latency.x87_load` (3) and `fmull m` after `latency.x87_mem_operand_load` (1) plus the
multiply (3); only the sum of the two latencies is measured (7 cycles per `fldl; fmull` pair).
`fxam`, `ftst`, `frndint` are exact; `fsqrt` is correctly rounded in the control word's precision.

## Memory

- Demand load misses stall the issuing context until the data arrives; other contexts continue
  (R08; R02 ch.4). Store misses stall too on this card (S6-03 l2.store_normal 23.4 per store;
  `l1.store_miss_stalls_context`, with R08's opposite statement as the alternative). That
  measurement is of lines in the second-level cache. For a line that comes from memory the twin
  applies the same rule, so a store in random order over a large footprint costs the whole
  memory latency; this extension was not measured, and a run in which it happens says so in its
  assumptions (card request 15; stores in address order are measured, S6-03
  `memory.store_normal`, because the hardware prefetcher has the line in the second level).
- Software prefetches are nonblocking (R27 pp.641-656): they install the line with an arrival
  time; a later demand access to a line in flight waits for the arrival instead of missing again.
  That holds for an instruction with a memory operand as for a plain load, and both wait for a
  first-level TLB miss (0.5.1: up to 0.5.0 a memory operand at one-core scale took the cost of
  a hit in both cases).
- Requests a core can hold (0.5.0; S15-68 pool probe and one-core streams, R08, R02 p.68):
  - first-level fills: `l1.outstanding_demand_misses_per_core` (8, measured: bursts of
   first-level hints finish eight lines per fill time and none is dropped). Demand misses and
   first-level hints use them; a ninth waits. Gathers missing on more lines than that are
   charged all misses in parallel (optimistic).
  - lines on their way from outside the core: `l2.outstanding_read_requests_per_core` (24,
   measured: a hinted stream holds 23.0 lines in flight on an idle card and 24.1 to 24.3 beside
   59 streaming cores). Second-level hints and hardware prefetches wait for room in it; demand
   misses are counted but never wait for it. Requests accepted beyond the lines in flight
   (about 38, R01 p.19) are not modeled.
  - the hardware prefetcher's share of that window: `l2.hw_prefetch_outstanding_per_core` (18,
   derived from the streams without hints: 18.3 lines in flight with four threads).
  Up to 0.4.0 every fill, second-level hints included, used the eight first-level slots, which
  held a hinted stream to a third of its measured rate.
- Scenarios: `fixed_level` (every access at one level), `classified` (address ranges), and
  `line_tracking` (set-associative true-LRU L1 32 KB/8-way and inclusive L2 512 KB/8-way, cold
  lines at `cold_level`, optional warm ranges; a warm line that does not fit its set, eight lines
  to a set, starts one level down or in memory, is counted in `memory.warm_lines` and named in
  the assumptions; sets are indexed with the kernel's addresses, which is exact inside a 2 MiB
  page and not known behind 4 KiB pages, where the card's second-level set also depends on the
  physical page). Sub-models under `line_tracking`, each `auto`
  (on when the profile has its parameters: the default since 0.3.0), `modeled` or `off`:
  - `tlb: modeled`: fully associative first-level DTLB with 64 entries for 4 KiB pages
   (`tlb.l1_entries_4k`, measured C4) or 8 entries for 2 MiB pages (`tlb.l1_entries_2m`, R01
   p.22; `scenario.memory.page_bytes` selects the page size) and `tlb.l1_miss_penalty_cycles`
   (29, measured C4 and R06 Table II) on an access served from L1 or L2. A fill from memory
   costs `latency.memory` with or without a first-level miss (measured: 289 ns on 4 KiB and
   292 ns on 2 MiB pages for the same chain). Warm ranges also warm the TLB; the second-level
   TLB and page walks are not modeled.
  - `hardware_prefetcher: modeled`: a streaming L2 prefetcher with `l2.hw_prefetch_streams` (16,
   R01 p.19) streams, each inside one 4 KiB page (a page can hold several streams), with
   strides of at most `l2.hw_prefetch_max_stride_lines` (2, R08), up to
   `l2.hw_prefetch_depth_lines` (16, derived from memory.load_rt) lines ahead of the demand
   position within the page into L2. A new stream asks for its next line at once. It is
   trained by demand accesses that miss the L1, loads and stores alike (R01 TUNE_PREFQ RFO
   bit), not by first-level hits: up to 0.4.0 it trained on every access and kept one stream
   per page, which ranked hint recipes the wrong way.
  - `memory_service: modeled`: the hardware prefetcher holds at most
   `l2.hw_prefetch_outstanding_per_core` lines in flight for the core, shared in turn by its
   streams (`unlimited` removes the limit). Demand misses and software hints are never spaced.
   The fixed interval of 20 cycles per line that every fill paid up to 0.4.0 is gone.
  The sub-models are explicit memory events with finite resources and measured limits; at core
  scale there is no ring or memory-controller simulation (`--scale unit|ring` adds them,
  `multicore-design.md`). Results that use them are `unvalidated_scenario_estimate` unless the
  kernel's declared shape is validated.
- Pseudo-LRU, coherence traffic and the instruction cache are not modeled at core scale; the
  growth of the fill time under load exists only at unit and ring scale.

## Branches

- Correctly predicted branches cost their issue slot (`latency.branch_taken_bubble` 0,
  consistent with S8-01 C9 and C10 fixed at one thread). Mispredicted branches (per scenario:
  none, all, direction change, listed ids) delay the context's next issue by
  `latency.branch_mispredict_penalty` cycles beyond the normal spacing (5, measured per branch
  in the C10 pseudorandom test; `all_mispredicted` reproduces that row).

## Functional semantics

Exact for the operations listed as functional in `capabilities`: scalar integer ALU with
flags in 8/16/32/64 bits, `popcnt`, `lzcnt` and `tzcnt`, conditional branches and setcc, mask ops, int32 vector ops and int64
logic, the carry, borrow and sign-setting forms (`vpadcd`, `vpaddsetcd`, `vpsbbd`, `vpsbbrd`, `vpsubsetbd`,
`vpsubrsetbd`, `vpaddsetsd`, `vaddsetsps`), `vpmadd233d` and `vfmadd233ps`, f32/f64 add/sub/subr/mul/max/min/FMA with one rounding in the requested mode and FTZ/DAZ
policy, compares to masks, blends, conversions (dq<->ps, pd->dq, ps<->pd, round, with the
fraction-bits field; rules below), register
swizzles, broadcasts, up/down conversions (float16/uint8/sint8/uint16/sint16), masked loads
and stores (merge semantics: IMCI has no zeroing masks), vloadunpack/vpackstore halves (the lanes
the mask selects lie side by side in memory, divided at the 64-byte boundary), dword/qword gather and scatter with completion masks, `vpermd`,
`vpermf32x4`, `vgetexpps/pd`, `vgetmantps/pd` (intervals and sign control), `vscaleps`, `vgmaxps/pd`,
`vgminps/pd` (R27 FpMax/FpMin: NaN yields the other operand), the full `vpcmpd`/`vpcmpud` predicate
family, `vpblendmd/q`, `vfixupnanps/pd`, `stmxcsr`, and the x87 stack including `fcoms/fcoml/fcomps/fcompl`
(0.3.1, for PhiWeather's WRF loops). MXCSR is modeled: rounding mode, FTZ and DAZ from the numerical
policy, all exceptions masked, and the sticky flags (invalid, denormal, zero-divide, overflow,
underflow, inexact) that each vector FP instruction's active lanes raise unless it carries `{sae}`;
`stmxcsr` stores it, and the divide/sqrt sequences GCC-KNC emits read its rounding bits from there.
`vrcp23ps` and `vrsqrt23ps` are APPROXIMATE: the hardware guarantees 0.912 and 0.775 ulp (R27
pp.577, 588), not a bit pattern, so the twin substitutes the correctly rounded value with the
manual's special-value and flag behaviour and marks every result that depends on them
(`functional_exactness`, `approximate_instructions`); the calibration plan captures the hardware
tables that make them exact. Python floats are never used as the IMCI implementation; see
`fp.py`. NaN propagation follows the x86 first-operand rule (assumed); default NaN is the x86
real indefinite. `vexp223ps` is APPROXIMATE in the same way (0.99 ulp, R27 p.190). The timing-only instruction `vlog2ps` makes `functional` fail with
`unsupported` and are only usable in static traces; `vmaxps/vminps/vmaxpd/vminpd` are not IMCI
instructions and are rejected.

### Conversions and memory-operand forms

What each rule rests on. "Card" is the project's conversion probe S5-02 on a Xeon Phi 7120P.

| rule | rests on |
|---|---|
| float to int: NaN gives 0; a value out of range, or an infinity, gives the nearest representable value (0 for negative input to the unsigned forms) | card (immediate 3), R27 pp.161-176. Tables 6.6 and 6.8 print INT_MIN for -inf in the unsigned forms; the text and the card say 0 |
| float to int rounds by immediate bits 1:0, whatever MXCSR says | card, R27 p.63 |
| `vcvtfxpntpd2dq`, `vcvtfxpntpd2udq`, `vcvtpd2ps`: the mask covers lanes 0 to 7, lanes 8 to 15 become zero | card for `vcvtfxpntpd2dq` and `vcvtpd2ps`, R27 pp.162, 166, 181 (documented) |
| int to float rounds by MXCSR.RC | card, R27 pp.157-158, 177-178 |
| int to float: `{rn}` to `{rz}` on a register source wins over MXCSR; immediate bits 1:0 are ignored | manual only (pp.63, 157) |
| immediate bits 6:4 give 0, 4, 5, 8, 16, 24, 31 or 32 fraction bits; bit 7 is refused (#UD) | manual only |
| immediate bit 2 is refused | card: illegal instruction (`vcvtfxpntps2dq`) |
| which broadcast, conversion and swizzle an instruction takes (`isa.FORMS`) | R27 Tables 2.4 to 2.13, 4.2 and each instruction's table; the K1OM assembler gives the same lists but for the next row |
| `{sint8}` (code 101) on `vfmadd231ps` and `vmulps` reads each byte as byte / 255, not as a signed number | card (S18-203, one Xeon Phi 7120A). Not tested: a write mask, the 7120P. R27 Table 2.4 (p.30) reserves the code, Table 3.3 (p.49) lists it as signed |
| `{sint8}` on any other float32 arithmetic is refused | not tested; the assembler emits it, the disassembler prints it as `(bad)` |
| carry, borrow, sign and 233 forms; `vrndfxpntpd` | values: manual only. Cost: assumed equal to the other vector arithmetic |

The twin refuses conversions on gathers, scatters and no-read stores, which the hardware has, because it does
not model them. Conversions do not yet raise the MXCSR flags the card raises (invalid, inexact, denormal).

## What this is not

Not a system emulator: no operating system, system calls, files, signals, MPI or shared-memory
processes; no indirect jumps or calls (jump tables, function pointers: reported as unsupported);
no whole-program runs (about 20,000 simulated instructions per second). Callees outside the
region are costed stubs, not executed code. Contexts that communicate through memory are
rejected by the sequential functional model. No frequency or thermal effects (a card state with
Turbo is a clock and a latency overlay, `multicore-design.md`). At core scale there is no
coherence traffic and no growth of the fill time under load; unit and ring scale simulate the
ring, the tag directories and the memory channels. Pair and card scales are formulas, not
simulations (`analytic-scales.md`). The binary adapter reads K1OM ELF files and listings
made by `objdump`; it is not a loader (data symbols are copied, the stack and arguments come
from the kernel's init).
