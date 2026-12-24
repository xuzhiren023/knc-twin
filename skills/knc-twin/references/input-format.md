# Input format

Schema: `schemas/kernel.schema.json` (`knc-twin.kernel/1`). Examples: `fixtures/*.json`,
`fixtures/gcc/` (real GCC-KNC output with inputs and expected results).

## Repeated function calls and cross-scale comparisons (T1-05)

With `entry: "function"`, each stream may supply an ordered `calls_table`:

```json
"calls_table": [
  {"registers": {"rdi": "0x100000", "rsi": 0}, "count": 1},
  {"registers": {"rdi": "0x100000", "rsi": 1}, "count": 127}
]
```

Each row sets argument registers at function entry; `count` defaults to one and
must be a positive integer. Each repetition reapplies that row's arguments.
The entry stack pointer and return sentinel are restored between calls. All other
registers, memory and timing cache state persist. `rsp`, flags and the x87 stack
cannot be supplied as argument registers. Expected outputs describe the final
state of the entire stream. The functional instruction budget covers all calls.
Caller argument setup has no instructions or timing cost in this form; include
an actual caller body when that overhead matters. `unit_of_work.count` is still
explicit (e.g. one 128-body chunk per context); it is not inferred from call count.
This form works at core/unit/ring with functional tracing; sampling, static tracing
and native export of a calls table are explicitly unsupported.

Costed `calls` stubs, including GOMP helpers and functional memory models, are
accepted at unit/ring with the same declared cost, rounding and missing-cost rules
as core. Stub internals are excluded; mem* models touch their lines through the
tile memory backend. Stub cost totals sum calls across contexts, not elapsed time.
An assumed cost never becomes measured data.

`compare A/result.json B/result.json --cross-scale` permits core/unit/ring timing
predictions. Both must be successful, from the same engine, with equal numerical
policy, equal memory/branch/frontend scenarios, identical core profile hashes and
equal `unit_of_work` per context (including description and any extra fields).
Counts must divide evenly among contexts. `scenario.multicore` may differ to
describe the compared placements and backgrounds.
If both sides use a multicore overlay its effective hash must match too. New
simulation results record `profile.core_profile_hash` (selected profile plus
explicit user overlays) and `profile.multicore_overlay_hash` (effective profile
including the automatic multicore layer, null at core scale). `profile.hash`
retains its existing effective-profile meaning. Older results must be regenerated.

The `per_context_cycles_per_unit` metric is completion-envelope cycles divided by
units per context. Its candidate/baseline ratio answers whether each context keeps
its speed as detailed cores are added; aggregate cycles/unit still reports total
throughput. Unequal context workloads cannot be represented by this mode. Every
cross-scale comparison is an `unvalidated_scenario_estimate`: it compares completion
envelopes of finite runs, and the card comparison of the multi-core model
(`card-validation.md`) is on steady-state rates only. Report it as a direction.
Without the flag, existing strict scale/profile/work checks still apply.

`batch manifest.json --cross-scale` (or manifest `"cross_scale": true`) accepts
`scale: "core"|"unit"|"ring"` per candidate, default core. It applies the same
compatibility checks and ranks by `per_context_cycles_per_unit`; each row records
its scale, effective/core profile identity and ratio to the named baseline. The
manifest's frozen profile identity refers to the core profile with user overlays.

Unit/ring `prediction.stall_attribution` reports cycles and shares by first blocking
cause per context per issue cycle. Ring transit/link waits, directory lookup/line
serialization, controller queue waits, and core-local/endpoint miss latency are
separated. Endpoint residual service, injection waits, TLB/fill and arithmetic
completion tails use `core_local_miss`. Other core issue reasons retain their names.
The denominator is the sum of attributed context stalls, not elapsed envelope time;
completed contexts and post-issue fabric draining contribute no issue stalls.
Raw link/controller transaction queue totals overlap and must not be added to these
shares. The core's precharged `branch_penalty` diagnostic is also excluded: actual
blocked branch cycles already appear under spacing/core busy. `summary.md` prints
the attribution table. Multi-context sampling stays
unsupported; unit/ring sampling explicitly refuses with a T1-05 diagnostic.

## From the binary that ran: `scripts/from_binary.py` (preferred)

