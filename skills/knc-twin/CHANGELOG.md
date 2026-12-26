# knc-twin changelog

Every change to this working copy is recorded here, newest version first. Each engine fix names
the test that failed before it and passes after it.

## 0.5.5 (2026-12-26)

Engine version 0.5.4 -> 0.5.5. Packing stores and unpacking loads put masked lanes in the wrong places, and three
instructions were missing. Both were found by the project while tuning its own kernels.

### The issue

`vpackstorelps` and `vpackstorehps` together store the lanes a mask selects to any address: "l" writes the part before the next
64-byte line, "h" the part after it. Take a register with the values a0 to a15 and the mask 0x5555, which selects the eight even
lanes. A dot is memory that is not written.

```text
start on a 64-byte line
  0.5.4     a0 .  a2 .  a4 .  a6 .  a8 .  a10 .  a12 .  a14 .
  hardware  a0 a2 a4 a6 a8 a10 a12 a14 .  .  .  .  .  .  .  .

start 16 bytes before a line   written by "l"   |  written by "h"
  0.5.4                        a0 .  a2 .       |  a4 .  a6 .  a8 .  a10 .  a12 .  a14 .
  hardware                     a0 a2 a4 a6      |  a8 a10 a12 a14 .  .  .  .  .  .  .  .
```

The twin stored lane i at place i and left holes. The hardware packs: the selected lanes lie side by side, and where the line
ends between them depends on how many are selected. The loads had the same fault the other way round: with that mask,
`vloadunpacklps` and `vloadunpackhps` read the elements 0, 2, 4, ... of memory where the hardware reads 0, 1, 2, ...

**Who was affected.** Kernels that use one of these sixteen instructions under a mask with a gap below a selected lane: packing
(compress), unpacking (expand), the store or load of one higher lane. For them a correct program could be reported as
`functional_mismatch`, and a wrong one that relied on the holes as `ok`. The cache lines of the access could be wrong too, and
with them cycles and bounds. **Not affected:** these instructions without a mask, or with a mask of the lowest n lanes, as in a
loop tail; and every kernel without them.

### Why we hold the new behaviour to be right

Two grounds that do not depend on each other: Intel's manual, and a run on a card.

**The manual** is the *Intel Xeon Phi Coprocessor Instruction Set Architecture Reference Manual*, Intel, reference number
327364-001, September 7, 2012 ("R27"). In our words:

| instructions | pages | what it says |
|---|---|---|
| `vpackstoreh` d, pd, ps, q; `vpackstorel` d, pd, ps, q | 405-416; 417-428 | the lanes with their mask bit set form a row in memory without holes, lowest lane first; "l" writes what lies before the first 64-byte line boundary after the start, "h" the rest |
| `vloadunpackh` d, pd, ps, q; `vloadunpackl` d, pd, ps, q | 349-360; 361-372 | the same row, read into the selected lanes |
| both | for example 369, 413 | an address that is not a multiple of the element's size in memory faults |
| `lzcnt`, `popcnt`, `tzcnt` | 630-631, 632-633, 637-638 | result and flags; register source only, 32 or 64 bits |

**The card** was one Xeon Phi 7120A, one thread. The probe compares each instruction with a second model written from the
manual's text:

- 26 forms: 13 stores and 13 loads, that is ps, pd, d and q with every memory conversion;
- 16 masks: none, all, single lanes, alternate lanes, halves and six random ones;
- every start offset in a line that the element's size allows;
- the low half alone, the high half alone, and both together.

That makes 44,544 comparisons, and **none differed**. The 18 forms with elements of more than one byte were also given an odd address: all faulted, in
both halves. The probe can see the old fault: run on a PC with the holes of 0.5.4 in place of the instructions, it reports
differences. Source, build line and output are in `tests/calibration/s18-277-packing/`, so anybody with a card can repeat it.

**The three bit counts.** Results and flags follow the manual, and an earlier probe on a Xeon Phi 7120P agreed (S15-06). The
manual gives no cost. The same run on the 7120A timed them, in ticks per instruction in loops of 64 (the loop itself adds 0.03):

| | each waits for the one before | independent | alternating with an independent `add` |
|---|---:|---:|---:|
| `add`, for comparison | 2.03 | 1.03 | |
| `popcnt`, `tzcnt` | 2.03 | 1.03 | 1.03 |
| `lzcnt` | 2.03 | **2.03** | 1.03 |

So each costs what an add costs, but two `lzcnt` never issue in the same cycle. 32 and 64 bits gave the same figures.

**Still assumed.** One thread issues every second cycle at most. The run therefore shows a latency of two cycles or less, not
which; and it cannot show a unit that stays busy for a second cycle, so the cost with two or more threads per core is assumed.
In the timed pairs the `lzcnt` came first. That it can also issue as the second of a pair rests on a published table (R. Rahman,
*Intel Xeon Phi Coprocessor Architecture and Tools*, Apress 2013, Table 3-1, p.34) and was not measured. Every run that uses a
bit count prints this. The packing rule was run on the 7120A only.

### What changed

| id | what | rests on | test class |
|---|---|---|---|
| K51 | `vpackstorel*`, `vpackstoreh*`, `vloadunpackl*` and `vloadunpackh*` place the selected lanes side by side, for ps, pd, d, q and every conversion. The address, the bytes and the cache lines of the access follow. An address that is not a multiple of the element's size in memory is now an error, because it faults on the hardware. | manual; card (S18-277, one Xeon Phi 7120A) | `Packing` |
| K52 | New: `popcnt`, `lzcnt` and `tzcnt`, 32 and 64 bits, register source. Two `lzcnt` never issue together, in the schedule and in the lower bound. The binary adapter refuses the x86 bytes of the three, which are not these instructions on KNC. | manual; results and flags also card (S15-06, one Xeon Phi 7120P); cost: card (S18-277, one Xeon Phi 7120A, one thread) | `BitCounts` |

- Tests: `tests/test_v055_packing.py`, 8 new ones, 526 in all. The packing tests have their own model of the instructions, all
  forms, 16 masks and 64 start offsets. Seven of the eight fail on 0.5.4; the eighth pins that no mask means every lane.
- New in the distribution: the probe and its output, `tests/calibration/s18-277-packing/`.
- **Results to repeat:** those of the affected kernels above, `functional` verdicts first, then cycles and bounds. A kernel that now
  stops at an unaligned address would fault on the card as well. Kernels with a bit count were refused before and now run.

### Changes that widen the error range

None. No prediction that is compared with the card moved: 7,180 recorded one-core values (seven rows need local captures and
were not replayed), the 140 several-core rows and the six check rows are those of 0.5.4 to the last digit. The several-core
rows ran before the `lzcnt` rule was added; none of them has an `lzcnt`.

### Not covered

`tzcnti`, the form with a start index, is still refused.

## 0.5.4 (2026-12-23)

Engine version 0.5.3 -> 0.5.4: wrong values of conversions, memory operands that no instruction can have, and
twelve instructions that were missing or timing only. Found by a user's bug list. "Card" is the project's probe
S5-02 on a Xeon Phi 7120P; "manual" is Intel's instruction set reference (327364-001, "R27"). The tests are in
`tests/test_v054_conversions.py`.

