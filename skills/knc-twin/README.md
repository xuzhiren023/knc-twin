# knc-twin

A portable functional and timing twin of the Intel Xeon Phi Knights Corner (K1OM / IMCI): one
core in detail, up to eight cores on the 7120's ring with its tag directories, memory
controllers and GDDR5 channels (`--scale unit|ring`), and analytical pair and card scenario
models. Packaged as a Claude skill. Python 3.8+, standard library only.

## Use it for

For engineers and coding agents who tune code for a Knights Corner card and want an answer
before, or without, time on the card:

- **Ranking variants** of a hot function or loop as compiled: simulate each with the same
  profile and scenario and compare the cycles (`simulate`, `compare`, `batch`).
- **Finding what binds a loop**: issue slots and pairing, a dependency chain, x87
  serialization, cache misses, prefix decode. The result names the limiting constraints.
- **Bounds**: the fewest cycles a region can take under the model (`bounds`), before effort
  goes into it.
- **Checking results**: a kernel's outputs against expected outputs, exactly (`functional`).
- **Instruction orders**: a search over the orders of a small block, exported as assembly
  (`schedule`).
- **Memory-bound code on many cores**: read streams on the whole card, inside the validated
  scopes (`simulate --scale unit|ring`).
- **A program-level figure** from region results and measured time shares (`rollup`), and the
  request for the card measurement that settles a close call (`prepare-native`).

An agent follows `SKILL.md`: it fixes the workflow and the reporting rules. Every number carries
a class (bound, estimate or forecast), and a status other than `ok` is the answer, not something
to work around.

## Not for

- **Replacing the card.** Simulated cycles are model results, never measurements. Final speed
  numbers come from a run on the card.
- **Running a program.** It is not a system emulator: no operating system, system calls, files,
  MPI or shared-memory processes. At about 20,000 simulated instructions per second it covers
  functions and loops, not an application run.
- **Another processor.** Knights Corner only (x100 family, IMCI): not Knights Landing, not
  AVX-512, not any other x86 processor.
- **An overclocked card.** The twin simulates the card at its stock clocks. The default profile
  is 1.238 GHz with Turbo off and ECC on; Turbo on (1.333 GHz) and ECC off are measured states
  that an overlay selects (`profiles/state-turbo-on.json`, `profiles/state-ecc-off.json`). A
  raised reference clock has no profile and no measurement.
- **Another card, with confidence.** Every comparison row is from one Xeon Phi 7120P. A 7120A gave
  tests of single instructions only (0.5.4, 0.5.5) and has no row, so a figure for it is an estimate; the 3120 and 5110P profiles are transfers and
  always give estimates.
- **Every instruction.** It supports a subset of IMCI, x87 and scalar instructions and stops
  with `unsupported` on anything else. The cost of a lock prefix and of a fence is unmeasured: a
  region that executes one stops with `missing_parameter`.
- **Every several-core case.** At most eight cores are simulated in detail; the others repeat
  their traffic. A forecast with a tolerance exists only inside four scopes (`SKILL.md`).
  Outside them the result is an estimate: three or four threads per core, a kernel that computes
  on what it reads, more than eight cores on a memory channel, stores by several cores, 4 KiB
  pages. Kernels in which one thread writes a line that another reads or writes, atomics, fences
  and scatter are refused at these scales.
- **Numerical quality.** It checks that outputs equal the expected ones on the inputs given; it
  does not say whether an application's answer is accurate enough.

## What is in this folder