```
from_binary.py FILE --function NAME [--disassembly DIS.txt | --objdump TOOL] [--with-callee NAME ...]
               [--calls CALLS.json] [--init INIT.json] [--out KERNEL.json] [--report REPORT.json]
from_binary.py FILE --list
from_binary.py FILE --function NAME --innermost --report REPORT.json
from_binary.py FILE --loop ADDR|.A_xxxx [--function NAME] --out KERNEL.json --report REPORT.json
```

`FILE` is a K1OM object file (`.o`) or a linked executable; `DIS.txt` is the text of
`k1om-mpss-linux-objdump -dr FILE` (or name the tool with `--objdump` / `$KNC_OBJDUMP`). The
whole function is converted as the assembler and linker left it: entry code, alignment padding as
the NOP instructions it consists of (with their 66/2e prefixes), every instruction's address,
length, prefixes and displacement/immediate facts (`encoding` on each record, used by the decode
and pairing rules), `call` and `ret`, constants and other data sections (copied; in an object file
at synthetic addresses, in a linked file at their addresses), string addresses as symbolic
immediates, TLS accesses through synthetic GOT slots. Trailing padding between functions is
dropped (never executed). A callee named by `--with-callee` is converted into the same region and
executed; any executed external callee must be declared in `--calls` (below). Undeclared direct
calls are retained with a provenance note and raise `unsupported` only when executed;
`__assert_fail`, `abort` and the
usual noreturn runtime routines are declared automatically. Relocated switch jumps of the form
`jmp *disp(,%reg,8)` into `.rodata` or `.rodata.*` are resolved from absolute 64-bit relocations
into the same function. Other indirect jumps and calls are unsupported. The kernel's `entry` is `function`: the stream starts at the ABI entry with a
return sentinel on the stack and ends when the function returns to it. Arguments, heap data and
expected results come from `--init` as for `from_gcc_s.py`; `provenance` records the file's
SHA-256, the padding and prefix counts and every undeclared callee or unresolved symbol.

`--report` visits every instruction, including instructions after an error. Its `rows` contain
the original address, disassembled text, parser/ISA/functional/timing coverage and reason.
`unsupported` lists every line without functional support. Missing timing parameters remain
separate from unsupported instructions. A kernel is written only when all instructions have
functional support; an incomplete conversion exits with code 2 and still writes the report.
An existing output kernel is left untouched on failure; use the exit code before consuming it.

`--loop` accepts a hexadecimal address (with or without `0x`) or `.A_xxxx` label. Specify the
function when several object sections have the same address. The region runs from that head
through its last direct backward branch; outward jumps, switch targets and returns go to a
synthetic end. It has `entry: region`, retains layout, and lists zero-valued live-in placeholders
in provenance. Supply the actual live-in registers, flags, arrays and expected outputs with
`--init`; the first-order register list is not a control-flow liveness proof. Calls need costed
stubs in loop mode (`--with-callee` is for whole functions). `--innermost` lists intervals that
contain no smaller backward-branch interval, with addresses, instruction counts and coverage.
The same list appears under `loops` in the report and in `wrf_coverage.py` output. This makes
masked remainder loops selectable without assuming a vector main loop is executed.

`--function NAME --block ADDR..ADDR` selects an inclusive hexadecimal range; both endpoints
must be instruction starts inside that function. It cannot be combined with `--loop` or
`--with-callee`. Labels that no transfer in the range targets are dropped. Outgoing branches
exit the region. With function-entry inputs in `--init`, the adapter runs the whole-function
prefix to the first exact block entry and captures registers (including x87/flags) and memory.
If this fails, it requires explicit block-entry `init.registers` and names the missing values;
an x87 block also requires `init.registers.x87`. Expected outputs must describe the selected
region. `schedule --method list` schedules each straight-line sub-block in place, preserving
branch targets and never moving an instruction across a label or branch. Unexecuted blocks
remain in their original order. Modulo scheduling requires a single straight-line loop body.

Switch records have `{"op":"jmp_table","ops":["rdx"],"targets":["case0","case1"]}`.
The 64-bit register selects an ordered target; an index outside the captured entries is
`invalid_input`. Table entries must be contiguous, aligned relocations into instructions in
the function; referenced table starts and section/symbol bounds delimit adjacent tables.
Timing treats this as a taken indirect branch and applies the scenario's branch rule. In
`exit_mispredicted`, its direction is always taken, so changes of target are not predicted
separately. This is a modeling assumption, not a claim about an indirect-target predictor.
The table itself is resolved read-only data, with no separate table-load event. Reorder search
rejects it, as it does other branches; functional tracing is required. Native export of this
adapter-only record is explicitly unsupported; retain the original object for card execution.

