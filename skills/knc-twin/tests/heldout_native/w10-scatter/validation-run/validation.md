# Held-out validation against the characterization microbenchmarks

Generated 2026-11-16T15:14:19Z. Profile card-7120-measured (hash 2058f0ec2d80...). line_tracking cold memory with the default sub-models: TLB, L2 hardware prefetcher and memory service modeled

## Error statistics (per thread count)

| rows | n | median abs err % | worst abs err % | within 15% | within 30% | mean signed err % |
|---|---:|---:|---:|---:|---:|---:|

## Ranking reliability

0 of 0 measured pairwise orderings (within groups, measured difference > 3%) reproduced: reliability None.

| group | agree | pairs | disagreements (a, b: measured -> predicted) |
|---|---:|---:|---|

## Rows

| test | class | status | measured 1/2/4 | predicted 1/2/4 | err % 1/2/4 | predicted without HWP 1/2/4 | limiting (1 thread) |
|---|---|---|---|---|---|---|---|

- predicted = slope of completion cycles between 2 and 4 rounds, divided by 32 units per round; TSC ticks and core cycles are treated as equal (0.5% difference on this card)
- footprints that fit L1 (L2) with all active threads are declared warm in L1 (L2) because the driver measures a warm steady state; larger footprints start cold
- the kernel catalog was regenerated from tests/bench/knc-char/kernels.py; S8-07 additions shift kernel indices but the measured S6-03 bodies are the same templates
- calibration rows set a parameter of the profile and are excluded from the held-out statistics
- every prediction is a model output; the measured column is native
- compiled rows (tests/heldout_native/<case>/) come from the binaries and objects that ran on the card, with code layout; seconds converted with card.clock_hz 1.238 GHz; variants marked 'calibrates' in a case.json set a model rule and are calibration rows; each prediction is recorded in the case's prediction.json
- decision bar (compiled held-out rows only): median absolute error at most 10%, right winner in at least 90% of within-group pairs measured more than 5% apart, at least 50 loops
