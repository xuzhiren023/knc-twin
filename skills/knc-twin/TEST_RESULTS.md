# Test results, knc-twin 0.5.5

Status on 2026-12-26 (host: Windows 11, Python 3.12, 48 logical processors). These are model tests
and checks against independent oracles. They are not validation against hardware: that is
`references/validation.md` for one core and `references/card-validation.md` for several cores.

## Runs on the final engine (2026-12-26)

- `python scripts/knc_twin.py selftest`: 526 tests, 0 failures, 0 errors, 2 skipped (reasons below).
  Per module: test_asm 4, test_bounds 11, test_catalog_calibration 8, test_cli 19, test_extended 23,
  test_fp 13, test_functional 15, test_multicore_cli 8, test_multicore_protocol 9,
  test_multicore_usability 3, test_native_emit 10, test_native_segments 2, test_sampling_loop 5,
  test_sampling_phases 3, test_scheduling_explorer 10, test_timing 22, test_v03 49,
  test_v051_fixes 31, test_v052_security 13, test_v054_conversions 43, test_v055_packing 8, test_v05_card 52, test_v05_fixes 63,
  test_v05_jobs 24, test_v05_multicore 48, test_wrf_coverage 9, test_wrf_forms 15, test_wrf_imports 3, test_x87_rounding 3.
- One core: `scripts/validate_heldout.py --cases tests/heldout_native --record` with the characterization catalog: of 7,180
  recorded values none differs from the 0.5.4 record (engine version, run time and process count apart). The seven rows that need
  captured words were not replayed.
- `scripts/validate_card.py --out DIR`, with `--mode check` for the six check rows (19 minutes): each of the 140 rows and
  the six check rows equals 0.5.4 to the last digit; 76 inside a scope, 28 calibration rows, 36 outside. This run came before
  the rule that two `lzcnt` never issue together; no program in it has an `lzcnt`.
- On a card (S18-277, one Xeon Phi 7120A, one thread, three seconds; `tests/calibration/s18-277-packing/`): the packing rule of K51 in 26 forms, 16 masks and every
  aligned start offset, each half alone and both, without a difference; 18 unaligned forms all fault. Of 21 timed loops the twin is
  within 3% on each. Before that run it had `lzcnt` alone at half the measured cost; the other 19 loops it had right.
- At 0.5.2, not repeated: after the swizzle order was corrected (K41) the fourteen swizzle rows of the catalog were replayed:
  the same cycles. No several-core row has a swizzle.
- The two skips, each with the reason it prints:
  - `test_native_emit.NativeEmit.test_generated_two_context_program_is_k1om_legal` checks the
    generated program for the mnemonics a K1OM assembler refuses and then skips its build and lint,
    because no K1OM compiler sits where it looks (beside the skill, inside the project). The two
    steps were done by hand at 0.5.0 with the project's compiler (GCC-KNC 16.2.0-5) and its
    instruction lint: the generated program builds and the lint passes. 0.5.1 to 0.5.5 leave
    the generated program as it was.
  - `test_native_emit.NativeEmit.test_phiweather_kernel_has_no_empty_memory_operands` needs a
    PhiWeather kernel that is not part of the skill.

- At 0.5.4, not repeated: the table of allowed operand forms (`isa.FORMS`) against the project's K1OM assembler: 2330 one-line programs, every vector
  mnemonic with every broadcast, conversion and three swizzles. The twin accepts nothing the assembler refuses. It refuses 60 lines the assembler accepts:
  `{sint8}` on float32 arithmetic other than `vfmadd231ps` and `vmulps`, and conversions on gathers, scatters and no-read stores (K46, K47).

## Red before green (0.5.5)

`tests/test_v055_packing.py` (8 tests) covers K51 and K52: both directions, every form and conversion, sixteen masks and all 64 start
offsets, each half alone and both together, against a second model written from the manual's text. On the engine of 0.5.4 seven
fail; the eighth pins that no mask means every lane. The cost test holds the card's figures and failed once more, on `lzcnt`
alone, before the engine had the rule that two never issue together.

## Red before green (0.5.4)

`tests/test_v054_conversions.py` (43 tests) covers K43 to K50. On the engine of 0.5.3, 38 of the 41 tests written before the fix fail; the
other two, for modifiers in assembly text and for the card's reading of `{sint8}`, were added with their fixes. One older test,
`test_extended.TestVectorForms.test_swizzle_semantics_and_latency`, swizzled the first source of `vpaddd`, which
the assembler refuses; the swizzle moved to the second source and the expected values are the same.

## Red before green (0.5.3)