`%ymm0` through `%ymm31` are 256-bit aliases of the corresponding zmm registers, accepted only
as the source of `vcvtps2pd`. It converts lanes 0–7, including when source and destination alias.
Other YMM uses, including a YMM conversion destination, are rejected explicitly.
The lower-half conversion semantics are verified in R27 p.184 (early KNC specification,
not a production measurement); the YMM spelling is the supplied WRF object's disassembly form.

### WRF call template

`fixtures/wrf-calls.json` declares the callees named in the WRF brief, including the three
Fortran helpers, vector exp, scalar `expf`, and memory/allocator calls. Every cost is an
illustrative 100 cycles with `status: assumed`; replace it with a measured or justified scenario
cost before interpreting timing. `expf` uses `libm.f32.exp`; `memcpy` and `memset` use byte models.
Vector exp and Fortran helpers use `none`, so results after those calls are approximate.
Include real helper bodies for their functional effects. `powf` uses `libm.f32.pow`.
`malloc`, `calloc`, `realloc` and `free` use the functional heap models described below.

```
python scripts/from_binary.py module_bl_mynnedmf.o --function __module_bl_mynnedmf_MOD_mynn_tendencies --objdump k1om-mpss-linux-objdump --calls fixtures/wrf-calls.json --report coverage.json --out mynn.json
```

Add a disjoint heap region to the converted kernel, for example
`"init": {"heap": {"addr": "0x10000000", "size": 16777216}}` (alongside its existing init
fields). This is an explicit scenario, not a reproduction of the card's allocator. The four
call models share one bump cursor across contexts. Returned addresses are rounded up to 64
bytes; every allocation, including a zero-size allocation, reserves at least one aligned
slot. `malloc` leaves bytes uninitialized; `calloc` initializes the product of its two sizes
to zero. `realloc` allocates a distinct block and copies the smaller of the old and new sizes;
`realloc(NULL,n)` allocates, and `realloc(p,0)` returns null without reclaiming storage.
`free` is a no-op, including for null. The model never reuses addresses. Missing/invalid heap
declarations, exhausted regions, size overflow, and unknown realloc pointers stop with
`invalid_input`; it does not simulate allocation failure recovery. A calloc/copy effect over
64 MiB per call is rejected to bound host work. The caller must keep the heap disjoint from
initialized globals, stacks and other live-in memory. Normal uninitialized-read checks apply.

Functional and simulation output record `heap_allocations` (address, requested size, context,
model and bytes copied). Simulation output and its summary print `stub_cycles_total`, the
sum of the actual charged call costs, including per-byte prices and integer rounding, over
the selected contexts; `stub_calls` also gives each callee's total, cost status and source.
This sum is not elapsed core time when contexts overlap. Use it to expose the assumed heap
cost in a comparison against `-fstack-arrays`; simulate both complete variants because their
memory behavior can also differ. Allocator internals are not simulated, and a result using
stubs is an unvalidated scenario estimate. No assumed cost becomes a measurement.

The `libc-calls` calibration-plan item includes malloc, free, memset/memcpy per byte, vector
exp, expf and powf. Stage its aggregate ABI/link smoke skeleton with:

```
python scripts/knc_twin.py prepare-native fixtures/libc-calls.json --out <shared>/S14-11/libc-calls
```

The queue operator must split the named variants and baselines into isolated measurements,
review the vector helper ABI, and link the project helper and libm. The aggregate request
checks memory side effects; it cannot identify individual call costs. Card runs are lead-only.

### Importing scatter occupancy and reciprocal captures

`knc_twin.py import-native measurement.json --out DIR` accepts `kind: scatter` and
`kind: rcp23-table` in the existing `knc-twin.native-measurement/1` envelope (`job_id`,
`measured_utc`, `card_profile`, `results`). Neither kind takes `--prediction`.

For scatter, give one isolated occupancy row: `"results":[{"cycles_per_line":3.25}]`
(3.25 is an illustrative example, not a measurement). Positive finite values become the measured
`occupancy.scatter_cycles_per_line` parameter in `overlay-profile.json`; apply it with `--overlay`.
Summarize repeated measurements outside the importer; elapsed ticks are not silently converted
to per-line occupancy. No bundled profile's scatter value is changed.

