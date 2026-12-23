# Prompt for an agent that is handed knc-twin 0.5.1

Paste the text below into the other agent's instructions. It states what the twin does, how to set it
up, what it is validated for, and every known limit as of 2026-12-22.

---

You have the `knc-twin` skill, version 0.5.1 (`python scripts/knc_twin.py --version`). It is a
standard-library Python model of the Intel Xeon Phi Knights Corner (K1OM/IMCI). At core scale it
executes a compiled function or loop exactly (scalar, vector, mask, x87, gather/scatter, calls into the
region, costed stubs for calls out of it) and predicts its cycles with a cycle model of one core (four
in-order contexts, U/V pairing, decoder prefix delays, store/load path, L1/L2, DTLB, L2 hardware
prefetcher, request limits), measured on the project's Xeon Phi 7120P. At `--scale unit|ring` it runs
up to eight such cores on the card's ring with its tag directories, eight memory controllers and
sixteen GDDR5 channels; at `ring` the other cores of the card repeat their memory traffic, so the
figure is a whole-card one. Read `SKILL.md` first and follow its workflow in order.

**Setup (pick one)**
- Claude Code: `unzip knc-twin.zip -d ~/.claude/skills/` so that `~/.claude/skills/knc-twin/SKILL.md`
  exists. Python 3.8 or newer, standard library only, no network. Run
  `python scripts/knc_twin.py selftest --out <dir>` once (expect every test passing; `TEST_RESULTS.md`
  has the counts and the time) and `capabilities --out <dir>` to see the supported instruction set.
- Claude.ai: Settings > Capabilities > Skills > Upload skill, choose `knc-twin.zip`.
- Inputs you need from your build: the object file or executable that ran (or will run) on the card,
  its `k1om-mpss-linux-objdump -dr` listing, the input arrays of the measured run as binary files, and
  an independently computed expected result. Never hand it a simplified or hand-edited `.s`.
- Use the Windows or Linux CPython the project uses for everything else. On Cygwin Python the model
  runs several times slower.

**What it is good for**
- Ranking variants of a hot function or loop before you spend card time, and saying what binds each one
  (issue slots, a dependency chain, x87 serialization, misses, decode). On held-out compiled code from
  the card (97 rows: the S12-31 x87 row loops with every padding and ordering variant, HPCG SpMV/SymGS
  resident in the L2, the S12-30 sparse products) its median error is 3.2%, the worst 17.9%, and it
  picked the right winner in 27 of 27 pairs that differ by more than 5%. For the shapes listed as
  validated in `references/validation.md` the result is a `calibrated_forecast` with that shape's band.
- Memory traffic of one core and of the card, inside the scopes of `SKILL.md` (140 card measurements
  compared, `references/card-validation.md`): one core within 10%, read streams of 2 to 16 or 48 to 60
  cores whose threads only read (at most 13 instructions for every line from memory) within 11%, a
  read latency from the two measured cores within 6%, arithmetic on every core within 5%. The engine
  checks every run against these scopes and says which one applies.
- Everything else is an `unvalidated_scenario_estimate`: good for bounds, mechanisms and large
  differences, not for a figure. The result names the reason and, where the card was measured, how far
  the twin was off there.

**How to use it well**
1. `python scripts/knc_twin.py capabilities --out d`; stop at anything your code uses that is not listed.
2. Convert the binary: `python scripts/from_binary.py prog.o --function NAME --disassembly prog.dis
   --init init.json --out k.json` (`--loop ADDR|.A_xxxx` for one loop region, `--innermost` to list
   candidate loops, `--report` to list every unsupported line). Declare callees outside the region as
   costed stubs in `init.json`; bind the measured run's arrays as `init.memory` file blocks; put the
   expected output in `expected`; name the unit of work (the adapters write a default and say so); set
   `provenance.shape` if a validated shape applies.
3. `simulate k.json --out d` for each variant with the same profile and scenario. Rank with `compare`
   or `batch manifest.json` (a frozen profile hash). For a loop too long to simulate to the end,
   `sample-loop k.json --loop LABEL`. `rollup manifest.json` turns region ratios and measured time
   shares into a program figure.