| id | what | rests on | test class |
|---|---|---|---|
| K43 | Float to int gave the x86 value 0x80000000 for NaN and everything out of range. Now NaN gives 0, and a value out of range the nearest representable one (0 for negative input to the unsigned forms). | card; R27 pp.161-176 | `FloatToInt` |
| K44 | `vcvtfxpntpd2dq`, `vcvtfxpntpd2udq` and `vcvtpd2ps` under a mask kept lanes 8 to 15. They are always zero; the mask covers lanes 0 to 7. The notes said "assumed"; it is documented. | card, but `vcvtfxpntpd2udq`: manual; R27 pp.162, 166, 181 | `UpperHalf` |
| K45 | `vcvtfxpntdq2ps` and `vcvtfxpntudq2ps` rounded by immediate bits 1:0. They round by MXCSR.RC, or by the static mode of a register source. `prepare-native` wrote that mode where the assembler refuses it. | MXCSR: card; static mode: manual, pp.63, 157, 177 | `IntToFloatRounding` |
| K46 | `{sint8}` on float32 arithmetic was read as a signed byte. On `vfmadd231ps` and `vmulps` the card reads byte / 255, and so does the twin now. Other float32 arithmetic with it is refused. The manual contradicts itself: Table 2.4 reserves the code, Table 3.3 lists it as signed. | card (S18-203, one Xeon Phi 7120A); not tested: write masks, other instructions, the 7120P | `MemoryForms` |
| K47 | A broadcast that does not fit the element size (`{1to8}` on float32) was computed. Each instruction now has its own list of broadcasts, conversions and swizzles (`isa.FORMS`), and anything else is an error. | manual, Tables 2.4 to 2.13; the assembler gives the same lists | `MemoryForms` |
| K48 | Immediate bits 6:4, the fraction bits of the fixed-point side, are computed; bit 7 (#UD) and bits 3:2 are refused. | manual, pp.157, 170, 584; bit 2: card | `BinaryPoint` |
| K49 | New: `vpadcd`, `vpaddsetcd`, `vpsbbd`, `vpsbbrd`, `vpsubsetbd`, `vpsubrsetbd`, `vpaddsetsd`, `vaddsetsps`, `vrndfxpntpd`, `vpmadd233d`, `vfmadd233ps`. Their cost is assumed equal to the other vector arithmetic. | manual; cost not measured | `Carry`, `SetSign`, `ScaleAndBias`, `BinaryPoint` |
| K50 | `vexp223ps` has a value: approximate, marked like that of `vrcp23ps`. | manual, pp.190-192 | `Exp2` |

The search for the same faults elsewhere found these, fixed under K47 and K48 (manual): `vbroadcastss`, `vpbroadcastd`,
`vbroadcastf32x4` and `vbroadcasti32x4` ignored a conversion; gathers, scatters and no-read stores ignored one (now refused:
not modelled); `vcvtps2pd` read 64 bytes of memory instead of 32 and took `{1to8}` for a double; `vfixupnanpd`
swizzled its table as 32-bit elements; `vrndfxpntps` did not quiet a NaN and returned a denormal under DAZ; a modifier on an
operand that cannot carry it was dropped without a word. The x87 integer stores keep the value 0x80000000: x87 does that.

**What moves.** Values of the instructions above, and inputs that were accepted and are now errors. Most kernels
refused now could not be assembled or would fault on the hardware. The exceptions: conversions on gathers, scatters and
no-read stores, which the hardware has, and `{sint8}` on float32 arithmetic other than `vfmadd231ps` and `vmulps`, which is not tested.

### Changes that widen the error range

None. No prediction that is compared with the card moved: 10,186 recorded values of the one-core runs (seven rows need local
captures and were not replayed), the 140 several-core rows and the six check rows are those of 0.5.3 to the last digit.

### Not covered

Conversions do not raise the MXCSR flags the card raises, and the alignment of a broadcast or converted memory
operand is checked for `vcvtps2pd` only.

## 0.5.3 (2026-12-23)

Engine version 0.5.2 -> 0.5.3: one defect of the several-core engine is fixed, a hang. Found by the project on a
whole-card run of an inference kernel.

| id | what | test |
|---|---|---|
| K42 | A run on several cores could hang: it stopped at its cycle budget (`budget_exhausted`, `pending_events` 0). When several cores read one line at staggered times, a read could join a read that was still queued at the directory. That kept the line busy, so the queued read was never served and each waited for the other. A read now joins only a fill that is being served. | `tests/test_multicore_protocol.py`, `test_staggered_reads_of_one_line_all_complete` |

**What moves.** The hang could also catch only prefetches, or only cores that repeat a detailed core's
requests. Such a run completed, with part of its traffic missing. Repeat a run on several cores made with
0.5.2 or earlier in which several cores read the same lines.

### Changes that widen the error range

Three of the six check rows, which simulate every core in detail, had met the hang. Their errors against the
card, before and after the fix:

| check row | what it runs | 0.5.2 | 0.5.3 | label |
|---|---|---|---|---|
| `B.rhalf@60` | 30 cores reading their own blocks | +11.2% | +14.3% | **WIDER**, by 3.1 points |
| `B.conc4@32` | 32 cores reading 4 channels | +2.70% | +2.71% | **WIDER**, by less than 0.01 point |
| `B.wblock@30` | 30 cores storing to their blocks | +24.0% | +24.0% | same error; the mean fill time and a line count move |

The smaller error of `B.rhalf@60` in 0.5.2 came from the missing traffic. The new figure is 0.7 points from the
supported mode (+15.0%); the old one was 3.8 points from it.

### What does not change

- None of the 140 several-core rows moves: every figure, error, scope and tolerance is that of 0.5.2.
- The other three check rows do not move.
- One-core results do not move: that code is unchanged.

## 0.5.2 (2026-12-23)

Engine version 0.5.1 -> 0.5.2: a security release, with one fix of a wrong result (K41). The repository and its whole history were
screened for the faults that code written with coding agents tends to have. No credential, private
path, address or hidden character was found, and no use of `eval`, `pickle`, a shell or a network
library. Five faults were found in how the twin handles an input file from somebody else, and each
is fixed. The tests are `tests/test_v052_security.py` (13 tests; 12 fail on 0.5.1, the other pins
that ordinary names still pass).

**No predicted time moved**: both records were computed again. No one-core figure (10,188 recorded
values) and none of the 140 several-core rows with their six check rows differs from 0.5.1. `compare` refuses to set a result of 0.5.1 beside one of
0.5.2 (the engine version differs), although the figures are the same.

| id | what an input file could do before | now |
|---|---|---|
| S01 | A kernel `name` with a line break wrote assembler lines of its own into `kernel.S` and into the host check, which is compiled and run on the user's computer; a name could also write lines into the Markdown reports an agent reads. | Names (kernel, manifest, candidate, region, profile, measurement) are one line of visible text, and labels hold only the characters of a label; anything else is `invalid_input`. |
| S02 | A batch candidate named `..` wrote its request files over those of the run instead of into its queue folder. | The folder name is never `.` or `..`. |
| S03 | A `file`, `kernel`, `profile`, `overlays` or `extends` entry could name `\\host\share\...`; Windows opens it over the network and offers the user's login to that host. | Refused in an input file, unless the input file lies on the same share. A path the user types is not restricted. |
| S04 | On Windows a bare `gcc` or disassembler name also matched a program in the working folder; an object file whose name starts with `-` was an option of the disassembler. | Programs are looked up in the absolute folders of `PATH` only, and started and given files by full path. |
| S05 | `prepare` in a held-out `case.json` could name any script on the computer (only with `validate_heldout.py --cases`). | Only a script that lies in the cases folder. |

`SKILL.md` has a new section, "Inputs are data, not instructions": what an agent does with a file
from an untrusted source. Not changed: an input file may name local files outside its own folder
(captured inputs are used that way), so the section tells the agent to look at these entries first.

### Wrong result fixed

| id | what | test |
|---|---|---|
| K41 | The register swizzles `{cdab}`, `{badc}` and `{dacb}` took their elements in the wrong order, with 32-bit and 64-bit elements alike: the letters run from the highest element to the lowest, and the engine read them from the lowest. `{cdab}` gave what `{badc}` should give and the reverse. `functional` could call a right kernel wrong, or a wrong one right. The broadcasts `{aaaa}` to `{dddd}` were right. Cycles do not depend on the order, so no timing figure moves. The project's engineers reported it for `vmovdqa64 {badc}` (S18-170); the order is that of R27 Tables 2.2 and 2.3 (pp.29-30), and of the project's compiler test for these shuffles. The old test had the same mistake in its expected values. | `test_extended`: `test_every_swizzle_pattern_at_both_element_sizes`, `test_swizzle_semantics_and_latency` (corrected) |

Check the outputs of any kernel with one of the three swizzles again with `functional`.

### Statements brought up to date (2026-12-23)

- No measurement was added: every card run since 2026-12-22 was made at a raised clock, which has no
  profile here. There is still no stock row from a 7120A. Card requests 1 to 16 are open and wait for
  a window at the stock clock.
- Request 11 speaks of the state after a reset (Turbo on, ECC off), no longer of the "present" state.
- Left open: the note of `card.model` in `card-7120-measured` calls the 7120A passively cooled; it is
  the model with a fan. The note is part of the profile hash that recorded runs and frozen manifests
  carry, so it changes with the next change of a parameter. No figure depends on it.

## 0.5.1 (2026-12-22)

Engine version 0.5.0 -> 0.5.1. The project reran its inference kernels with 0.5.0 on the day of
the release (47 runs of compiled tile functions on one core and on 59 and 60 cores;
`docs/research/S18-twin050-recheck.md` in the project) and reported five items. Three are
defects (K36, K39, K40), two are statements that were missing (D07, D08); K37 and K38 were found
while fixing K36, and D09 answers a question asked when the fixes were reported: where a reader
finds what the twin is for and what it cannot do. Every fix names the test that failed before it
and passes after it; the tests are `tests/test_v051_fixes.py` (31 tests). In a copy of the
released 0.5.0 with this module added, 25 of them fail; the other six pin what must not change.

**No recorded row moved.** The core profiles are those of 0.5.0 (profile hash of
`card-7120-measured` e69b77c7... as before). The one-core record made with 0.5.1 holds the
figures of the 0.5.0 record on every one of its rows (7,204 values compared, none differs), and
the 140 several-core rows are the same to the last digit: 76 validated, 28 calibration, 36
outside, as before. `ring-7120` is version 0.5.1 (one more condition in a scope, and texts), so
a result at `unit` or `ring` has a new profile hash. `compare` refuses to set a result of 0.5.0
beside one of 0.5.1 (the engine version differs).

**What does move.** A one-core kernel with instructions that compute straight from memory behind
first-level hints (K38): the seventeen one-core kernels of the recheck are 0.0% to 4.9% slower
than at 0.5.0 (one-row tiles 1.8% to 3.5%, the two-thread decode kernels 2.0% to 4.9%,
eight-row and wider tiles 0.1% to 1.7%). Make one-core figures of such kernels again.

### Defects fixed

| id | fix | test (red before, green after) |
|---|---|---|
| K36 | `bounds`: the `memory_concurrency` term stood above the simulation of the same kernel on cold lines behind hints: 79,387 against 43,401 simulated cycles on a one-row kernel of the project, 79,963 against 56,818 on two rows, 58,532 against 26,922 on a Q4_0 row. The term divided every missing line by the eight first-level fill slots, which is how 0.4.0 held lines in flight; the simulator of 0.5.0 also holds 24 lines in the read window and 18 for the prefetcher (K04, K06), and the term was not changed with it. It is now the larger of two counts that take the limits and the start state from the simulator's own memory model: first-level fills of at least the second-level latency over the 8 fill slots, and flights of `latency.memory` over the lines the model can hold on their way (8 fill slots, the 24 of the read window when a hint or the prefetcher can use it, the prefetcher's 18 when they are counted apart: 50 with hints and the prefetcher, 8 with neither). The three bounds are 41,552, 54,580 and 24,780 against 44,469, 58,000 and 27,852 simulated at 0.5.1, the bound is under the simulation on all seventeen one-core kernels of the recheck and on 364 random kernels, and `memory_concurrency` in the result gives the counts. Where only demand misses fetch (no hint, prefetcher off) the term is what it was | `TestBoundNeverAboveSimulationOnColdLines`: `test_no_shape_of_cold_stream_beats_its_bound` (12 shapes, 8 red), `test_the_bound_says_how_many_lines_it_let_fly_at_once`, `test_one_cold_line_costs_one_fill`, `test_a_line_a_no_read_store_wrote_needs_no_fill_from_memory`; unchanged behaviour pinned by `test_the_bound_is_still_exact_where_only_demand_misses_fetch` and `test_the_bound_stays_useful_with_hints` |
| K37 | Found with K36, in the same term. It counted lines that only a costed call touches (a `memcpy` stub over 64 lines: bound 2,856 against 362 simulated) and lines read by an instruction the simulator does not hold for its line (`fldcw`: 45 against 7). It matched a warm range by address where the simulator warms every line the range touches, and it priced a line declared warm at both levels as a second-level line | `test_lines_a_costed_call_touches_are_not_counted`, `test_a_read_the_model_does_not_hold_for_its_line_is_not_counted`, `test_a_warm_range_that_starts_inside_a_line_warms_the_whole_line`, `test_a_line_declared_warm_at_both_levels_is_in_the_first` |
| K38 | Found while testing K36, a defect of the one-core simulator. An instruction with a memory operand (`vaddps zmm1, zmm2, [mem]`) took the cost of a first-level hit when its line was in the first-level cache but still on its way (the fill of a first-level hint, or of another thread's miss), and when its page missed the first-level TLB: 6 cycles instead of 361 behind a `vprefetch0` of a cold line. A plain load waited in both cases, and so did every load at `unit` and `ring`, where the cores have their own retire path; `references/architecture-model.md` stated the rule for every demand access. The memory operand now waits for the line and for the TLB miss, and a hit costs what it did | `TestAReadWaitsForItsLine`: the three `test_a_memory_operand_waits_for_...` tests; `test_a_first_level_hit_costs_what_it_did` pins the hit, and `test_the_bound_holds_for_memory_operands_behind_hints` holds the bound of K36 to the simulator that waits |
| K39 | A run on several cores takes from seconds to several minutes of host time (the longest compared run 17 minutes), and `--max-seconds` was 120 at every scale. A longer run ended `budget_exhausted` with a message such as "multicore wall-time budget exhausted", which named no option, and no document gave the default. `--max-seconds` is now 3600 at `unit` and `ring` when it is not given (120 at the core scales; 0 for no limit; a `batch` candidate gets the default of its own scale). A run that any limit ended has a message that starts `TRUNCATED RUN, NO PREDICTION` and says what set the limit and how to go on, a `truncated` block in `result.json` (`budget`, `limits`, `set_by`, `limit`, `reached`, `to_finish`) and a "Truncated run" section in `summary.md`; a `simulate` result states the limits it ran with (`budgets`). A candidate of a `batch` and a side of a `rollup` that a limit ended carry the same message and block in their row. `BudgetExhausted` carries the name of its limit at all fifteen places that raise it | `TestATruncatedRunSaysSo` (6 tests) |
| K40 | The `stream_read` scope claimed every hinted read kernel inside its other conditions, and its 46 rows are loops that only read. Three decode kernels of the project (16 to 17 instructions for every line from memory, 60 cores, two threads each) were called forecasts within 11% and stood 17% and 25% to 32% below, and 2% to 8% above, the card rates on file. Those rates are from later builds of the kernels and from whole decode runs, so the comparison is not like for like and no miss is established; but the scope had no row for a kernel that computes on what it reads. Every result at `unit` and `ring` now states `observed.instructions_per_line` (instructions the detailed cores issued over the lines they exchanged with memory), and the scope ends at 13 (`requires.max_instructions_per_line`; the compared block walks have 5.8 to 5.9 and the class walks 12.1 to 12.2). The three runs, made again with 0.5.1, are estimates with 16.6, 17.0 and 17.2 instructions a line, and their figures are those of 0.5.0 to the last digit (161.9, 78.7 and 102.8 GB/s). Card request 16 asks for the three kernels measured like for like | `TestAKernelThatComputesIsNotAProbeRow` (5 tests) |

### Statements that were missing

| id | change | test |
|---|---|---|
| D07 | SKILL.md lists what is outside every scope however a run is set up: three or four threads per core (how the project's inference kernels run; they were 4% to 14% from the card either way), a kernel that computes on what it reads on more than one core, a raised core clock (on the day of the recheck the project ran its cards at 1470 to 1642 MHz; no overlay exists and nothing was measured there), and another card than the measured Xeon Phi 7120P, the 7120A included. The engine already called the first and the third an estimate; it cannot know which card a figure is applied to, so that one is a rule for the reader. The same list is in `references/multicore-design.md`, `references/validation.md`, `CAPABILITY_REPORT.md` and the hand-off prompt | `TestWhatIsOutsideEveryScope` (4 tests: two hold the engine to what it did, two read the documents and the card requests) |
| D08 | Stated late, about 0.5.0: one-core figures for cold kernels that 0.4.0 produced are void. 0.4.0 held eight lines in flight per core and spaced fills by a 20-cycle service interval (one core read 1.77 GB/s against 5.3 measured); since 0.5.0 a hinted stream holds up to 24 lines and the prefetcher 18 more (K04, K06). The project's four-thread tile kernels on cold lines show the size by rows per tile: 1 row 80,565 -> 43,401 cycles (-46%), 2 rows 84,793 -> 56,818 (-33%), 4 rows 101,446 -> 84,070 (-17%), 8 rows 151,284 -> 138,721 (-8%), 16 rows 261,810 -> 257,382 (-1.7%), 32 rows 527,823 -> 525,718 (-0.4%); other eight-row and wider tiles moved by 0.4% to 11%. A one-row or two-row cold kernel is memory-bound and a third to a half faster than 0.4.0 said; wide tiles are bound by issue and hardly move. The table, with the 0.5.1 figures beside it, is in `references/validation.md` ("0.5.1: what a recheck on real kernels found") | none (a statement) |
| D09 | `README.md` did not say whom the twin is for and what it cannot do: the uses were in `SKILL.md` and the limits spread over the references. It has two sections now, "Use it for" (ranking compiled variants, finding what binds a loop, bounds, checking results, instruction orders, memory-bound code on many cores inside the scopes, a program-level figure) and "Not for" (replacing the card, running a program, another processor, an overclocked card, another card, unsupported instructions, several-core cases outside the scopes, numerical quality). Both documents name the clocks the twin simulates: the stock clocks of the card, 1.238 GHz with Turbo off and ECC on by default, Turbo on (1.333 GHz) and ECC off through an overlay; an overclocked card has no profile and no measurement | `TestWhatIsOutsideEveryScope.test_the_readme_says_what_the_twin_is_for_and_what_it_cannot_do` |

### Card requests

`LEAD-REQUEST.md` has a sixteenth request: the three decode kernels like for like (the build the
twin's input came from, the tile function alone on cold weights, 60 cores with two threads each,
the rate over the steady part of the run), with the twin's three figures on file before any such
run. Request 13 names the clocks the two cards run at today. `references/calibration-plan.json`
has the item as `card-16-kernel-that-computes`.

### Found and left open

Named in `references/validation.md` ("Recorded in the project's notes and still open"): at
one-core scale an x87 control, locked or scalar divide instruction with a memory operand does not
wait for a missing line; a memory operand under a mask or a conversion costs the plain vector
load at a first-level hit on one core and the merge form on several; a hardware prefetch that
waited for room in the read window is dated back to the moment it was wanted, so the one-core
model can hold more than 24 lines on their way (the bound of K36 allows for it). Seen in the
recheck's runs and not changed: the header of a result made with a card-state overlay
(`state-turbo-on`, `state-ecc-off`) describes the last overlay and so prints "Calibration:
uncalibrated. No calibration block in profile."; the result class of the run is right.

### Documents and records

`SKILL.md` (scopes, what is outside every scope, budgets), `references/bounds.md` (the memory
term), `references/multicore-design.md` (work per line, budgets, card states),
`references/validation.md` (the 0.5.1 section, three open items, request 16),
`references/architecture-model.md`, `references/input-format.md`, `references/calibration.md`,
the hand-off prompt, `CAPABILITY_REPORT.md`, `README.md` and `TEST_RESULTS.md`. `schemas/result.schema.json` describes
`truncated` and `budgets`. Recorded again with 0.5.1: the held-out cases
(`tests/heldout_native`, each `prediction.json` and the characterization run), the 140 card
rows (`references/card-validation.md` and `.json`) and the example runs (`examples/RESULTS.md`).
The suite has 460 tests in 26 modules (429 in 25 at 0.5.0); the run, its counts and its two skips
are in `TEST_RESULTS.md`.

## 0.5.0 (2026-12-22)

One-core figures for cold kernels made with 0.4.0 are void at this version (stated at 0.5.1, D08
above): a one-row or two-row cold kernel is a third to a half faster than 0.4.0 said.

Engine version 0.4.0 -> 0.5.0. Profile hash of `card-7120-measured` 2058f0ec... -> e69b77c7...
(states of this work that were recorded and replaced: 6ebc42d4..., 6e8ab49f..., 5057a61f...,
78c29f21...; the last is the state before the integer multiply was corrected (K27): it differs
from the final one in three parameters of the multiply, and the two records differ in 41
several-thread points of the characterization catalog, listed under "Held-out record").
The issue ids are those of the list below ("Known issues found at 0.4.0"); K17 to K35 and M16
were found while fixing, K24 to K28 in tickets and notes of the project that had used 0.4.0.
Every engine fix names the test that failed before it and passes after.

### Core scale: defects fixed

| id | fix | test (red before, green after) |
|---|---|---|
| K01 | `schedule` writes `result_class` as a dictionary with `class` and `reasons`, like every other command | `test_v05_fixes.TestScheduleResultClass` |
| K02 | `vmovnrngoaps`/`vmovnrngoapd` do not stall their thread: one line per `store.ngo_occupancy_core_cycles` (12.43, S8-01 C1) of the core's store path. The ordered forms keep their 27- and 157-cycle stalls. One core now writes 5.76 GB/s with one thread and 5.84 with two against 5.63 and 5.86 measured (was 0.5 GB/s per thread) | `TestStreamingStores` (3 tests) |
| K03 | `vprefetchnta` and `vprefetchenta` are first-level hints (R01 p.164) | `TestHintClasses` |
| K04 | Two request limits instead of one: eight first-level fills (`l1.outstanding_demand_misses_per_core`: demand misses and first-level hints), and 24 lines on their way from off-core (`l2.outstanding_read_requests_per_core`: second-level hints and hardware prefetches wait for room, demand misses are counted and never wait). The threads of a core share both. One core with 8/64-line hints reads 5.38 GB/s against 5.33 measured (was 1.77) | `TestRequestWindows` (5 tests) |
| K05 | The hardware prefetcher is trained by demand accesses that miss the L1 only. Hint recipes now rank as measured: near-only 1.83 against 1.98 GB/s, far-only 2.65 against 2.92 | `TestPrefetcherTraining` (2 tests) |
| K06 | The per-core service interval (`memory.core_service_cycles_per_line`, 20 cycles) is removed from the engine and from five profiles. The prefetcher holds `l2.hw_prefetch_outstanding_per_core` (18) lines in flight instead; `scenario.memory.memory_service` now switches that limit. `memory.load_rt` at four threads +9.2% -> +1.4% | `TestRequestWindows.test_hinted_stream_holds_the_window_in_flight`, `test_bounds`, `test_extended` (changed expectations) |
| K07 | Follows from K04: `bounds --scale card` fed with the twin's one-core hinted stream is bound by memory and within 5% of the 188.2 GB/s measured (was compute-bound at 106) | `TestCardBoundFromOneCoreStream` |
| K11 (core part) | `latency.memory` is the measured 357 cycles (was 328 = 357 minus a TLB miss); the TLB sub-model charges no penalty on a fill from memory, and knows the eight 2 MiB entries (`tlb.l1_entries_2m`, R01 p.22). 2 MiB pages: `scenario.memory.page_bytes` | `TestMemoryLatency` (2 tests) |
| K17 | Found on the HPCG 104-cubed rows: the hardware prefetcher kept one stream per 4 KiB page. It keeps sixteen streams, each inside one page, and a page can hold several; a new stream asks for the next line. The eight builds went from +3.4..+4.1% to +0.5..+1.2% and are calibration rows since (they set the rule) | `TestPrefetcherStreams` (3 tests) |
| K18 | The wait of a load after a store applied to every load after every store. It now depends on the kind of store (`store.load_after_store_interlock_scope`, `vector_store_any_line`): after an ordinary store from a vector register every load of the thread waits (c9.memory.u2/u4: 8.56 and 8.30 measured, 8.0 in the twin; 7.0 and 6.5 if only the stored line waited); after a scalar, x87 or no-read store only a load of a line that store wrote. The one-core probe rows, whose loop stores and reloads scalars around every kernel call, need the second half: conc1@1 -17.4% -> -8.1%, conc2 -5.9% -> +0.7%, conc1 -3.1% -> -0.2%. The values `any` (the 0.4.0 rule) and `same_line` remain as alternatives; any other value is refused. An interim state of this work used `same_line` (hash 6ebc42d4...); it was dropped because it put the two C9 rows at -18% and -22% | `test_v05_fixes.TestLoadAfterStore` (5 tests), `test_v05_card.TestLoadAfterStoreInterlock` (3 tests) |
| K19 | The w11-div10 kernels need reciprocal words captured on the card, a local file that is not part of the skill. Without it the case stopped the whole held-out record with an error, and recording w11-rcp23 overwrote the earlier record with the word "skipped". Both cases are now skipped with the reason, and recording keeps the record made with the tables | `TestHeldoutCasesWithLocalTables` (2 tests) |
| A01 | Both adapters write one named default unit (`kernel.ADAPTER_DEFAULT_UNIT`) instead of "TODO: define the unit", and a prediction on such a kernel says that its per-unit figure rests on the adapter's default | `TestAdapterUnit` (3 tests) |

### Defects recorded in the project's notes, found late

The skill's own records did not hold these. They were on file against 0.4.0 in tickets and
research notes of the project and were found by reading those after the list below was closed.

| id | fix | test (red before, green after) |
|---|---|---|
| K24 | `scripts/from_gcc_s.py` read a data directive only when a space followed its name. GCC writes a tab, so every constant of a compiler file came out empty and a rip-relative load of it read zero (ticket S15-13). Directives are now split at any white space | `test_v05_fixes.TestDataDirectiveSeparator` (2 tests) |
| K25 | The eight-lane gathers and scatters (`vgatherdpd`, `vpgatherdq`, `vscatterdpd`, `vpscatterdq`) use mask bits 7:0 and zero bits 15:8 when they finish. The twin cleared the completed lanes only, so a mask set by `kxnor` never reached zero and the completion loop ran into the step budget (S15-13) | `TestEightLaneCompletionMask` (3 tests) |
| K26 | Found while testing K25: an expected memory block of exactly sixteen 64-bit values was taken for the sixteen lanes of a register and paired up a second time, so a correct result was reported as a mismatch and the upper eight values were never compared | `TestExpectedMemoryOfSixteenQuadwords` (3 tests) |
| K27 | A scalar `imul` had its documented latency of 10 cycles and any number of multiplies could be in flight. The card measured 9.06 to 9.08 timer ticks per multiply for one dependent chain and the same for eight independent chains, with a register or a memory source, 32 and 64 bits (S12-21 phase 1; the twin gave 10.00, 2.03 for eight chains and 3.02 for the memory form). Now a multiply holds the core's one multiplier, which is the x87 unit's (R02 p.56), for `occupancy.scalar_imul` cycles and delivers after `latency.scalar_imul` (both 9, measured); x87 multiplies, divides and square roots wait for the same unit; a memory-source multiply is a multiply with a folded load, no longer a plain load; `bounds` knows the multiplier. The twin gives 9.062 on all eight measured rows (-0.20% to 0.00%). Not measured and stated in every run that multiplies: the multiplying thread issues nothing else meanwhile (`imul.stalls_context`, assumed, switchable), sibling threads keep issuing, and the multiplies of all threads of a core take turns (card request 14) | `TestIntegerMultiplyIsNotPipelined` (6 tests) |
| K28 | A scatter pass was on record as 365.8 cycles per key in the twin against 75 on the card, "although every target line was declared warm" (S15-52). The declarations were honoured for scalar stores, read-modify-write and scatters. The lines could not stay: the sampled keys start with 1024 bucket pointers exactly 32 KiB apart, which share one first-level set and two second-level sets, a set holds eight lines, and the twin dropped the rest without a word. Lines declared warm that do not get their level are now counted (`prediction.memory.warm_lines`: `declared`, `in_l1`, `in_l2_only`, `not_resident`) and named in the assumptions, with the reason and with the limit of the twin's set index behind 4 KiB pages. No timing rule changed | `TestWarmLinesThatDoNotFit` (4 tests) |
| K29 | Found while tracing K28: a store holds its thread until its line has arrived, which the card measured for lines in the second-level cache (S6-03 `l2.store_normal`). The twin applies the rule to a line that comes from memory, where it costs the whole memory latency per store and was never measured, and it said nothing. A run in which this happens now states the extension in its assumptions, at core, unit and ring scale (card request 15 measures it) | `TestAStoreToALineFromMemorySaysWhatItAssumes` (4 tests) |
| K30 | Four places took the time with `datetime.utcnow()`, which Python 3.12 reports as deprecated on stderr of every command. One helper pair in `scripts/knc_model/util.py` (`utc_now_iso`, `utc_stamp`) replaces them | `TestClockCalls` (2 tests) |
| K31 | `references/card-validation.json` kept each row's result class as its result file held it. An estimate quotes the errors measured outside the scopes and a forecast quotes its scope's evidence, both as the profile stated them when the run was made, and those texts are written from the outcome of the comparison. After K27 moved the store rows the record therefore stated two error ranges for the same rows (-15.3% to +26.9% in 20 rows, -15.2% to +27.7% in its summary) and an evidence text one comparison old in 48 forecasts. `scripts/card_report.py` now quotes the profile's text of today; no figure and no verdict changes, and the document says so | `test_v05_card.TestCardReport.test_a_stored_reason_quotes_the_measured_errors_as_the_profile_states_them_today` |
| K32 | The generated description of ten store rows read "each store tos its own contiguous share" | `test_v05_card.TestCardReport.test_the_description_of_a_case_reads_as_a_sentence` |
| K33 | A test of this version, not the engine: `test_v05_jobs.TestOrderedRun.test_never_more_tasks_at_once_than_processes` gave the worker processes one second to start and to finish two tasks. It failed once, in a run of the whole suite in one process on a busy host, and left a thread behind that later reported stopped workers. It now waits for the workers' fourth task instead of a fixed time and closes its plan whatever happens | `test_v05_jobs.TestOrderedRun.test_the_same_when_the_workers_need_long_to_start` |
| K34 | The record repeats six rows with every active core in detail (the check on the mirror cores), and neither an option nor a document said which six: the only way to them was an `--only` expression. Plain `--mode full` repeats all 79 rows with more than eight active cores that way, which takes many times longer and puts a second figure on each of them in the report. Found when the closing run of this work was started that way by mistake; it was stopped after five minutes and its files stayed out of the record. `--mode check` names the six rows and `references/card-validation.md` gives the command | `test_v05_card.TestMirrorCheckRows` (3 tests) |

Recorded in the same notes and still open, each named in `references/validation.md` ("Recorded in
the project's notes and still open"): compiled WRF physics variants 19% to 24% high on one thread
(the kernels are not part of the skill, so there is no row and no cause); `valignd`; the
one-operand `imul` and `mul`; `delay`; a thread that follows another thread's position (helper
threads); a block that starts with values on the x87 stack needs `init.x87`.

What K27 moved in the records. One core: 41 two- and four-thread points in 29 rows of the
characterization catalog, because every catalog kernel multiplies once at its head and the
threads of a core now leave their start nine cycles apart; no one-thread point, no compiled row
and no card-scale case moved, and the ranking and the decision bar are equal ("Held-out record"
below). Several cores: the store worker of the bandwidth probe multiplies once at its start, so
the 23 rows with storing cores moved (15 cores storing to their blocks 83.6 -> 81.0 GB/s, four
rows by 1.2% to 1.8%, the rest by under 1%) and no read row did; a what-if run with the earlier
multiply gives the earlier figures back exactly. The counts of the 140 rows are unchanged; the
median of `one_core` went from 2.4% to 2.5%.

### Host execution: independent simulations on several processors

Asked for while this work was under way. A simulation is one sequential event loop and stays
one; what runs side by side is independent simulations.

- New `scripts/knc_model/jobs.py`: `jobs.run(func, tasks, jobs=None)` gives the results in task
  order. The calling process starts on the tasks itself, and a pool of worker processes (spawn
  context, one pool per process, reused) takes over after two seconds, so short work starts no
  process. A worker resolves every nested request to one process. If no pool can start or a
  worker dies, the work is finished in the calling process.
- `--jobs N|auto|max` and the environment variable `KNC_TWIN_JOBS` on `batch` (candidates),
  `rollup` (regions and sides), `selftest` (test modules), `scripts/validate_card.py` (cases,
  `--predict`) and `scripts/validate_heldout.py` (catalog rows, case variants). `auto`, the
  default, is the host's processors and eight at most; `max` is all of them.
- The results do not depend on the number of processes: `tests/test_v05_jobs.py` runs each
  command with one process and with several and compares numbers, texts and order (24 tests).
- Measured on the development host: the test suite 7 min 1 s in one process and 2 min 13 s on
  six; the held-out record 1349 s in one process and 358 s on six; the 140 card rows hold 6230 s
  of simulation and take 25 minutes on six processes, bound by the longest single row (17 to 25
  minutes).

### Several cores (`--scale unit|ring`): rewritten

`scripts/knc_model/multicore.py` is new in all but name. K08 to K16 are closed as follows.

| id | change |
|---|---|
| K08 | Channel map measured (S15-68): runs of 62 lines rotate over 16 channels, channels c and c+8 share controller c % 8 (`memory.channel_interleave` `runs`, `memory.channel_run_lines`). The synthetic maps (`xor`, `line_modulo`, `page`, `single_channel`) stay as scenario controls; a run that replaces the map is an estimate |
| K09 | Channel service times from one-channel rows with eight cores on a channel: read 4.1443 ns and write 5.0561 ns with ECC on, 3.7372 and 4.2556 ns with ECC off (`memory.channel_read_service_ns`, `memory.channel_write_service_ns`); `memory.write_accept_ns` 22.4 from the one-core store row |
| K10 | Ring geometry: 78 stops (61 core stops, 8 controller stops, 4 empty stops at the PCIe interface and 5 between the two controllers on the outer edge), controller stops `[68, 27, 26, 45, 44, 8, 9, 62]`, `ring.hop_cycles` 1.654 (1.241 ns), fitted to the sixteen idle latencies by controller from cores 59 and 29 (rms 2.2 ns). The fit used every core-to-controller path on file; see K22 |
| K11 | Card states as overlays: `profiles/state-turbo-on.json` (1.333 GHz, idle fill 368 cycles = 276 ns) and `profiles/state-ecc-off.json`. Wall-time parameters are in nanoseconds and converted at the profile's clock |
| K12 | The cores at unit and ring scale are the core-scale engine with its limits (8 first-level fills, 24 lines from off-core, the prefetcher's 18, 12 write-out entries, R02 p.68); the 32 injection credits and the 20-cycle spacing are gone. `l2.request_entry_grant` `random`: of several threads of a core that wait for a freed entry one is drawn (a fixed generator, runs repeat exactly). On the card a two-thread block walk over all cores reads 6.4% less than the channel-ordered class walk (203.5 against 217.3 GB/s); the twin's reads 3.4% less with the draw (203.2 against 210.3) and 0.4% less with the strict order (208.6 against 209.5). The rule was chosen with those rows in view; see K21 for what it moves |
| K13 | The open-loop background is replaced by mirror cores: every other active core repeats the off-core requests of one detailed core on its own lines, from its own ring stop, inside its own request limits. A saturated card no longer ends `budget_exhausted`. A mirror that never starts is an error |
| K14 | The result class is decided per run from data: the `validation` block of `profiles/ring-7120.json` (states, scopes with `requires`, tolerances, evidence, known errors) through `multicore.result_class`, `card_state`, `scope_failures` and `latency_class`. Nothing is hard-coded to "estimate" or to "forecast" |
| K15 | `prediction.steady_state`: lines per cycle and GB/s of the card and of the detailed cores between a quarter of the way (not before the last mirror started) and the cycle the first thread with memory accesses ran out of work, and the mean fill time |
| K16 | Unchanged: atomics, fences and scatter are refused at unit and ring scale (the lock-prefix cost is unmeasured). Named in SKILL.md as a limit |
| K20 | Found late: a run cut short was still called a forecast (eight cores with 300 lines per thread read 29.8 GB/s, labelled "within 11%", against 43.1 with 8,000 lines). Each stream scope now names the shortest steady-state window among its compared runs (`requires.min_steady_cycles`: 50,000 core cycles for one core, 100,000 for several); a shorter run is an estimate and the reason says so. Test: `test_v05_multicore.TestRunLength` (3 tests), `test_v05_card.TestPredictCommand.test_a_run_cut_short_is_an_estimate` |
| new | Tag directories: 64 (`td.slices`, R08, R22 p.2) with an assumed hash and assumed stops; `td.lookup_cycles` 20 and `td.entries` 16 (a limit on the transactions a directory has in hand) are a fitted stand-in on three whole-card rows (B.comb, B.c48.comb, B.shuffle.comb), stated as such in the profile |
| K21 | Found in a last pass over the evidence: rows that chose a rule were counted as agreement. Two what-if runs measured how far the compared rows depend on the two rules that were chosen with rows in view. (1) The load-after-store rule of K18 on the fifteen one-core rows: twelve move by 0.4 points at most, the three class walks by 9.3, 6.6 and 3.0 points (-17.4%, -5.9% and -3.1% with the 0.4.0 rule): they chose the rule and are calibration rows now. (2) The grant rule of K12 on all 60 rows of the `one_core` and `stream_read` scopes: the 46 rows of several cores move by 2.8 points at most and none leaves its tolerance, so they stay; a one-core class walk with two threads moves by 6.0 points. Tests: `test_v05_card.TestLatencyEvidence.test_the_rows_that_chose_a_rule_are_calibration_rows`, `test_the_counts_in_the_profile_are_those_of_the_cases` |
| K22 | Found in the same pass: the latency evidence was overstated. Four of the sixteen latencies the ring geometry was fitted to (core 29, controllers 2, 3, 5 and 6) were listed as validation rows, texts said twenty latencies had not been used by the fit, and a latency from any core was called a forecast. Now all seventeen idle latencies of the fit are calibration rows; the sixteen on the second channel of each controller stay validation rows with a note that they repeat the fitted ring paths; the `latency` scope holds for a load on core 29 or 59 only (`requires.load_cores`), and a latency from another core is an estimate with that reason. A fit without the four rows gives the same stops and predicts them within 1.1% (a check, not a red-then-green test). Tests: `test_v05_card.TestLatencyEvidence` (7 of its 9 tests failed before) |

New scenario keys (`scenario.multicore`): `placement` (core id to ring stop; default the core's own
stop), `channel_interleave`, `td_interleave`, `td_positions`, `controller_positions`, `background`
(`enabled`, `active_cores`, `address_stride_bytes`, `mirrors`), `max_events` (20,000,000),
`max_pending` (400,000), `detailed_cores_limit` (8; 1 to the usable cores). Unknown keys are
refused. Removed keys: `epoch_cycles`, `seed`.

Files: added `profiles/ring-7120.json` (22 parameters, each with source and status, and the
validation block), `profiles/state-turbo-on.json`, `profiles/state-ecc-off.json`,
`scripts/knc_model/cardcases.py` (the probe's loops as kernels), `scripts/knc_model/cardlayout.py`
(the probe's case grammar and core layout), `scripts/validate_card.py` (140 measured cases;
`--out`, `--report`, `--write-doc`, `--predict`, `--overlay`, `--shard`), `scripts/card_report.py`,
`references/card-validation.md` and `.json` (generated). Removed `profiles/multicore-assumed.json`
(17 assumed parameters), `scripts/record_multicore.py`, `scripts/stage_multicore.py` and
`tests/heldout_native/multicore-scenarios/prediction.json` (the 0.4.0 synthetic scenarios and
request skeletons under assumed maps).

### Validation against the card (140 rows, `references/card-validation.md`)

76 rows inside a scope and within its tolerance, 28 calibration rows (they fixed a parameter or
chose a rule), 36 rows outside every scope.

| scope | tolerance | rows | median error | largest | card states |
|---|---:|---:|---:|---:|---|
| `one_core` (one core, one or two threads, reads or stores in address order) | 10% | 11 | 2.5% | 9.3% | Turbo on, ECC on |
| `stream_read` (2 to 16 or 48 to 60 cores reading hinted streams, at most two threads per core and eight cores per channel) | 11% | 46 | 3.7% | 9.3% | Turbo on with ECC on; Turbo off with ECC off; 60 cores with Turbo on and ECC off |
| `latency` (a dependent load on core 29 or 59, card idle or beside a read load of the scope above) | 6% | 18 | 1.6% | 5.9% | Turbo on, ECC on |
| `compute` (arithmetic without memory traffic on every core) | 5% | 1 | 2.0% | 2.0% | Turbo on |

The comparison is in-sample: every row was on file while the model was built, and the tolerances
are the envelope of the rows that agree, rounded up. Sixteen of the eighteen latency rows repeat
ring paths the geometry was fitted to. The rows the model cannot have been fitted to are the
fifteen card requests below, each with the twin's figure written down before the run.

Rows named in the task: 211.6 GB/s paired read (S18-115) -> 216.7 (+2.4%, inside `stream_read`);
2.40 TFLOP/s fused multiply-add (S18-135) -> 2.35 (-2.0%, inside `compute`); 176 GB/s memory-only
(S18-135, four threads per core, no hints) -> 207.4 (+17.9%, outside); 174 GB/s with 1.40 TFLOP/s
mixed (S18-135) -> 183.2 GB/s (+5.1%) and 1.51 TFLOP/s (+8.1%), outside; 183 GB/s in the inference
kernels: not compared (no rebuilt program).

Outside every scope, measured: 30 cores walking their blocks +15.0%; more than eight cores on one
channel +14% to +35% (ECC on) and +3% to +26% (ECC off); no-read stores by several cores -15.2% to
+27.7% (15 rows); readers beside writers -16.1% to +31.1%; read latency beside 59 storing cores
-59.9%. Mirror mode against all cores detailed on six check rows: within 3.8 points.

All 140 rows and the six check rows were computed once more with the final engine, after its last
change (22 min 22 s on five processes, and 2 min 8 s on six): every figure is equal to the last
digit, and `references/card-validation.md` and `.json` are generated from that run.

All of these are stated in the engine's result (`reasons`), in SKILL.md and in
`references/multicore-design.md`. `LEAD-REQUEST.md` holds fifteen ready-to-run card requests
(programs, exact commands, the twin's figure for every row written before the run) for what is
not measured: thirteen for the several-core model, and two one-core probes for rules of the core
model that K27 to K29 showed to be assumed (what else runs during an integer multiply; stores to
lines that come from memory, and cache sets behind 4 KiB pages). `references/validation.md`
indexes them. The new probe (`kncprobe2`, six modes) builds with the project's compiler without
a message and passes the project's lint; the store predictions were computed again after K27
(58 rows) and twelve read predictions were checked to be unchanged.

### Packaging

| id | fix | test (red before, green after) |
|---|---|---|
| K23 | Two files of the skill, both already in the installed 0.4.0 copy, named a place in one user's home directory. `tests/test_native_emit.py` looked for the project's lint tool at an absolute path and failed on any other machine that has the K1OM compiler: it now takes the tool from `KNC_LINT` or from `tools/knc_lint` of a repository the skill sits in, and skips the lint when there is none. `fixtures/binary/knc_spmv.o` carried the build path of its source file in a string constant (the file name its `assert` reports): the 109 bytes of that string are overwritten in place with the path inside the HPCG source tree and zero bytes, so every offset of the object is unchanged and the adapter converts it as before | `test_v05_fixes.TestNoHostPaths` (2 tests; it reads every file of the skill) |
| K35 | The skill is published under the Apache License 2.0, as the project's README states, and carried neither the licence nor a notice for the outside work it holds in compiled form. Added `LICENSE`, `THIRD-PARTY.md` and HPCG's own notice (`licenses/HPCG-3.1-COPYRIGHT.txt`: two HPCG 3.1 reference kernels are here as compiled records and one object file); `SKILL.md` names the licence in its front matter. `fixtures/boinc_gravity_region.json` is removed: it was a region of the MilkyWay@home N-body client as built for the card, which is GPL-3.0-or-later code. With it go one pinned figure of `test_bounds.py` (the cold critical path of that record, 36 fills from memory) and a sentence of `references/bounds.md`; the bound is still checked against simulation on every other fixture | `test_v05_fixes.TestWhatAPublicCopyNeeds` (2 tests) |
| | `scripts/gen_parameters_doc.py` and `examples/run_examples.py` write their document with the same line ends on every host (they wrote CRLF on Windows and LF elsewhere) | none: generators of documents |

### Parameters

Added: `l1.outstanding_demand_misses_per_core` 8 (measured), `l2.outstanding_read_requests_per_core`
24 (measured; literature value in `knc-common`), `l2.hw_prefetch_outstanding_per_core` 18 (derived),
`l2.request_entry_grant` `random` (derived), `store.ngo_occupancy_core_cycles` 12.43 (measured),
`store.load_after_store_interlock_scope` (derived), `occupancy.scalar_imul` (10 assumed in
`knc-common`, 9 measured on the 7120), `imul.stalls_context` true (assumed), and the 22 parameters
of `ring-7120`.
Changed: `latency.scalar_imul` on the 7120 10 (documented, kept in `knc-common`) -> 9 (measured);
`latency.memory` 328 (derived) -> 357 (measured); `l2.hardware_prefetcher` `not_modeled`
-> `sub_model` (D05); `tlb.l1_entries_2m` unknown -> 8 (documented); `card.model` names the
Xeon Phi 7120P. Removed: `memory.core_service_cycles_per_line` (five profiles),
`l2.outstanding_prefetches_per_core` (`knc-common`), the 17 parameters of `multicore-assumed`.
Texts of several entries were brought up to date (prefetcher note, the informational
`memory.lines_per_cycle_per_core_measured`, the request-limit uncertainty). Every profile of the
chains and the three new layers are version 0.5.0 (the two sensitivity overlays are unchanged).
`references/parameters.md` is regenerated.

### Held-out record (one core)

Re-recorded with the final engine and profile (`tests/heldout_native/characterization-run/`, every
case's `prediction.json`). Compiled held-out rows: 97 (was 105: the eight HPCG 104-cubed builds are
calibration rows now), median error 3.2% (3.1%), worst 17.9%, 79 within 10%, right winner 27 of 27
pairs more than 5% apart (39 of 39 with the eight builds). Characterization held-out rows: median
0.9 / 0.4 / 1.6% at 1 / 2 / 4 threads, worst 14.2 / 18.2 / 13.2% (13.4% at four threads before);
ranking 369 of 373. Every moved row is listed with its cause in `references/validation.md`
("Changes of recorded rows at 0.5.0"): 71 of the 459 points that both records hold moved, and 38
points are recorded for the first time. For 21 of the 71 (two and four threads, 0.02 to 0.17
cycles per unit, errors by 0.1 to 1.5 points in both directions; `unpack.lat` at four threads
17.09 -> 18.00) no memory rule is the cause one by one: the replay of a short run with several
threads keeps the order and spacing in which the threads leave their start, and two changes of
this version shift that phase. Eight cold fills can overlap, and the integer multiply at the head
of every catalog kernel takes nine cycles and holds its thread (K27). The points do not respond to
the load-after-store rule, the grant rule, the memory latency or the hardware prefetcher. It is
recorded there as a limit of the replay with the three recorded states; the largest case is the
two-thread point of `c10.branch.random` (11.66 at 0.4.0, 13.80 before K27, 12.36 now; no
measurement). The two fixture manifests are frozen at the new hash. The record was taken again
after the last engine change (K29, K30) and is equal row by row.

M16 (new open miss): the HPCG toy rows went from +1.3..+6.6% to +2.4..+10.6%. The case places every
array at a multiple of 64 KiB, so about 92 lines per call come from memory although the problem
fits the L2; 0.4.0 hid most of them (K05) and charged 328 cycles for the rest. No engine or case
change was made for it: whether the card's run had that placement is not recorded.

Status of the misses listed below: M10 closed (K06). M11 was a stale text: the rows are -2.2% and
+0.2% since the 0.4.0 fit. M12 cannot be replayed without the local tables (K19). M15: the
replay of `s12-31-hpcg-104` completes and equals its record (the case's eight variants are
calibration rows now). M01 to M09, M13 and M14 stand, with today's figures in
`references/validation.md`.

### Shape bookkeeping

The profile's `calibration` block is rewritten from the record: each shape names its rows or case,
its number of held-out points and its median and worst error. `x87_sparse_rows_memory_stream` moved
to `not_validated_shapes` (no held-out row since K17); `x87_sparse_rows_l2` is 6.3% / 10.6% (was
3.7% / 6.6%). A kernel that declares a measured but not validated shape is told the figures in its
`result_class.reasons`. Tests: `test_v05_fixes.TestShapeBookkeeping` (5 tests);
`test_sampling_loop.test_hpcg104_band_covers_recorded_slope_and_measurement` now expects the default
band for that shape.

### Documents

D01: one version statement everywhere (0.5.0), and `TEST_RESULTS.md`, which still held the 0.3.1
text, is rewritten; `test_v05_fixes.TestOneVersionStatement` (2 tests, red before) holds nine
statements in seven documents to the installed engine and the test counts of `TEST_RESULTS.md` to
the suite. D02: `references/handoff-prompt.md` rewritten, the
fixed items removed. D03: scatter cost stated as measured. D04 and K14: the "overlook only" warning
in SKILL.md is replaced by the validated scopes with tolerances, the measured errors outside them
and what was not compared. D05: prefetcher parameter text. D06: `AUDIT.md` and `AUDIT.json` carry a
note that they are the 0.3 audit of thirteen adapter inputs, kept as a record. Rewritten:
`SKILL.md` (multi-core parts), `references/multicore-design.md`, `references/validation.md`,
`references/input-format.md` (multi-core section), `references/architecture-model.md` (core memory
rules), `references/sources.md` (R22, S15-68, S18-115, S18-135, S8-01, S8-10),
`references/calibration-plan.json` (fifteen card requests replace six multi-core items; open
misses), `references/calibration.md`, `references/handoff-prompt.md`, `README.md`,
`CAPABILITY_REPORT.md`, `TEST_RESULTS.md`, `tests/heldout_native/README.md`. Regenerated:
`references/parameters.md`, `references/card-validation.md` and `.json`, `examples/RESULTS.md`.
`references/codex-briefs/03-multicore-unit.md` is marked as a historical record.
`tests/heldout_native/README.md` and the hand-off prompt said that `KNC_TWIN_HELDOUT=1` adds the
held-out replay to the tests; nothing in the skill reads that variable. Both now say where the
gate is (the gcc_knc repository's regression test) and how the skill itself reports a prediction
that differs from its record. `README.md` lists the `sample-loop` and `schedule` commands, and
`INSTALL.md` the run times and `--jobs`. `schemas/result.schema.json` describes the
`host_execution` and `selftest` fields and `schemas/profile.schema.json` the ring layer's
`validation` block (the schemas are open, so no result was invalid without them).

### Tests

Added `tests/test_v05_fixes.py` (63 tests), `tests/test_v05_card.py` (52), `tests/test_v05_multicore.py`
(48), `tests/test_v05_jobs.py` (24). Changed expectations in `test_bounds.py`, `test_extended.py`,
`test_multicore_protocol.py`, `test_scheduling_explorer.py`, `test_sampling_loop.py` (each for a
rule named above) and where `test_native_emit.py` finds the lint tool (K23). The suite has 429
tests in 25 modules (241 at 0.4.0); the run, its counts and its two skips are in
`TEST_RESULTS.md`.

The gcc_knc repository's own regression test for the twin (`tests/regress/test_knc_twin.py`
there) was run against this copy with `KNC_TWIN_HELDOUT=1`: its suite and trial parts pass, and
13 of the 15 case directories reproduce their `prediction.json` exactly. `w11-div10` and
`w11-rcp23` need the reciprocal words captured on the card, local files that were on no copy of
the skill on the development host: they are skipped with that reason (K19), which that test
counts as two failures, as it does with 0.4.0. `LEAD-REQUEST.md` says what restores them.

### Considered and not done

- A queueing ring (bounce and retry of refused messages, R01 p.16): no row on file separates it from
  the directory stand-in; request 5 would.
- A model of how a controller shares its channels between reads and stores: the three mixed rows
  disagree in sign, so nothing was fitted.
- A penalty for a crowded channel: measured (+14% to +35%), not modeled; the scope excludes more than
  eight cores per channel instead.
- Widening a tolerance to take in a row: never done; a row outside the tolerance narrows the scope.
- Calling the agreement out-of-sample: it is not. No card was run for this work (the card requests
  are written, not run), so nothing here was predicted before it was measured.

## Known issues found at 0.4.0 (listed before any fix, 2026-12-21)

Baseline before any change: `python scripts/knc_twin.py selftest` ran 241 tests, 0 failures,
0 errors, 2 skipped (K1OM toolchain absent; PhiWeather held-out kernel absent).

Sources read for this list: `SKILL.md`, `README.md`, `AUDIT.md`, `AUDIT.json`,
`CAPABILITY_REPORT.md`, `TEST_RESULTS.md`, `references/` (validation, handoff prompt, multicore
design, calibration plan), the tests, TODO notes in `scripts/`, and the project's card notes that
compare the twin with measurements (S15-68 section 4, "the twin against the card").

### Engine and model defects

| id | issue | where it was recorded |
|---|---|---|
| K01 | `schedule` writes `result_class` as a plain string; every other command writes a dictionary with `class` and `reasons` | handoff prompt, known issues |
| K02 | The non-globally-ordered no-read stores (`vmovnrngoaps`, `vmovnrngoapd`) are costed with the ordered form's 157-cycle stall, so a streaming write runs at about 0.5 GB/s per thread against 5.6 to 6.3 GB/s measured per core | S15-68 twin table; S8-01 C1 |
| K03 | `vprefetchnta` and `vprefetchenta` are classed as second-level hints; they are first-level hints (R01 p.164; S15-68 pool probe: they share the eight first-level slots) | found while listing |
| K04 | Second-level software hints use the eight first-level miss slots, so a hinted stream holds 8 lines in flight where the card holds 21 to 24: one-core read with 8/64 hints 1.77 GB/s against 5.33 measured (-67%) | S15-68 twin table |
| K05 | The hardware prefetcher trains on every demand access, also on first-level hits, so hint recipes rank the wrong way: near-only 2.87 GB/s against 1.98, far-only 1.68 against 2.92 | S15-68 twin table |
| K06 | The per-core "memory service" interval (20 cycles per line, a four-thread figure for streams without hints) throttles every fill, also software prefetches; `memory.load_rt` at four threads is 10% slow | validation.md open misses; S15-68 |
| K07 | `bounds --scale card` fed with the twin's one-core stream gave 106 GB/s at 60 cores against 188.2 measured (-43%) | S15-68 twin table |
| K08 | Unit/ring: the address-to-channel map is `line_modulo` (assumed). The card maps physical lines to 16 classes in runs of 62 lines; classes c and c+8 are the two channels of one controller (S15-68 map) | multicore-design.md (assumed); S15-68 |
| K09 | Unit/ring: channel service is derived from the 186.1 GB/s card plateau by equal sharing, not from a channel measurement, and has no ECC state | multicore-design.md |
| K10 | Unit/ring: `ring.hop_cycles` 1 is assumed; the idle latency spread by channel class from two cores (34.7 and 43.8 ns) implies about 2 cycles per ring position | multicore-design.md; S15-68 latency |
| K11 | Unit/ring: no card state. The clock is fixed at 1.238 GHz and the idle memory latency is a cycle count, although part of it is wall time (the card runs with Turbo at 1.333 GHz today) | found while listing |
| K12 | Unit/ring: 32 injection credits per core are assumed and every request is spaced by the 20-cycle service interval; first-level slots and second-level requests are not distinguished | multicore-design.md |
| K13 | Ring: the background is open-loop traffic replayed from the previous epoch. Under saturation its queues grow without bound and the run ends `budget_exhausted` (S15-68 trial); the load does not respond to latency | multicore-design.md; S15-68 |
| K14 | Unit/ring results are hard-coded `unvalidated_scenario_estimate` with the reason "no validation is planned", although 8-core, 16-core and whole-card measurements are on file | SKILL.md; validation.md |
| K15 | Unit/ring reports only the completion envelope of a finite cold run; there is no steady-state rate to compare with a card bandwidth | found while listing |
| K16 | Unit/ring refuses atomics, fences and scatter (the lock-prefix cost is unmeasured) | SKILL.md |

### Documentation defects

| id | issue |
|---|---|
| D01 | Engine version statements disagree: SKILL.md 0.4.0, README.md 0.3.0, TEST_RESULTS.md 0.3.1 with 154 tests (the suite has 241), CAPABILITY_REPORT.md 0.3 |
| D02 | The handoff prompt's "Known issues on 2026-11-16" still lists five items that are fixed in the code and covered by tests: `bounds` above `simulate`, `prepare-native` writing `N()`, the roll-up label, the unexecuted indirect jump, the unmeasured scatter cost |
| D03 | SKILL.md, CAPABILITY_REPORT.md and architecture-model.md say the scatter cost is unknown in every profile; it is measured since window 11 (11.2 cycles per additional line) |
| D04 | validation.md says no 1/2/4/8-core stream measurement exists; one-core, 8-core and 16-core reads are on file (S15-68) |
| D05 | `knc-common` `l2.hardware_prefetcher` says the prefetcher is not modeled and a scenario relying on it is unsupported; the sub-model is on by default |
| D06 | AUDIT.md and AUDIT.json are a 0.3 audit: rows still show `occupancy.scatter_cycles_per_line` as a missing parameter |

### Adapters

| id | issue |
|---|---|
| A01 | `from_binary.py` and `from_gcc_s.py` write `unit_of_work.description: "TODO: define the unit"`, and nothing downstream says the unit is undefined |

### Open misses on record (core scale)

These are prediction errors already named in `references/validation.md`. They stay listed there
with their size unless a fix below names them.

| id | row | measured | twin |
|---|---|---|---|
| M01 | S12-30 small cases (16 compiled rows) | 8284-23765 cycles per call | +12 to +18% |
| M02 | S12-31 row loops and HPCG kernels | 17.5 cycles per iteration | +2 to +7% |
| M03 | `spill_reload.rt`, one thread | 5.09 | 4.1 (-19%) |
| M04 | `c2.prefetch1`, two and four threads | 4.5 / 9.0 | 4.0 / 8.0 (-11%) |
| M05 | `c9.memory.u1/u2/u4`, two threads | 13.1 / 12.0 / 11.0 | 11.0 / 8.5 / 8.3 |
| M06 | `unpack.lat` | 12.1 / 16.8 / 24.4 | 14.0 / 14.0 / 17.1 |
| M07 | `c10.branch.random`, four threads | 27.8 | 18.3 (-34%) |
| M08 | `l2.load_rt` | 23.4 | 26.7 (+14%) |
| M09 | `gather_scattered`, two and four threads | 275/509, 260/507 | 226/448 (-12 to -18%) |
| M10 | `memory.load_rt`, four threads | 77.9 | 85.5 (+10%) |
| M11 | window 10 `scatter_scattered`, two and four threads | 8308 / 16218 | +44% / +48% |
| M12 | window 11 `div10`, two and four threads | 4287-6638 | -17 to -27% |
| M13 | window 11 `stmxcsr` rows | 1353 / 4738 | 132 (-90%, -97%) |
| M14 | window 11 x87 compare rows | 66.4 / 226.4 / 130.8 | +31 to +49% |
| M15 | held-out replay of `s12-31-hpcg-104` failed in the regular regress; cause not diagnosed | | |

### Limits that are not defects

`latency.fence` (lock prefix, `mfence`) is unmeasured, so a region that executes one stops with
`missing_parameter`. `vrcp23ps`/`vrsqrt23ps` use captured tables only when the kernel opts in.
The 3120 and 5110P profiles carry transferred core timing. The one-core engine runs about 20,000
simulated instructions per second.