`test_multicore_protocol` has one new test, five staggered reads of one line (K42). On the engine of 0.5.2 two of
the five never finish.

## Red before green (0.5.2)

`tests/test_v052_security.py` (13 tests) has one class for every fault S01 to S05 of `CHANGELOG.md` and one
for the new section of `SKILL.md`. On the engine and documents of 0.5.1, 12 of the 13 fail; the other
pins that ordinary names and labels still pass. The test that a file in another file's name is not
opened over the network runs on Windows only; the rule behind it is tested everywhere.

`test_extended` has one new test and one with corrected expected values for the swizzle order (K41);
both fail on 0.5.1.

## Runs on 0.5.1 (2026-12-22), not repeated for 0.5.2

- `examples/run_examples.py` (`examples/RESULTS.md`): 41 commands, 34 ok and 7 with the intended
  non-ok status and exit code (functional_mismatch 6, needs_parameters 7, unsupported 3,
  missing_parameter 4 twice, budget_exhausted 5, incompatible 8). Against 0.5.0 three messages
  differ: the truncated run says so first, the calibration plan lists one more request, and the
  native request has another hash.
- The gcc_knc repository's regression test for the twin (`tests/regress/test_knc_twin.py` there,
  with `KNC_TWIN_ROOT` at this copy and `KNC_TWIN_HELDOUT=1`): the suite and the 16 trial cases
  pass, and 13 of the 15 case directories reproduce their `prediction.json` exactly (20 minutes in
  one process). The other two, `w11-div10` (six rows) and `w11-rcp23`, need reciprocal words
  captured on the card, local files that are not on this host; they are skipped with that reason
  (K19), and the repository's test counts a skipped variant as a failure. 0.5.0 and the 0.4.0 before
  it fail the same two cases for the same reason.
- `scripts/validate_heldout.py --cases tests/heldout_native --record` with the characterization
  catalog: 266 rows in 5 min 35 s on six processes. The record equals the 0.5.0 record in every
  figure: of 7,204 values seven differ (the engine version of the four card cases, the time of the
  run, its length and its output folder), and thirteen `prediction.json` files changed in their
  engine version alone. Before the record the same comparison was made twice without recording,
  once after each change to the one-core simulator. Figures: `references/validation.md`.
- `scripts/validate_card.py --out DIR`: the 140 rows in 21 min 33 s on six processes, and
  `--mode check` for the six check rows in 3 min 11 s on three. Every twin figure equals the 0.5.0
  record to the last digit. Of 6,906 values, what differs is the new `instructions_per_line` of
  every run, the engine version, run times, and the texts quoted from the read scope. `--report
  DIR --write-doc`: 76 rows inside a scope, 28 calibration rows, 36 outside every scope; no row
  undeclared, missing or stale. Figures: `references/card-validation.md`.
- The bound against the simulation, outside the suite: 364 random kernels on cold, warm and
  shared lines (one to four threads; hints at either level, both or none; plain and scalar loads,
  memory operands, stores, no-read stores and copies; the hardware prefetcher and the
  memory-service model on and off; 4 KiB and 2 MiB pages) with no bound above its simulation, the
  nearest at 0.997 of it. The seventeen one-core kernels of the project's recheck: every bound
  under its simulation (0.38 to 0.95 of it).
- The three decode kernels of the recheck at `ring` (60 cores, two threads each), run again with
  0.5.1 and no `--max-seconds`: the figures of 0.5.0 to the last digit (102.8, 161.9 and 78.7 GB/s)
  in 2 min 51 s, 2 min 31 s and 4 min 11 s of host time, each now an estimate with its reason.
- Worker processes (`scripts/knc_model/jobs.py`, unchanged at 0.5.1): beside `test_v05_jobs`, a
  randomized run outside the suite at 0.5.0 (150 runs of 2 to 40 tasks on 2 to 5 processes, with
  failing tasks, abandoned runs and priorities) ended without a wrong or lost result.
- The card probes of the open card requests are not part of the skill. At 0.5.0 they built for the
  host and, with the project's compiler, for the Xeon Phi without a message, passed the project's
  instruction lint, and every mode ran on the host in emulation. Request 16 (new) has no probe:
  its kernels belong to the project. Nothing ran on a card.

## Red before green (0.5.1)

`tests/test_v051_fixes.py` (31 tests) has one class for every finding of the project's recheck of
0.5.0; `CHANGELOG.md` names the tests beside each fix (K36 to K40, D07, D09). In a copy of the released
0.5.0 (its engine and its documents) with this module added, 25 of the 31 tests fail. The six that
pass there are meant to: four pin what must not change (the cost of a first-level hit, the memory
term where only demand misses fetch, a bound that stays useful with hints, the bound for memory
operands behind first-level hints), and two hold the engine to what it already did (three and
four threads per core and a raised core clock are estimates).

