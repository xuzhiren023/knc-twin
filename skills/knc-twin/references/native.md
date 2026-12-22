# Native driver fences

## Identity mapped native images (T1-07)

Native requests preserve captured addresses, including pointer values stored in
stack and heap data. Page-round initialized and expected memory ranges and the
declared heap, merge overlapping or adjacent ranges, and split at the 32 MiB
segment cap. Each segment has an address, size and relative binary image file in
`request.json`. Zero-filled gaps stay within their segment; sparse ranges do not
allocate the intervening address space. Initial bytes are loaded before timing.

The driver reads `/proc/self/maps` before mapping each segment. A collision
produces an `invalid_input` diagnostic naming the segment and existing mapping,
then exits 7. Otherwise it uses `MAP_FIXED|MAP_PRIVATE|MAP_ANONYMOUS`: the card's
2.6.38 kernel does not support `MAP_FIXED_NOREPLACE`. This check assumes no
concurrent address-space changes during setup, before worker creation. There is
no relocating fallback. Unmappable captures remain invalid input. Code operands
and initialized registers use captured absolute addresses. `knc_twin_mem` is
only a pointer to the lowest segment; no large image lives in `.bss`.

The measurement must echo the request's segment table; import rejects a missing
or different table. Signal diagnostics report signal, fault address, instruction
pointer and phase (1 mapping, 2 setup, 3 body, 4 dump, 5 barrier/timing). A default
300 second alarm, configurable with `--timeout`, exits 124 with the phase on a
hang. `--reps 1` uses one timed group and one call without warm-up. Host smoke
uses this same driver and segment files in a temporary directory, optionally
under `ulimit -v` with `--limit-mb`; it does not execute the body. A pass checks
mapping, wrapper and driver integration, not kernel correctness.

The generated driver uses an empty inline assembly statement with a `memory` clobber after warm-up and timed kernel loops. This is a compiler barrier: it prevents the compiler from moving memory operations across the measurement boundaries. The kernel itself is emitted as assembly, so no hardware fence is needed to order its effects; the timing sequence only needs the compiler ordering constraint. A hardware fence would add overhead outside the measured kernel, and `mfence` is rejected by K1OM.

The build-and-lint test in `tests/test_native_emit.py` needs the Cygwin K1OM compiler and its `cygwin/bin` directory on `PATH`. Without it, `cc1.exe` can fail to load `cygmpc-3.dll`, and the test skips after its compiler probe; with it, the test builds and lints the generated ELF.

# Host smoke check

`prepare-native` also writes `host-smoke/kernel_host.S` and `host-smoke/driver_host.c`. These replace each generated kernel body with a stub and remove IMCI-only state dumps while preserving the generated wrapper and driver. The host driver is unchanged, including its segment mappings and image files; the host wrapper also saves rsi/rdi, callee-saved in the Windows x64 ABI that Cygwin uses but volatile on K1OM. Run `python tools/host_smoke.py <request-dir> [--gcc <path>] [--limit-mb MB]` to build and run the host program in a temporary directory with one repetition. Host smoke does not execute the body. A pass means no crash, hang, or mapping/driver failure; correctness mismatches are expected because the stub computes nothing. This checks mapping, wrapper and driver integration only. The generated files are shared by the script and the T1-08 host build test.
