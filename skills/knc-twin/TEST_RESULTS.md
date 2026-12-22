# Test results, knc-twin 0.5.0

Status on 2026-12-22 (host: Windows 11, Python 3.12, 48 logical processors). These are model tests
and checks against independent oracles. They are not validation against hardware: that is
`references/validation.md` for one core and `references/card-validation.md` for several cores.

## Runs on the final engine (2026-12-22)

- `python scripts/knc_twin.py selftest`: 429 tests, 0 failures, 0 errors, 2 skipped; 2 min 11 s to 3 min 22 s on
  six processes (`--jobs 6`) and 7 min 1 s in one (`--jobs 1`), with the same counts.
  Per module: test_asm 4, test_bounds 11, test_catalog_calibration 8, test_cli 19, test_extended 22,
  test_fp 13, test_functional 15, test_multicore_cli 8, test_multicore_protocol 8,
  test_multicore_usability 3, test_native_emit 10, test_native_segments 2, test_sampling_loop 5,
  test_sampling_phases 3, test_scheduling_explorer 10, test_timing 22, test_v03 49, test_v05_card 52,
  test_v05_fixes 63, test_v05_jobs 24, test_v05_multicore 48, test_wrf_coverage 9, test_wrf_forms 15,
  test_wrf_imports 3, test_x87_rounding 3.
- The two skips, each with the reason it prints:
  - `test_native_emit.NativeEmit.test_generated_two_context_program_is_k1om_legal` checks the
    generated program for the mnemonics a K1OM assembler refuses and then skips its build and lint,
    because no K1OM compiler sits where it looks (beside the skill, inside the project). For this
    version the two steps were done by hand with the project's compiler (GCC-KNC 16.2.0-5) and its
    instruction lint: the generated program builds and the lint passes.
  - `test_native_emit.NativeEmit.test_phiweather_kernel_has_no_empty_memory_operands` needs a
    PhiWeather kernel that is not part of the skill.
- `examples/run_examples.py` (`examples/RESULTS.md`): 41 commands, 34 ok and 7 with the intended
  non-ok status and exit code (functional_mismatch 6, needs_parameters 7, unsupported 3,
  missing_parameter 4 twice, budget_exhausted 5, incompatible 8).
- `tests/trial/knc_trial.py`: 16 of 16 cases convert and check as recorded.
- The gcc_knc repository's regression test for the twin (`tests/regress/test_knc_twin.py` there,
  with `KNC_TWIN_ROOT` at this copy and `KNC_TWIN_HELDOUT=1`): the suite and the 16 trial cases
  pass, and 13 of the 15 case directories reproduce their `prediction.json` exactly (22 minutes in
  one process). The other two, `w11-div10` (six rows) and `w11-rcp23`, need reciprocal words
  captured on the card, local files that are not on this host; they are skipped with that reason
  (K19), and the repository's test counts a skipped variant as a failure. The installed 0.4.0 fails
  the same two cases for the same reason.
- `scripts/validate_heldout.py --cases tests/heldout_native --record` with the characterization
  catalog: 266 rows in 5 min 46 s on six processes (22 min 29 s in one). The record made after the
  last engine change equals the one before it row by row. Figures: `references/validation.md`.
- `scripts/validate_card.py --out DIR`: the 140 rows in 22 min 22 s on five processes (25 min 9 s
  on six beside other work), and `--mode check` for the six check rows in 2 min 8 s. This is the
  run after the last engine change; every figure equals the run before it. `--report DIR
  --write-doc`: 76 rows inside a scope, 28 calibration rows, 36 outside every scope; no row
  undeclared, missing or stale. Figures: `references/card-validation.md`.
- Worker processes (`scripts/knc_model/jobs.py`): beside `test_v05_jobs`, a randomized run outside
  the suite (150 runs of 2 to 40 tasks on 2 to 5 processes, with failing tasks, abandoned runs and
  priorities) ended without a wrong or lost result.
- The card probes of the open card requests are not part of the skill. They build for the host and,
  with the project's compiler, for the Xeon Phi without a message, pass the project's instruction
  lint, and every mode ran on the host in emulation. Nothing ran on a card.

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
