# knc-twin guide

The guide and reference for [knc-twin](https://github.com/xuzhiren023/knc-twin), an open-source
software twin of the Intel Xeon Phi coprocessor of the Knights Corner generation (x100 family,
IMCI instruction set).

This plugin is text only. It holds one skill, `knc-twin-guide`, made of the simulator's
performance model, every parameter with its source, and the full record of how far the
predictions agreed with a real card.

## What Claude can do with it

- Explain how a Knights Corner core and the whole card behave: instruction pairing, x87, the
  caches and the hardware prefetcher, the ring, the tag directories and the memory channels.
- Look up a model parameter with its value, status, source and uncertainty.
- Say how far a simulated figure for a given case can be trusted, from the validation record.
- Make an analytic estimate and label it as one.
- Use the simulator when it is installed, and say so plainly when it is not.

## What it touches

Nothing by itself: the plugin contains no program, no script, no hook and no server, so it runs
nothing, sends nothing and fetches nothing. The skill tells Claude to use the simulator when you
have already installed it, and to say so when you have not. It never installs it.

## The simulator

knc-twin itself is a Python program with no dependencies. It executes kernels exactly, predicts
their cycles from one hardware thread to the whole card, computes lower bounds and compares
schedules. It is published separately under the Apache License 2.0 on the project page linked
above, and its installation instructions are there.

## What the simulator is for, and what it cannot do

It is for engineers and coding agents who tune code for a Knights Corner card: ranking compiled
variants of a hot function or loop before time on the card, finding what binds a loop, lower
bounds, checking results exactly, and estimating memory-bound code on many cores inside its
validated scopes.

It cannot replace the card, and it does not run programs: no operating system, files or MPI, and
functions and loops rather than application runs. It simulates Knights Corner only, at the
card's stock clocks (1.238 GHz by default, 1.333 GHz with Turbo); an overclocked card is not
simulated. It supports a subset of instructions and stops on anything else. On several cores it
gives a forecast only inside four scopes; three or four threads per core and kernels that
compute on what they read are outside them.

## How far to trust the simulator

| What | Compared with | Result |
|---|---|---|
| One core, compiled loops held out from calibration | 97 measured rows | median error 3.2%, largest 17.9%; right winner in 27 of 27 pairs |
| Several cores | 140 measured rows | 76 inside a stated scope (tolerances 5% to 11%), 28 used for calibration, 36 outside every scope and listed with their errors |

All rows of this table come from one Xeon Phi 7120P. The several-core comparison is in-sample, so its
tolerances are an envelope and not a guarantee for a new case. The twin ranks changes; the card
decides.

## Licence

Apache License 2.0 (`LICENSE`).

Intel and Xeon Phi are trademarks of Intel Corporation or its subsidiaries. This project is not
affiliated with Intel.
