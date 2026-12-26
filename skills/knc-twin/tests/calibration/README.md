# Calibration cases

Kernels whose native measurement isolates one model parameter (a dependent chain for a
latency, independent ops for a throughput, a cold stream for memory latency). Each case is a
kernel JSON here plus, once measured, its `measurement.json` (schema
`knc-twin.native-measurement/1`) and the `request.json` it answers.

One so far, a probe instead of a kernel JSON: `s18-277-packing/` tests the masked packing stores and unpacking loads against the
instruction manual and times `popcnt`, `lzcnt` and `tzcnt` (0.5.5, K51 and K52). It needs a K1OM compiler and a card; the
binary that ran was built with GCC-KNC 16.2.0, and this shorter line builds the same two files:

    k1om-mpss-linux-gcc -std=gnu99 -O2 -o probe.mic probe.c forms.s

`./probe.mic` runs on one core in a few seconds; exit 0 means that everything was as the manual says. `result-7120a.txt` is its
output. Without a card, `gcc -O2 -DHOST=1 probe.c` tests the probe itself and must pass; `-DHOST=2` puts the fault of 0.5.4 in
place of the instructions and must report differences.

The measured parameters in `profiles/card-7120-measured.json` were imported
from the gcc_knc project's own characterization binaries (S6-03, S8-01, S8-10, S8-12, S8-17;
job ids in the profile), not from kernels in this directory.

Candidates for the first requests (each isolates a parameter the model is uncertain about):

- `vector_load_to_use`: `vmovaps` load followed by a dependent `vaddps`, L1-resident, one thread
  (decides between the measured 12 and the documented 3 for `latency.vector_load_l1`).
- `dec_jnz_pairing`: a counted loop with `dec/jnz` vs `cmp/jne` (decides whether `dec/jnz`
  pairs like `cmp/jcc`).
- `fence_latency`: `lock addl` in a dependent chain (`latency.fence`, unknown).
- `l1_two_accesses_per_cycle`: paired scalar load + vector store (`l1.accesses_per_cycle`).

Procedure: `references/calibration.md`.