- `TestBoundNeverAboveSimulationOnColdLines` (10 tests): the memory term of `bounds` against the
  simulation of the same kernel over twelve shapes of cold stream, the counts it reports, and what
  it must not count (lines a costed call touches, a read the model does not hold for its line, a
  line a no-read store wrote, a line declared warm).
- `TestAReadWaitsForItsLine` (5 tests): an instruction with a memory operand waits for a line that
  is on its way and for a first-level TLB miss, as a plain load does.
- `TestATruncatedRunSaysSo` (6 tests): the wall time a run gets when none is given, and what a run
  that any limit ended says in its message, its result, its summary and the row of a batch.
- `TestAKernelThatComputesIsNotAProbeRow` (5 tests): the work per line a run states, the limit of
  the read scope, and the reported comparisons on record as not like for like.
- `TestWhatIsOutsideEveryScope` (5 tests): what the engine and the documents say about three and
  four threads per core, a raised core clock, and the card requests that cover them; and that
  `README.md` says what the twin is for and what it cannot do, the clocks it simulates among them.

## Red before green (0.5.0)

Every fix of 0.5.0 has a test that failed before the fix; `CHANGELOG.md` names it beside each issue
(K01 to K35, A01). The four new modules hold them:

- `tests/test_v05_fixes.py` (61 tests): result class of `schedule`, hint classes, the two request
  limits, prefetcher training and streams, no-read stores, the load-after-store rule, memory latency
  without a TLB penalty, the adapter's unit of work, the card bound from one-core streams, cases
  whose local tables are absent, the shape bookkeeping of the profile, no host path in any file,
  data directives after a tab, the eight-lane completion mask, expected memory of sixteen quadwords,
  the integer multiplier, warm lines that do not fit their cache sets, the stated extension of the
  store rule to lines from memory, the clock calls, one version statement and the right test
  counts in the documents.
- `tests/test_v05_card.py` (52 tests) and `tests/test_v05_multicore.py` (48 tests): the ring, the tag
  directories and their limit, the channel map and service times, write-out entries, the grant of a
  freed request entry, mirror cores, the builder that reproduces the bandwidth probe and the power
  demo, the result class and every condition of every scope, the steady-state window, card states,
  the report that holds every row to the class the engine gave it.
- `tests/test_v05_jobs.py` (24 tests): how many processes a run uses, results in the order of the
  work, never more tasks at once than processes, a failing task, a worker that dies, and every
  command once in one process and once in several with the same numbers, texts and order.

## What the other suites cover

| module | what |
|---|---|
| test_fp | exact binary32 and binary64 arithmetic against independent oracles |
| test_functional | the functional interpreter: arithmetic and mask edge cases, wrong candidates, unknown instructions, alignment faults |
| test_asm | the GAS AT&T subset: accepted forms and rejections |
| test_timing | the core timing model: latency, issue spacing, contexts, pairing, misses and hints, AGI, determinism, budgets |
| test_bounds | bounds on cases with independently known answers |
| test_extended | x87 stack semantics, swizzles, unpack and packstore, scatter, narrow registers, conversions, the compiler-output adapter, the TLB, prefetcher and memory sub-models |
| test_cli | commands end to end: statuses, exit codes, result fields, compare rules, native export, analytic scales |
| test_v03 | code layout and the front end, calls and stubs, the binary adapter, measured-run inputs, store and gather rules, the roll-up, the decision bar |
| test_wrf_forms, test_wrf_coverage, test_wrf_imports | the IMCI forms of the WRF hot loops, relocated switches and YMM conversions, calibration imports |
| test_x87_rounding | single rounding under x87 precision control |
| test_catalog_calibration | catalog replay, row conversion and reciprocal capture imports |
| test_native_emit, test_native_segments | the generated native request: legal mnemonics, labels, memory segments |
| test_sampling_loop, test_sampling_phases | loop sampling and the phases of a roll-up |
| test_scheduling_explorer | the scheduling methods and their limits |
| test_multicore_cli, test_multicore_protocol, test_multicore_usability | the entry point of the several-core scales, conservation of transactions, shared contention, usability contracts |

`tests/helpers.py` builds the synthetic kernels these tests use. Passing them means the engine does
what this skill specifies; how far that agrees with the card is stated only in the two validation
documents.
