---
name: knc-twin-guide
license: Apache-2.0
description: Guide and reference for knc-twin, the software twin of the Intel Xeon Phi Knights Corner coprocessor (KNC, x100 family, IMCI). Use for questions about Knights Corner performance, to plan or judge an optimization for the card, and to prepare for or read a knc-twin simulation. Holds the performance model, every parameter with its source, and the record of how far the predictions agreed with a real card. Text only; the simulator is a separate program.
---

# knc-twin guide

knc-twin is an open-source simulator of the Intel Xeon Phi coprocessor of the Knights Corner
generation (x100 family: 7120, 5110P, 3120; in-order cores with four hardware threads, x87 and
the IMCI vector instructions). It executes kernels exactly and predicts their cycles from one
hardware thread to the whole card. This skill is its guide: the model, the parameters and the
validation record, as text. It holds no program.

## 1. Find out whether the simulator is here

Do this first, and say which case applies.

1. A skill named `knc-twin` is available in this session. That is the simulator's own skill. Use
   it for every step that executes or times code and follow its instructions; use this guide for
   background.
2. The user has the project's repository on disk. The simulator's instructions are the file
   `SKILL.md` under `skills/knc-twin/` in that repository, and its entry point is
   `scripts/knc_twin.py` beside it (Python 3.8 or later, standard library only). Read that file
   and follow it.
3. Neither. The simulator is not installed. Say so in one sentence. It is published under the
   Apache License 2.0 at https://github.com/xuzhiren023/knc-twin, and the installation
   instructions are on that page. Do not fetch or install it on your own initiative. Go on with
   what section 2 supports, and call every figure you derive an analytic estimate.

## 2. What this guide supports without the simulator

- **Explain the machine and the model.** `references/architecture-model.md` covers one core:
  issue and pairing, x87, the caches, the hardware prefetcher, software hints, memory latency.
  `references/multicore-design.md` covers several cores: the ring, the tag directories, the
  memory channels and the card states (Turbo, ECC).
- **Look up a parameter.** `references/parameters.md` gives every value with its status
  (measured, derived, documented or assumed), its source and its uncertainty.
  `references/sources.md` lists the documents and what each one supports.
- **Say how far a simulation of a case could be trusted.** `references/validation.md` holds the
  one-core record (held-out compiled code, the decision bar, the misses that are still open) and
  `references/card-validation.md` every several-core row against the card.
- **Reason about limits.** `references/bounds.md` defines the lower-bound terms and what each
  assumes. `references/analytic-scales.md` gives the pair and card formulas.
- **Relate the model to the compiler.** `references/gcc-pipeline-mapping.md`.

An analytic estimate made from these documents states its inputs (counts of operations, bytes
moved, the latencies taken from the parameter document), shows the arithmetic, and says that
nothing was simulated or measured. Never present it as a simulation result.

## 3. How far to trust a simulation

Every result of the simulator carries a class: `calibrated_forecast` (inside a validated scope,
with a tolerance), `unvalidated_scenario_estimate` (everything else that was simulated; the result
names the reason) or `conditional_bound` (a lower bound under listed assumptions).

One core, one to four hardware threads: validated on compiled code that was held out from
calibration. Over 97 held-out rows the median error is 3.2% and the largest 17.9%, and the twin
named the right winner in 27 of 27 pairs measured more than 5% apart. `references/validation.md`
lists the validated shapes and the open misses.

Several cores (up to eight cores simulated in detail on the ring of the 7120, with 64 tag
directories and 16 GDDR5 channels; the other cores repeat their traffic): compared with 140
measurements on one Xeon Phi 7120P. 76 rows agree inside a scope, 28 fixed a parameter or chose a
rule and count for nothing, 36 are outside every scope. The scopes, all with 2 MiB pages:

| scope | conditions | tolerance | rows; median and largest error |
|---|---|---|---|
| one core | one or two threads that read or store whole lines in address order, any hints; Turbo on, ECC on | 10% | 11; 2.5%, 9.3% |
| reads by several cores | threads that only read: streams with software hints and at most 13 instructions for every line from memory (the compared loops have 5.8 to 12.2); 2 to 16 or 48 to 60 cores, one or two threads per core, at most eight cores on a channel; Turbo on with ECC on, or Turbo off with ECC off; 60 cores with Turbo on and ECC off | 11% | 46; 3.7%, 9.3% |
| read latency | a dependent load from memory on core 29 or 59 (the two measured cores), card idle or beside a read load of the scope above; Turbo on, ECC on | 6% | 18; 1.6%, 5.9% |
| arithmetic on every core | no memory traffic: the core model's figure times the core count | 5% | 1; 2.0% |

