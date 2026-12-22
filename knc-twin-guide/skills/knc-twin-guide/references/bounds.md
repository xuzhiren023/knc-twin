# Bounds, candidates and optima

*Copied from knc-twin 0.5.0 for the knc-twin guide. Files it names under `scripts/`, `profiles/`, `fixtures/`, `tests/` and other `references/` documents are in the project repository.*

Three different things, never mixed:

1. **Timing of a particular candidate**: `simulate` (`result_type: timing_prediction`).
2. **Optimistic lower bound**: `bounds` (`analytical_bound`). The largest of independent
   constraints; no schedule under the model can beat it. It does not say a schedule reaching it
   exists.
3. **Proven optimum within a search space**: `bounds --search` enumerates every
   dependency-preserving order of one context's straight-line block (at most 12 instructions)
   and simulates each with the unchanged model. The result claims optimality only when the
   space was exhausted; a budget hit is reported as `budget_exhausted` with the best found. When
   the best equals the lower bound this is said too.

## Trace bounds (`bounds <kernel>`)

Terms, each in cycles for the whole trace of the active contexts:

- `core_issue_events`: sum over contexts of the minimum number of issue events (each event is
  one U instruction plus at most one V-eligible instruction; instructions that occupy both
  pipes cannot pair). One event per cycle at most.
- `per_context_issue_spacing`: `gap * events - (gap - 1)` for the busiest context (a context
  issues at most every other cycle).
- `l1_port`, `gather_occupancy`, `x87_unit_occupancy`, `l2_prefetch_issue_occupancy`,
  `fence_serialization`: resource occupancies.
- `dependency_critical_path`: longest chain through register, flag, explicit and same-line
  store->load dependencies with optimistic model latencies. Instruction result
  latencies use `instruction_timing.result_latency` and the same `isa.CLASSES`
  keys as the engine, including swizzles, extensions, folded loads and x87 memory
  operands. Physical x87 reads/writes come from the functional trace: stack
  renaming does not create a dependency on every preceding x87 instruction.
  Without a functional trace both consumers retain the abstract stack dependency.
  Allowed flag-to-branch forwarding uses the engine's shared exemption. Fixed/classified access levels
  remain scenario assertions. Under `line_tracking`, use L1 when prefetch or prior residency
  is possible, including stores, software prefetches and accesses from another context.
  With the hardware prefetcher enabled, conservatively allow L1 for all accesses rather than
  claiming a cold miss without a proof. With it off and no possible earlier fill, a first
  touch uses the warm-range level or cold level (L2 or memory); later touches use L1.
  Capacity, TLB penalties and prefetch timing cannot strengthen this dependency bound.
- `memory_concurrency`: distinct missing lines times level latency divided by the outstanding
  miss slots (Little's law, R08 slides 23-28), ignoring the hardware prefetcher.

`scenario_terms.dependency_critical_path_cold` reports the separate cold-latency
critical path: each first load of a line uses its warm/cold level, later loads use L1,
ignoring capacity and prefetch timing. This is a scenario estimate, not a lower bound;
it can exceed a simulated execution that overlaps fills. It may fall below simulation
after applying the shared instruction latencies. It is excluded from `terms`,
`lower_bound_cycles` and `binding_term`. Per-context cold values are labelled
`critical_path_cold_cycles`. Selftest checks the trace bound against simulation on every
valid fixture with the same profile, scenario and dynamic trace, plus the rslf
whole-call and Horner-block records when available in the shared field folder.
A portable Horner instruction-sequence regression also runs without those inputs.
The S6-03 x87 add/multiply/divide chain rows in
`tests/heldout_native/measured-characterization.json` are the available x87
evidence; that catalog contains no S8 x87 rows. Sharing the engine's latency
rules preserves its arithmetic costs. A new absolute 0.5-cycle agreement test
was omitted: the unchanged one-context divider predicts 38 cycles against
39.25 measured, and the existing held-out comparison reports calibration errors
without a per-row acceptance tolerance. No divider parameter was fitted.
For shared rslf records, the invariant records stored-output mismatches and
compares timing on the same dynamic trace; fixture output assertions still apply.
Move, compare and control costs remain profile assumptions, not new measurements.
These bounds are conditional on those costs; cold dependency estimates and fixed
memory-residency assertions remain scenarios as described above.

## Loop bounds (`bounds --loop`, needs `kernel.loop`)

Vocabulary from Rau, *Iterative Modulo Scheduling* (HPL-94-115):

- `ResMII`: max over resource terms per iteration (core issue events, per-context spacing,
  occupancies).
- `RecMII`: max over recurrence circuits of total latency / total distance. Register and flag
  recurrences have distance 1 (a value read before it is written in the body comes from the
  previous iteration); memory-carried recurrences must be declared in
  `loop.memory_carried [{from, to, distance}]`. Computed by binary search with Bellman-Ford
  positive-cycle detection, then snapped to a rational.
- `MII = max(ResMII, ceil(RecMII))`: lower bound on steady-state cycles per iteration for any
  modulo schedule under the model.
- `iteration_critical_path`: longest distance-0 chain in one iteration: the latency of one
  iteration, not the throughput. A loop can have II 4 and a 17-cycle iteration.

Under `line_tracking` the loop bound assumes steady-state L1 hits; use `fixed_level` to bound a
miss-dominated loop.

## Scheduling explorer (`schedule`)

Beam covers up to 60 instructions. Its pruning bound uses only invariant trace
issue, same-context spacing and L1-port terms; UV-both prevents pairing without
adding an issue event. Order-sensitive dependency/memory terms are excluded.
Prefix timing ranks candidates, never bounds them. This is a conditional model bound.
`max_states` counts expanded prefixes, each with at most body-length successors;
`beam_width` limits retained prefixes. The baseline/list seed is separate fixed
preparation (`list_steps`); `orders_evaluated` includes baseline. Fixed input,
profile, seed and budgets give deterministic work, without wall-clock selection.
`space_exhausted` requires every legal order explored without width/budget truncation.
A long-search bound hit is reported separately. Otherwise the result is best found,
not proven optimal; `ok` means a complete evaluated candidate, even after a budget hit.
List supports longer bodies with bounded `lookahead`; beam reports `list_cycles` and its delta.
Modulo tries integer IIs from existing MII upward, greedily placing a fixed order.
Each attempted cycle consumes a state; failure at a smaller II proves no infeasibility.
Checks cover carried hazards, declared memory recurrences, latency/AGI, U/V pairing,
cyclic spacing, L1 ports and x87 occupancy/holds from the timing engine. X87 resource
reservations conservatively include operand-load lead-in. Estimates assume L1 with
no decode/refill stalls. Gather/scatter, prefetch, fences, no-read stores and serial
division/control resources are unsupported. No II is claimed minimal; placement
budget exhaustion yields `budget_exhausted`. Methods/output: `scheduling-explorer.md`.
## Reading a result

`binding_term` names the constraint that sets the bound. Compare it with the simulated
candidate's `limiting_constraints`: when the candidate is far above the bound and the binding
term is `dependency_critical_path`, more independent chains or software pipelining help; when it
is `per_context_issue_spacing`, more contexts or fewer instructions; when `core_issue_events`,
only fewer instructions or better pairing.