For a reciprocal capture, each result is, for example,
`{"op":"vrcp23ps","file":"rcp.bin","entries":8388608,"exponent_scaling_verified":true}`.
The input path is relative to the measurement file. Words are little-endian u32 outputs for
positive inputs: `vrcp23ps` indexes the 23 fraction bits at exponent 127; `vrsqrt23ps` needs
16777216 words, first exponent 127 then exponent 128 (both exponent parities). The capture
operator must check scaling across exponents before setting `exponent_scaling_verified`.
The importer validates operation, count and byte size, stores captures in `fixtures/tables/`,
and writes `numerical-policy.json`. Merge that object's `reciprocal_tables` into the kernel's
`numerical_policy`. Tables are opt-in and read lazily only for active normal lanes; special
values use the existing interpreter rules. Captured words are exponent-scaled, with tiny
results flushed to zero, and replace the rounded stand-in. The used instruction is no longer
listed in `approximate_instructions`; the result records the selected table and source in its
assumptions. Other approximate instructions and stubs still mark the result approximate.

An explicitly `synthetic: true` import may contain 1024 entries for tests. Its inputs must
fall in that captured prefix (otherwise `unsupported`); its assumptions say synthetic, never
hardware-validated. No native tables are bundled or enabled by default. Keep capture binaries
out of git. Importing a capture does not calibrate timing or change any held-out prediction.

## From compiler assembly: `scripts/from_gcc_s.py`

```
from_gcc_s.py FILE.s --function NAME [--init INIT.json] --out KERNEL.json [--profile ID]
from_gcc_s.py FILE.s --loop NAME:LABEL [--trip-count N] [--init INIT.json] --out KERNEL.json
from_gcc_s.py FILE.s [FILE2.s ...] --audit [--profile ID] [--weights W.json] --out REPORT.json
from_gcc_s.py FILE.s --loop LABEL [--function NAME] [--spec SPEC.json] [--contexts N] [--out KERNEL.json] [--report R.json]
```

- A **function** region is the whole function; every `ret` becomes a jump to a synthetic end
  label so the stream terminates. A **loop** region is the label and its last backward branch;
  branches that leave the loop are redirected to the synthetic end label. A `call` to a function
  in the same file is followed when that function is in the region; otherwise it needs a stub in
  `calls` (below). This path has no code layout: prefix decode, padding and encoding pairing
  limits are not modeled and the result's assumptions say so. Nothing is dropped: every
  instruction the twin cannot read is listed with its source line and reason in
  `KERNEL.coverage.json` and in the audit.
- `.rept/.endr` are expanded; data symbols referenced `symbol(%rip)` are copied from the file's
  data directives (`.long .quad .byte .short .zero .string .float .double`) into a synthetic data
  area (`init.symbols`, `init.memory`), 64-byte aligned per symbol. Unknown symbols (externs,
  TLS `@gottpoff`) are reported as unresolved. Record ids are `L<source line>` (`_2`, `_3` for
  repeated expansions).
- Live-in registers (read before written) are listed and given placeholder zeros; `--init`
  merges a JSON with `init`, `expected`, `unit_of_work`, `numerical_policy`, `scenario`, `loop`,
  `memory_default` from an independent reference (host run, hand calculation).
- `--loop LABEL` without a function name finds the function that holds the label (or treats
  a file without `.type @function` as one region); `--spec` (the S13-06 trial format) merges
  `name`, `unit_of_work`, `init`, `expected`, `scenario`, `loop`, `memory_default`,
  `stream_init` (one init per context), and `addr`/`lines` hints by record id, and `--contexts`
  makes that many copies of the stream. It writes a conversion report
  (`knc-twin.conversion/1`: every unsupported line with its exact text and reason) and a
  kernel only when that list is empty; exit 3 when something is unsupported. In code,
  `.skip N, 0x90` / `.space N, 0x90` padding executes as N `nop`s; a file without `.size`
  directives ends a function at the next `@function` label.
- `--audit` reports per function and per innermost loop: instructions, parser/isa/functional/
  timing coverage with the chosen profile, blockers, and "complete" flags. `--weights` maps
  function (or `file.s:function`) to native seconds so the report can say how much measured
  test time a complete region covers.

The adapter does not simplify: masks, swizzles, conversions, x87 stack operations, spills and
reloads, scatter completion and flag effects are kept as emitted.

## Kernel

### Multi-core placement

