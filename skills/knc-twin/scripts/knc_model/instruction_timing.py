"""Shared instruction timing rules; ISA.CLASSES is the latency-key table.

Memory residency, resource reservations and issue scheduling belong to the caller.
The same result rule applies to an optimistic bound and a scheduled instruction.
"""
from . import isa

X87_ARITH = ("x87_add", "x87_mul", "x87_div", "x87_sqrt")


def reads(insn, ev):
    if ev is not None and ev.xreads is not None:
        return (insn.reads - {"x87"}) | ev.xreads
    return insn.reads


def writes(insn, ev):
    if ev is not None and ev.xwrites is not None:
        return (insn.writes - {"x87"}) | ev.xwrites
    return insn.writes


def forwards_flags(profile, producer, consumer):
    return (bool(consumer.spec.get("cond")) and
            [producer.op, "jcc"] in profile.get("pairing.dependent_pairs_allowed"))


def extend_extra(insn, get, assume):
    if insn.op not in isa.EXTEND_OPS:
        return 0
    assume("sign/zero extensions (movslq, movs*, movz*, cltq) cost a plain mov or scalar load plus latency.scalar_extend_extra "
           "and pair per pairing.extend_v_pairs: evidence E, inferred, no KNC source")
    return get("latency.scalar_extend_extra")


def note_bit_count(insn, assume):
    if insn.op in isa.BIT_COUNTS:
        assume("popcnt, lzcnt and tzcnt: cost measured with one thread only (S18-277, Xeon Phi 7120A), which cannot show a unit "
               "that stays busy for a second cycle; with more threads the cost is assumed")
    if insn.op in isa.ONE_PER_SLOT:
        assume("lzcnt: two never issue together (measured, S18-277); that one may issue behind another instruction rests on "
               "R02 p.34 and was not measured")


def result_latency(insn, get, assume, memory=None, l1=None, lines=1):
    """Cycles from issue to result; memory/l1 are resolved load-to-use costs.

    Without memory this returns the register-form latency (None for a load).
    X87 stack renaming comes from the functional trace, not a serial latency.
    """
    cls = insn.cls
    key = isa.CLASSES[cls]["latency"]
    if cls == "vector_gather":
        return get("latency.gather_first_line") + get("occupancy.gather_cycles_per_line") * (lines - 1)
    if memory is not None:
        if cls == "x87_load":
            return max(0, memory - l1) + get("latency.x87_load")
        if cls in X87_ARITH:
            return (max(0, memory - l1) + get("latency.x87_mem_operand_load") +
                    result_latency(insn, get, assume))
        if insn.folded_load:
            return max(0, memory - l1) + result_latency(insn, get, assume)
        if cls == "scalar_rmw":
            return memory + get(key)
        return memory + extend_extra(insn, get, assume)
    if key is None:
        return 0
    if key == "memory":
        return None
    if insn.has_swizzle and cls == "vector_arith":
        assume("a swizzled register source raises the operation to the long-vector latency (S6-03 swizzle_*.lat 6)")
        return get("latency.vector_long")
    note_bit_count(insn, assume)
    return get(key) + extend_extra(insn, get, assume)


def no_read_form(insn):
    """False for an ordinary access; "ordered" for vmovnraps/vmovnrapd (no read for ownership,
    globally ordered); "weak" for vmovnrngoaps/vmovnrngoapd (no read for ownership, weakly ordered).

    The two forms are costed apart: S8-01 C1 measures 156.41 ticks per line for the ordered form
    and 12.43 for the weakly ordered form on one thread over memory-sized data."""
    op = insn.op
    if op.startswith("vmovnrngo"):
        return "weak"
    if op.startswith("vmovnr"):
        return "ordered"
    return False


def vector_access(insn):
    """False for scalar accesses, True for plain vector loads/stores, "merge" for masked,
    converting or unpacking vector loads (longer measured load-to-use path)."""
    if insn.cls.startswith("scalar") or not (insn.cls.startswith("vector") or insn.folded_load or insn.has_conv):
        return False
    if insn.is_load and (insn.mask is not None or insn.has_conv or insn.op.startswith("vloadunpack")):
        return "merge"
    return True


