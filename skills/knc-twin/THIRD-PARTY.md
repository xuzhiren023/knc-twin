# Third-party material

knc-twin's own code, profiles, tests and documents are licensed under the Apache License 2.0
(`LICENSE`). The items below come from other work and keep their own terms.

## HPCG 3.1 (BSD 3-clause)

Two reference kernels of the High Performance Conjugate Gradient benchmark, release 3.1
(`ComputeSPMV_ref` and `ComputeSYMGS_ref`), are included in compiled form only, as GCC-KNC and
the GCC 5.1.1 donor compiler built them for the card:

- `tests/heldout_native/s12-31-hpcg-toy/kernels/` (16 instruction records) and its `input/`
  (matrix and vector windows that HPCG's problem generator produced for an 8x8x8 grid);
- `tests/heldout_native/s12-31-hpcg-104/kernels/` (8 instruction records);
- `fixtures/binary/knc_spmv.o` and `fixtures/binary/knc_spmv.dis` (one object file and its
  disassembly).

No HPCG source file is included. HPCG's copyright notice, conditions and disclaimer are
reproduced unchanged in `licenses/HPCG-3.1-COPYRIGHT.txt`, as its licence asks for a
redistribution in binary form.

## Measurements and loop shapes from other programs

- Timing rows, function names and instruction counts from runs of HPCG, the NAS Parallel
  Benchmarks, WRF and other programs appear in the documents and audits as measurements and
  coverage figures. No source and no compiled code of those programs is included beyond the HPCG
  items above.
- `tests/test_wrf_forms.py` and `tests/test_wrf_coverage.py` are tests of this project. They use
  the instruction forms that a compiler emitted for WRF physics routines; no WRF routine is
  included.

## Not included

- Up to 0.4.0 the skill held a record of a region of the MilkyWay@home N-body client as it was
  built for the card (`fixtures/boinc_gravity_region.json`). That client is licensed under
  GPL-3.0-or-later, so the record is not part of this distribution.
- Reciprocal words captured on a card (`fixtures/tables/`) are local measurement files and are
  never part of a distribution; two held-out cases are skipped without them.

## Documents cited

`references/sources.md` lists the publications and vendor documents the model's parameters come
from. They are cited by title and page for facts only; none of their text is reproduced.

Intel and Xeon Phi are trademarks of Intel Corporation or its subsidiaries. This project is not
affiliated with Intel.