`simulate --scale unit|ring` accepts one to eight detailed cores, with up to four
contexts on each. Set `core` on **every** stream and `context` to its local 0-3
context. Each `(core, context)` pair must be unique. A core id is the card's core
number (0-60): it selects the core's own stop on the ring. Prefer stream-local
expected registers; top-level register expectations use the internal slot
`4 * core + context`.

```json
"scenario": {
  "memory": {"type": "line_tracking", "cold_level": "memory", "page_bytes": 2097152},
  "multicore": {
    "placement": {"0": 0, "1": 31},
    "background": {"enabled": true, "active_cores": 60},
    "max_events": 20000000,
    "max_pending": 400000
  }
}
```

| key | meaning |
|---|---|
| `placement` | ring stop (0-77) of each detailed core; it must name every detailed core exactly once. Default: the core's own stop (`ring.core_stops` of the ring profile). |
| `background.enabled` | mirror cores on (default at `ring`) or off (default at `unit`). |
| `background.active_cores` | cores at work, the detailed ones included (default `card.usable_cores`, 60). |
| `background.mirrors` | an explicit list of mirror cores: `{"core": id, "of": detailed core, "offset_bytes": n, "lag_requests": n}`. Without it the mirrors are spread over the free core stops. |
| `background.address_stride_bytes` | address distance between a detailed core and its mirrors when no list is given. |
| `detailed_cores_limit` | more than eight detailed cores (up to 60) for a check; slow. |
| `channel_interleave` | `runs` (measured: runs of 62 lines over 16 channels, the default) or a synthetic map: `line_modulo`, `xor`, `page`, `single_channel`. |
| `td_interleave` | `hash` (assumed, the default) or `xor`, `line_modulo`, `single_slice`. |
| `td_positions`, `controller_positions` | 64 and 8 ring stops that replace the profile's. |
| `max_events`, `max_pending` | budgets of the event queue and of the transactions in flight. |

A mirror core repeats the off-core requests of its detailed core on its own lines
(shifted by `offset_bytes`), from its own ring stop and inside its own request
limits; it executes no instructions. `lag_requests` delays its start by that many
requests of the detailed core. A mirror that never starts is an `invalid_input`.

Use 2 MiB pages (`"page_bytes": 2097152`; the default is 4 KiB) and one of the
measured card states (`--overlay profiles/state-turbo-on.json`,
`--overlay profiles/state-ecc-off.json`) to stay inside the compared conditions.
A synthetic channel or directory map, replaced stops, an unmeasured card state or
4 KiB pages make the result an `unvalidated_scenario_estimate`; the reasons are in
`prediction.result_class`. `--max-cycles`, `--max-seconds` (3600 by default at
these scales, 0 for no limit), event and pending-transaction budgets stop with
`budget_exhausted`: the message starts `TRUNCATED RUN, NO PREDICTION`, `truncated`
names the limit and how to run to the end, and partial diagnostics are not
predictions.

`prediction.steady_state` holds the rate between a quarter of the way and the
cycle the first thread with memory accesses ran out of work (`card_gbs` for the
card, `detailed_gbs` for the detailed cores, `mean_fill_ns`). Compare that with a
measured bandwidth; `predicted_cycles` is the completion envelope of the finite
run, start-up and drain included. A stream must be long enough to reach a steady
state, and the result class checks it: the steady-state window
(`to_cycle - from_cycle`) must hold at least 50,000 core cycles for one core and
100,000 for several, the shortest among the runs compared with the card. With a
shorter window the result is an `unvalidated_scenario_estimate` and the reason
says so: two threads of one core read 4.46 GB/s with a window of 11,000 cycles
and 5.38 with 50,400 (the card: 5.33); eight cores read 29.8 GB/s with 7,300
cycles and 43.1 with 97,900. The cases of `scripts/validate_card.py` use 992 to
15,872 lines per thread (about 150,000 core cycles for a many-core case, 400,000
for eight cores or fewer). Give the threads more lines to lengthen a run.

The functional trace is sequential per context: shared reads are supported,
but a line written by one core and accessed by another is rejected, as are
fences, atomics and scatter at these scales. The internal protocol probes can
exercise remote ownership; that does not provide functional shared-memory
synchronization. Which runs are calibrated forecasts and which are estimates is
decided per run from the validation block of `profiles/ring-7120.json`; see
`multicore-design.md` and `card-validation.md`.
Core-only simulation and analytical pair/card inputs keep their existing meaning.