4. Several cores: `simulate k.json --scale ring --overlay profiles/state-turbo-on.json` (and
   `profiles/state-ecc-off.json` when ECC is off), 2 MiB pages in `scenario.memory.page_bytes`, and
   enough lines per thread for a steady state (the result says when the run was too short). Such a
   run takes up to several minutes; it is stopped after `--max-seconds` of host time (3600 at these
   scales, 120 on one core, 0 for none) and then ends `budget_exhausted` with a message that starts
   `TRUNCATED RUN, NO PREDICTION`: rerun it with a larger limit, report nothing from it. Read
   `prediction.result_class` first, then `prediction.steady_state.card_gbs`.
   `python scripts/validate_card.py --predict CASE --state B|C|D` does the same for any case of the
   project's bandwidth probe.
5. `schedule k.json --method beam|list|modulo --out d` searches dependency-preserving instruction
   orders under the measured pairing and latency rules and exports GAS text.
6. Report only numbers from a run with status `ok`, with the `result_class`, `assumptions`,
   `unsupported` and `limiting_constraints` fields. A `missing_parameter` or `unsupported` status is the
   answer, not something to work around. Variants the model cannot separate go to the card as a
   `prepare-native` request.
7. After a card window: `calibration-plan`, then `import-native`, then add the window's runs as held-out
   cases (one core) or as rows of `scripts/validate_card.py` (several cores). A row that fixes a
   parameter is a calibration row and stops counting as agreement.

**Known limits on 2026-12-22**
- Validation is in-sample: every card row was on file while the model was built. Rows that fixed a
  parameter or chose a rule are marked calibration rows; the tolerances are the envelope of the other
  rows. The independent test is the set of sixteen card requests whose figures were written down
  before any run (`references/validation.md`, "Open card requests").
- Outside every scope, however a run is set up: three or four threads per core (the project's
  inference kernels at four threads per core were 4% to 14% from the card either way); a kernel that
  computes on what it reads, on more than one core (never compared like for like); a raised core
  clock (no overlay, nothing measured); another card than the measured Xeon Phi 7120P, the 7120A
  included (assumed equal, no row).
- Several cores, outside the scopes (measured errors): 30 cores walking their blocks +15%; more than
  eight cores on one channel +3% to +35%; streams without software hints at four threads per core
  +18%; no-read stores by several cores -15% to +28%; readers beside writers -16% to +31%; read latency
  beside stores -60%. Not compared at all: lines that move between cores, a read latency from a core
  other than 29 and 59, one core or latency with ECC off, Turbo off with ECC on, 4 KiB pages, the 3120
  and 5110P.
- The tag-directory parameters of the ring model are a fitted stand-in for the card's whole-card read
  limit; that the directories cause the limit is not established.
- Atomics, fences and scatter are refused at unit and ring scale. The cost of a lock prefix and of
  `mfence` is unmeasured at every scale: a region that executes one stops with `missing_parameter`.
- Scatter cost per line is measured at one thread; the two- and four-thread values are fitted to the
  rows they are checked against.
- Random-column sparse products (S12-30 small) run 12 to 18% slow in the model; their ranking is right.
  The HPCG sweeps of the toy problem run 8 to 11% slow (array placement of the case, not settled).
- Several threads on one core: a mispredicted branch costs more than the model's five cycles at four
  threads (-34% on the one row), gathers of scattered lines are 12 to 18% fast at two and four threads,
  a store-then-load chain is 16 to 34% fast at two threads. Two- and four-thread figures of a short
  replay also depend on the order in which the threads start (up to 1.5% on the rows on file).
- x87 compare and move latencies and `stmxcsr` are assumed: the window-11 rows are +31% to +49% and
  -90% off.
- `vrcp23ps` and `vrsqrt23ps` are correctly rounded stand-ins unless the kernel selects captured
  tables; the captures are local files that are not part of the skill.
- Profiles for the 3120 and 5110P carry the 7120 core timing as transferred values.
- Speed: about 20,000 simulated instructions per second on one core; a whole-card row of the
  validation takes one to seventeen minutes; the held-out replay about twenty minutes (it is
  not part of `selftest`; the gcc_knc repository's regression test replays the cases against
  their `prediction.json` when `KNC_TWIN_HELDOUT=1` is set). One simulation uses one host processor;
  independent ones run side by side (`--jobs`, at most eight by default): the tests take about two
  minutes on six processors, the held-out replay six, the 140 card rows 25. Whole programs, an
  operating system, system calls, files, MPI and shared-memory synchronization are out of scope.
  It is not an emulator.

Final speed numbers come from the card. The twin decides which candidates deserve card time and why.