Four cases are outside every scope however a run is set up:

- **Three or four threads per core.** The scopes end at two. On file with four: +18% and +5% on
  the two memory rows of the power demo (no hints). Reported by the project and not rows of the
  record: its inference kernels on 59 cores with four threads each were 4% to 14% from the card,
  one-row tiles slower in the twin and wider tiles faster.
- **A kernel that computes on what it reads, on more than one core.** The read scope was compared
  with threads that only read, so it ends at 13 instructions for every line from memory. Decode
  kernels with 16 to 17 were 17% and 25% to 32% below, and 2% to 8% above, card rates reported
  for later builds: not like for like, so neither misses nor agreement.
- **A raised core clock.** The profiles describe the card at 1.238 GHz and, with Turbo, at
  1.333 GHz. Nothing was measured at a raised reference clock, so an overclocked card is not
  simulated.
- **Another card.** Every comparison row is from one Xeon Phi 7120P; a 7120A gave tests of single
  instructions only. Applied to a 7120A (the same
  part with a fan) a forecast is an estimate until rows from that card agree. The 3120 and 5110P
  profiles are transfers and always give estimates.

Where the card was measured outside the scopes the twin was: +15% on 30 cores walking their
blocks (17 to 47 cores); +3% to +35% with more than eight cores on one channel; -15% to +28% on
no-read stores by several cores; -16% to +31% with readers beside writers; -60% on the read
latency beside stores. Not compared with a card at all: lines that move between cores, a read
latency from a core other than 29 and 59, one core or latency with ECC off, Turbo off with ECC
on, 4 KiB pages.

The several-core comparison is in-sample: every row was on file while the model was built, and
the tolerances are the envelope of the rows that agree, not a guarantee for a new case.

## 4. What the simulator covers

- **For**: ranking compiled variants of a hot function or loop before time on the card; finding
  what binds (issue slots, a dependency, x87 serialization, misses, decode); lower bounds;
  checking that a candidate computes the same result; turning measured time shares into a
  predicted change of a program-level figure.
- **Not for**: replacing a run on the card. It is not a system emulator: no operating system,
  system calls, files, MPI or shared-memory processes, and no whole-program execution. At about
  20,000 simulated instructions per second it covers functions and loops, not an application run.
- **Clock and card**: every comparison row is from one Xeon Phi 7120P, and the simulator covers that
  card at its stock clocks: 1.238 GHz with Turbo off and ECC on by default, Turbo on (1.333 GHz)
  and ECC off as measured card states. An overclocked card has no profile and no measurement: a
  figure for one, or for another card, is an estimate at best.
- **Only Knights Corner**: not Knights Landing, not AVX-512, not another x86 processor. It
  supports a subset of the IMCI, x87 and scalar instructions and stops on anything else.
- **Inputs**: a whole function or loop as built, from an object file, a linked executable or
  compiler assembly, with the data of the measured run.
- **Refused**: at several-core scales, kernels in which one thread writes a line that another
  thread reads or writes, atomics, fences and scatter. A parameter without a measurement or a
  sourced prior stops a run; nothing gets a silent default.

## 5. Rules that always hold

- Simulated cycles are model results, never measurements. The twin ranks changes; the card
  decides.
- Report a forecast with its tolerance and conditions. Report an estimate as a direction with
  its reason, never as a bandwidth or a speedup figure.
- Do not choose between variants that are predicted closer together than the validated error
  for that kind of code.
- Keep apart: functional results, timing predictions, bounds, analytic estimates and
  measurements from a card.
- When the code uses something the model does not support, say that it is unsupported. Do not
  approximate it silently.

## 6. About the reference documents

They are copies of the simulator's own documents at version 0.5.5. Files they name under
`scripts/`, `profiles/`, `fixtures/`, `tests/` and other `references/` documents are in the
project repository. `LEAD-REQUEST.md`, which they cite for measurements still to be made, is the
GCC-KNC project's internal work list and is not published.

Intel and Xeon Phi are trademarks of Intel Corporation or its subsidiaries. This project is not
affiliated with Intel.