`prepare-native` also accepts more than eight cores. Its generated driver takes
an explicit `--cpus` list in stream order, or uses exactly the granted affinity
set, with one worker per CPU and a shared start/completion envelope. Stream count
must match the CPU count. Generated warm repeated calls do not by themselves
measure cold channels, TD contention or remote ownership; staged experiment
specifications state the required preconditioning. Card execution is lead-only.

```json
{
  "schema": "knc-twin.kernel/1",
  "name": "saxpy_loop",
  "unit_of_work": {"description": "16 floats of y = a*x + y", "count": 4},
  "numerical_policy": {"rounding": "rn", "ftz": false, "daz": false, "nan_compare": "any_nan", "x87_control_word": "0x037f"},
  "init": {"memory": [{"addr": "0x100000", "f32": [1, 2, 3]}], "registers": {"zmm2": {"f32_broadcast": 2.0}}, "symbols": {".LC0": "0x10000000"}},
  "streams": [{"context": 0, "init": {"registers": {"rax": "0x100000"}}, "instructions": [ ...records... ]}],
  "loop": {"label": "L", "trip_count": 4},
  "scenario": {"memory": {"type": "fixed_level", "level": "l1"}, "branch": {"type": "all_predicted"}},
  "expected": {"memory": [{"addr": "0x200000", "f32": [3, 5, 7]}], "registers": {"0": {"rcx": 64, "st0": 1.5, "x87_depth": 1}}},
  "provenance": {"shape": "l1_resident_vector_chain"}
}
```

- `unit_of_work.count`: units completed by one run of all streams. Predictions are also given
  per unit. With `--contexts` selecting a subset, the count is scaled proportionally.
- `init.registers` applies to every stream; a stream's `init.registers` overrides. x87 initial
  values: `"x87": [values pushed in order]`, `"fcw": "0x037f"`.
- Values: integers may be decimal or `"0x..."` strings. `f32`/`f64`/`f16` lists accept numbers that
  are exactly representable (anything else is rejected: give the bit pattern `"0x3f800001"`),
  `"nan"`, `"inf"`, `"-inf"`, `"-0.0"`. zmm registers: `{"f32": [16 values]}`, `{"u32": [...]}`,
  `{"f64": [8]}`, `{"u64": [8]}`, `{"f32_broadcast": x}`, `{"u32_broadcast": x}`, `{"f64_broadcast": x}`,
  `{"u64_broadcast": x}`. Mask registers: 16-bit integers. `flags`: `{"ZF": 1, ...}`.
- `memory_default`: byte value for reads of uninitialized memory; without it such a read is
  `invalid_input`.
- `expected`: registers per context (keyed by context index as a string) and memory blocks.
  NaNs match any NaN unless `nan_compare` is `"bits"`. x87: `st0`..`st7` as f64 values (the
  extended value rounded to double) or `{"f80": "0x..."}`, and `x87_depth`.
- `provenance.shape`: optional declared kernel shape for result classification
  (`validation.md` lists the validated shapes).
- `entry`: `region` (default: start at the first record, end after the last) or `function`
  (ABI entry: the stack holds a return sentinel at `rsp`, which is set to a private stack when
  it is zero; the stream ends when a `ret` pops the sentinel).
- `calls`: costed stubs for callees outside the region, by label:
  `{"exp": {"cycles": 180, "model": "libm.f64.exp", "status": "measured", "source": "..."},
    "memcpy": {"cycles": 40, "cycles_per_byte": 0.25, "model": "memcpy"},
    "__assert_fail": {"model": "noreturn"}}`. `cycles` is required for timing and never
  defaulted. Models: `none` (no functional effect; the result is marked approximate), `noreturn`
  (reaching it is an error), `memcpy`/`memmove`/`memset` (exact; rdi, rsi, rdx; return in rax),
  `libm.f64.NAME` / `libm.f32.NAME` (argument in the low element of zmm0 and zmm1, result in
  zmm0; `sqrt`, `fabs`, `floor`, `ceil`, `trunc`, `fmin`, `fmax`, `copysign` exact; `exp`,
  `log`, `sin`, `cos`, `pow`, ... from the host library, marked approximate).