- `SKILL.md` — the skill entry point and workflow Claude follows
- `scripts/knc_twin.py` — CLI: capabilities, selftest, validate, functional, simulate, sample-loop, bounds, schedule, compare, batch, rollup, calibration-plan, prepare-native, import-native
- `scripts/from_binary.py` — binary adapter: K1OM object or executable plus its `objdump -dr` listing to a kernel with code layout, calls and returns (preferred)
- `scripts/from_gcc_s.py` — compiler-output adapter: GCC-KNC / GCC 5.1.1 assembly to kernel records, with a coverage audit
- `scripts/validate_heldout.py` — held-out validation of one core against the gcc_knc characterization catalog and compiled code
- `scripts/validate_card.py` — the several-core model against 140 card measurements (`--out`, `--report`), and its figure for a case nobody measured (`--predict`)
- `scripts/knc_model/` — engine (profiles, ISA table, exact FP, interpreter, cache scenarios, core timing, the ring model, bounds, analytic scales, native export)
- `profiles/` — hardware parameters with provenance (common rules; the measured x100 core layer; 7120 measured; the 7120 ring layer with its validated scopes; card-state overlays for Turbo and ECC; 5110P and 3120 with transferred core timing; synthetic demo; sensitivity overlays)
- `schemas/` — kernel, profile, result, native-measurement, analytic-params JSON schemas
- `fixtures/` — runnable example kernels (`make_fixtures.py`), real compiled functions (`fixtures/gcc/`, `fixtures/binary/`), the S12-30 gate candidate batch (`fixtures/batch/`) and a roll-up example (`fixtures/rollup/`)
- `tests/` — model tests and oracle checks (`selftest`); `tests/heldout_native/` holds the measured characterization tables, the compiled-code cases built from the binaries that ran on the card, and the comparison run
- `references/` — architecture model, the several-core design, input format and adapter, parameters, validation (one core, several cores, open card requests), bounds, analytic scales, calibration procedure, sources, GCC pipeline mapping
- `INSTALL.md`, `CHANGELOG.md`, `CAPABILITY_REPORT.md` (implemented vs not, coverage of real output, native time displaced), `AUDIT.md` (the 0.3 adapter audit), `TEST_RESULTS.md`, `examples/`

Quick start:

```bash
python scripts/knc_twin.py capabilities --out out/caps
python scripts/knc_twin.py simulate fixtures/saxpy_4ctx.json --out out/saxpy4
python scripts/knc_twin.py bounds fixtures/reduce_1acc.json --loop --out out/mii
python scripts/knc_twin.py bounds --scale card --params fixtures/card_params_stream.json --out out/card
```

Every run writes `result.json` and `summary.md` into its own output directory with engine
version, profile hash, input hash, scale, calibration status, functional-check status,
assumptions, unsupported features, limiting constraints and the exact invocation.

Independent simulations run side by side on the host's cores: `batch`, `rollup`, `selftest`,
`scripts/validate_card.py` and `scripts/validate_heldout.py` take `--jobs N|auto|max` (or the
environment variable `KNC_TWIN_JOBS`). The default uses the host's processors, eight at most, and
the results do not depend on the number of processes. One simulation is one sequential run.

Status: engine 0.5.5. `card-7120-measured` is built from the gcc_knc project's native
microbenchmarks on a Xeon Phi 7120P. One core: its predictions are compared with 119 measured
characterization rows and with compiled code from the binaries that ran on the card (S12-31 row
loops and HPCG kernels, S12-30 sparse products); `references/validation.md` gives the held-out
error, the ranking reliability and the decision bar (median error at most 10%, right winner in at
least 90% of pairs more than 5% apart, at least 50 compiled loops from five programs) with its
current verdict. Several cores: the ring model is compared with 140 card measurements
(`references/card-validation.md`); 76 agree inside a stated scope, 28 fixed a parameter or chose a
rule, 36 are outside every scope and listed with their errors. Every result carries a class:
conditional bound, unvalidated scenario estimate, or calibrated forecast for a validated shape or
scope. Simulated cycles are model results, never measurements; the twin ranks changes, the card
decides.

## Licence

Apache License 2.0 (`LICENSE`). Outside work that is here in compiled form, with its terms:
`THIRD-PARTY.md`. Intel and Xeon Phi are trademarks of Intel Corporation or its subsidiaries; this
project is not affiliated with Intel.
