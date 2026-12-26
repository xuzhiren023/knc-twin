# knc-twin

A software twin of the Intel Xeon Phi coprocessor of the Knights Corner generation (x100 family,
IMCI instruction set), packaged as an Agent Skill and a Claude Code plugin. It runs kernels
exactly, predicts their cycles from one hardware thread to the whole card, computes lower bounds
and compares instruction schedules, all without a card. It needs Python 3.8 or later and nothing
else.

It is a research tool from the [GCC-KNC project](https://github.com/xuzhiren023/gcc_knc), where it
ranks compiler and code changes before they are measured on hardware. The twin ranks changes; the
card decides.

## What it does

- **Functional execution** of a supported subset of IMCI vector, x87 and scalar instructions,
  checked exactly against expected outputs.
- **Timing** of one core with one to four hardware threads: instruction pairing, first- and
  second-level caches, the hardware prefetcher, software prefetch hints and memory latency,
  calibrated on microbenchmarks measured on a Xeon Phi 7120P.
- **Several cores**: up to eight cores simulated in detail on the card's ring, 64 tag directories
  and 16 GDDR5 channels. The other cores repeat their traffic, which gives a whole-card figure.
- **Bounds and schedules**: trace and loop lower bounds, a reorder search for small blocks, a
  schedule explorer, comparison of candidates, program roll-ups.
- **Adapters** from GCC assembly output and from disassembled binaries.

## When to use it

For engineers and coding agents who tune code for a Knights Corner card and want an answer
before, or without, time on the card:

- **Rank variants** of a hot function or loop as compiled: simulate each with the same profile
  and scenario and compare the cycles (`simulate`, `compare`, `batch`).
- **Find what binds a loop**: issue slots and pairing, a dependency chain, x87 serialization,
  cache misses, prefix decode. The result names the limiting constraints.
- **Ask how fast a region could run at best** (`bounds`), before effort goes into it.
- **Check results**: a kernel's outputs against expected outputs, exactly (`functional`).
- **Search instruction orders** of a small block and export the best one as assembly
  (`schedule`).
- **Estimate memory-bound code on many cores**: read streams on the whole card, inside the
  validated scopes (`simulate --scale unit|ring`).
- **Get a program-level figure** from region results and measured time shares (`rollup`), and
  the request for the card measurement that settles a close call (`prepare-native`).

An agent follows [SKILL.md](skills/knc-twin/SKILL.md): it fixes the workflow and the reporting
rules. Every number carries a class (bound, estimate or forecast), and a status other than `ok`
is the answer, not something to work around.

## What it cannot do

- **Replace the card.** Simulated cycles are model results, never measurements. Final speed
  numbers come from a run on the card.
- **Run a program.** It is not a system emulator: no operating system, system calls, files, MPI
  or shared-memory processes. At about 20,000 simulated instructions per second it covers
  functions and loops, not an application run.
- **Simulate another processor.** Knights Corner only (x100 family, IMCI): not Knights Landing,
  not AVX-512, not any other x86 processor.
- **Simulate an overclocked card.** The twin simulates the card at its stock clocks. The default
  profile is 1.238 GHz with Turbo off and ECC on; Turbo on (1.333 GHz) and ECC off are measured
  states that an overlay selects. A raised reference clock has no profile and no measurement.
- **Speak for another card with confidence.** Every comparison row is from one Xeon Phi 7120P. A
  7120A gave tests of single instructions only and has no row, so a figure for it is an estimate; the 3120 and 5110P profiles are transfers
  and always give estimates.
- **Execute every instruction.** It supports a subset of IMCI, x87 and scalar instructions and
  stops with `unsupported` on anything else. The cost of a lock prefix and of a fence is
  unmeasured: a region that executes one stops with `missing_parameter`.
- **Forecast every several-core case.** At most eight cores are simulated in detail; the others
  repeat their traffic. A forecast with a tolerance exists only inside four scopes. Outside them
  the result is an estimate: three or four threads per core, a kernel that computes on what it
  reads, more than eight cores on a memory channel, stores by several cores, 4 KiB pages. Kernels
  in which one thread writes a line that another reads or writes, atomics, fences and scatter are
  refused at these scales.
- **Judge numerical quality.** It checks that outputs equal the expected ones on the inputs
  given; it does not say whether an application's answer is accurate enough.

## How far to trust it

Every result carries a class: conditional bound, unvalidated scenario estimate, or calibrated
forecast. A forecast is given only where the twin was compared with the card:

| What | Compared with | Result |
|---|---|---|
| One core, compiled loops held out from calibration | 97 measured rows | median error 3.2%, largest 17.9%; right winner in 27 of 27 pairs |
| One core, characterization catalog | 119 measured rows | held-out rows: median error 0.9%, 0.4% and 1.6% at one, two and four threads, largest 18.2% |
| Several cores | 140 measured rows | 76 inside a stated scope (tolerances 5% to 11%), 28 used for calibration, 36 outside every scope and listed with their errors |

The several-core comparison is in-sample: every row was on file while the model was built, so the
tolerances are an envelope and not a guarantee for a new case. Outside the stated scopes the twin
can be far off: +35% on reads with more than eight cores on one memory channel, +28% on no-read
stores by many cores, -60% on a read latency beside storing cores. A result there says that it is
an estimate and why. The scopes, the tolerances and
every row are in [SKILL.md](skills/knc-twin/SKILL.md),
[references/validation.md](skills/knc-twin/references/validation.md) and
[references/card-validation.md](skills/knc-twin/references/card-validation.md).

## Install

In a Claude Code session:

```text
/plugin marketplace add xuzhiren023/knc-twin
/plugin install knc-twin@knc-twin
```

From a shell:

```text
claude plugin marketplace add xuzhiren023/knc-twin
claude plugin install knc-twin@knc-twin
```

As a plain skill, copy `skills/knc-twin/` to `~/.claude/skills/knc-twin/`. Without Claude:

```text
python skills/knc-twin/scripts/knc_twin.py capabilities
python skills/knc-twin/scripts/knc_twin.py simulate skills/knc-twin/fixtures/saxpy_loop.json
python skills/knc-twin/scripts/knc_twin.py selftest
```

`selftest` runs the bundled tests: 526 of them, two to three minutes on six processors.

## What it touches

The twin runs locally and offline. It opens no network connection and collects nothing; it reads
the files you give it and writes results to an output folder (`knc-twin-runs/` unless you name
one). It starts another program only on request: a disassembler for the binary adapter, and a
compiler for the optional host check of a native bundle. An input file from somebody else can name
local files for it to read: see [SECURITY.md](SECURITY.md) before you use one.

## The guide plugin

[knc-twin-guide/](knc-twin-guide/) is a second, text-only plugin: the model, the parameters and
the validation record as one skill, with no program in it. It is for plugin directories that take
programs only from verified publishers, and for reading about the twin without installing it. The
marketplace above offers it as `knc-twin-guide`. Its reference documents are copies of those in
`skills/knc-twin/references/`: `tools/make_guide.py` rewrites them, and with `--check` it reports
a stale copy or a rule of such a directory that the folder breaks.

## Status

Version 0.5.5. All measurements come from one Xeon Phi 7120P, but for two tests of instructions on a 7120A: one conversion
(0.5.4), and packing stores, unpacking loads and bit counts (0.5.5). Not compared with a card at all:
lines that move between cores, 4 KiB pages, a raised clock, and the 7120A, 3120 and 5110P cards.
The open measurements are named in `references/validation.md`, and
[CHANGELOG.md](skills/knc-twin/CHANGELOG.md) lists every change. The documents cite
`LEAD-REQUEST.md` for measurements still to be made: that file is the GCC-KNC project's internal
work list and is not part of this distribution.

## Licence

Apache License 2.0 ([LICENSE](LICENSE)). Third-party material and its terms:
[THIRD-PARTY.md](skills/knc-twin/THIRD-PARTY.md).

Intel and Xeon Phi are trademarks of Intel Corporation or its subsidiaries. This project is not
affiliated with Intel.