- `init.memory` file blocks: `{"addr": "0x...", "file": "cols.bin"}` (raw bytes, optional
  `offset`/`length`) or `{"addr": ..., "file": "x.txt", "format": "f64"}` (text list; formats
  i8 u8 i16 u16 i32 u32 i64 u64 f32 f64), relative to the kernel file. This is how the measured
  run's arrays are bound; the result lists each file with its SHA-256. `expected.memory` accepts
  `file` and `hex` blocks the same way. `hex` and `i64` are also accepted inline.

## Records (Intel operand order, destination first)

```json
{"id": "fma", "op": "vfmadd231ps", "ops": ["zmm1", {"reg": "zmm2", "swizzle": "cdab"}, {"base": "rax", "index": "rcx", "scale": 4, "disp": 64, "conv": "float16"}],
 "mask": "k1", "rounding": "rn", "label": "L", "encoding": {"disp32": false}, "deps": ["ld"], "comment": "..."}
```

- `op`: a mnemonic from `capabilities` (`knc_twin.py capabilities`). Anything else is rejected.
- `ops`: registers (`rax`, `eax`, `ax`, `al`, `ah`, `zmm0`..`zmm31`, `k0`..`k7`, `st`, `st(1)`),
  immediates (int or string), labels (branch targets), memory operands
  `{"base","index","scale","disp","broadcast","conv","vindex","symbol"}`. Register operands with
  modifiers are objects: `{"reg": "zmm1", "swizzle": "cdab"}` (cdab badc dacb aaaa bbbb cccc dddd)
  or `{"reg": "zmm0", "conv": "float16"}` (down-conversion on a store source). Memory `broadcast`
  is `1to16`, `4to16`, `1to8` or `4to8`; memory `conv` is `float16`, `uint8`, `sint8`, `uint16` or
  `sint16` (up-conversion). Which of them an instruction takes depends on its element type and is
  checked: `1to16`/`4to16` go with 32-bit elements, `1to8`/`4to8` with 64-bit ones, and `sint8` with loads and
  int32 operations but not float32 arithmetic, except `vfmadd231ps` and `vmulps`, where it means byte / 255 (`isa.FORMS`; `capabilities` lists the form of each mnemonic). Gathers and scatters use `vindex`.
- Operand roles per mnemonic are in `scripts/knc_model/isa.py`. FMA forms: 132 = op1*op3+op2,
  213 = op2*op1+op3, 231 = op2*op3+op1. Conversions to integer and `vrndfxpntps/pd`
  take a rounding immediate (bits 1:0: rn, rd, ru, rz). Int to float rounds by the numerical policy, or by
  `rounding` with a register source, not by the immediate. Bits 6:4 give the fraction bits (0 4 5 8 16 24 31 32). Compare predicates: FP 0 eq, 1 lt, 2 le,
  3 unord, 4 neq, 5 nlt, 6 nle, 7 ord (or the named forms `vcmpltps`...); integer 0 eq, 1 lt,
  2 le, 4 ne, 5 nlt, 6 nle.
- `mask`: write mask with merge semantics; on gathers/scatters it is the completion mask (cleared).
- `width`: 8, 16, 32 or 64 for scalar memory forms with no register to imply it.
- `encoding`: optional hints (`bytes`, `disp32`, `disp`, `imm`) for the pairing rules.
- `sae`: true when the instruction suppresses its exception flags (`{sae}`); `rounding` and `sae` are independent.
- `deps`: extra explicit dependencies on earlier ids.
- `addr {start, stride}` and `lines`: address descriptions for static traces (below).
- Symbolic immediates: `{"imm": 8, "imm_symbol": ".LC0"}` (the symbol's address from
  `init.symbols` is added). Thread-local access: a memory operand with `"segment": "fs"` or
  `"gs"` (the base comes from `init.registers.fs_base`/`gs_base`; default per-context values).
  Absolute addresses: `{"disp": 4198400, "abs": true}`.
- Rejected: indirect jumps and calls, one-operand `imul`, `cmov*` (not on KNC), swizzles other
  than the seven above, segments other than fs/gs, `rep`-prefixed string instructions.

## GAS AT&T subset

