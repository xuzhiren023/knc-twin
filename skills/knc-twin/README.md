# knc-twin

A portable functional and timing twin of the Intel Xeon Phi Knights Corner (K1OM / IMCI): one
core in detail, up to eight cores on the 7120's ring with its tag directories, memory
controllers and GDDR5 channels (`--scale unit|ring`), and analytical pair and card scenario
models. Packaged as a Claude skill. Python 3.8+, standard library only.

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

Status: engine 0.5.0. `card-7120-measured` is built from the gcc_knc project's native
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