A stream may give `"asm_file": "kernel.s"` (relative to the kernel file) or `"asm": "..."`
instead of `instructions`. Accepted: labels (including numeric `1:` with `1b`/`1f`), `#`
comments, ignored directives (`.text`, `.globl`, `.p2align`, `.type`, `.size`, `.cfi_*`,
`.section`, `.file`, `.loc`), mnemonics with `q`/`l`/`w`/`b` size suffixes on scalar ops,
operands `%reg`, `$imm`, `disp(%base,%index,scale)` with displacement expressions such as
`4+0(%rsi)`, `symbol(%rip)`, `%st`/`%st(i)`, a write mask `{%k1}`, rounding `{rn}`/`{rd}`/
`{ru}`/`{rz}`, `{sae}` and `{rn-sae}`... (suppress exception flags; also as a standalone first operand, as the
compiler writes `vgetmantps {sae}, $5, %zmm1, %zmm0` and `vscaleps {ru}, ...`), swizzles `{cdab}`..., `{1to16}`/`{4to16}`/`{1to8}`/`{4to8}` and `{float16}`/
`{uint8}`/`{sint8}`/`{uint16}`/`{sint16}` on a memory operand (up-conversion) or on a store's
register source (down-conversion), `lock` with add/sub/and/or/xor/inc/dec/xadd/cmpxchg/xchg,
`rep ret`, `call label`, `ret`, `$symbol+disp` immediates, `symbol@gottpoff(%rip)`,
`%fs:disp` and `%fs:(%reg)`, the disassembler's spellings (`retq`, `callq`, `nopw %cs:...`,
`data16`, `xchg %ax,%ax`). Operands are reversed into Intel order; record ids become `L<line>`.

## Scenarios

- `memory.type`: `fixed_level` (`level`), `classified` (`default`, `ranges` of `{start,end,level}`),
  `line_tracking` (`cold_level`, optional `warm` ranges, and the sub-models `tlb`,
  `hardware_prefetcher`, `memory_service`, each `"auto"` (default: on when the profile has the
  parameters), `"modeled"` or `"off"`; `page_bytes` 4096 or 2097152).
  A `warm` range (`{start, end, level}` with level `l1` or `l2`) puts its lines into that cache
  before the run, in the order given. A cache set holds eight lines: the first level has 64 sets
  (lines 4 KiB apart share one), the second 1024 (lines 64 KiB apart share one). Lines that do
  not fit start one level down or in memory. `result.json` reports this under
  `prediction.memory.warm_lines` (`declared`, `in_l1`, `in_l2_only`, `not_resident`) and names it
  in the assumptions when a line did not get the level it was declared at. Check that block when
  a kernel warms lines at regular distances (bucket heads, columns of a table): of 64 lines
  32 KiB apart that are declared at `l2`, 16 stay (two sets of eight) and 48 start in memory. The sets are those of the kernel's
  addresses; behind 4 KiB pages the card's second-level set also depends on the physical page,
  which the twin does not know.
- `frontend.icache`: `warm` (default), `cold_l2` or `cold_memory` (needs code layout).
- `branch.type`: `all_predicted`, `all_mispredicted`, `exit_mispredicted` (a branch whose direction
  differs from its previous instance), `ids_mispredicted` with `ids`.

## Traces

`simulate` and `bounds` need a dynamic trace per context. Default `--trace-source functional`
runs the exact interpreter (addresses, taken branches, gathered lines and x87 physical
registers come from execution; a wrong expected output stops the run with
`functional_mismatch`). `--trace-source static` unrolls straight-line code or one loop
(`loop.label`, `loop.trip_count`) without executing: memory records then need `addr {start,
stride}`, gathers a `lines` hint, x87 instructions are serialized, and the functional check is
reported as not run. No trace from the card is ever required.

## Batch manifests (`knc-twin.batch/1`)

```json
{"schema": "knc-twin.batch/1", "name": "gate variants", "profile": "card-7120-measured",
 "frozen_profile_hash": "<64 hex>", "baseline": "knc-switch-off", "too_close_fraction": 0.05,
 "candidates": [{"name": "knc-switch-off", "kernel": "k_off.json", "shape": "x87_csr_row"}, ...]}
```

`batch` refuses a profile whose hash differs from `frozen_profile_hash` and ranks candidates that
reach status `ok`. Candidates eligible for card measurements are listed in `queued_for_native`;
requests are written under `queue/<name>/` only when invoked with `--queue` (non-ok status,
memory behaviour beyond L1 without a validated shape, or a ratio to the baseline within
`too_close_fraction`).

## Roll-up manifests (`knc-twin.rollup/1`)

See `rollup.md`: regions with measured time shares and baseline/candidate kernels; the program
figure to scale; an optional card bandwidth floor.

## Analytic parameters

`bounds --scale card|pair --params file.json`: see `schemas/analytic-params.schema.json` and
`analytic-scales.md`.
