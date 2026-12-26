"""The supported IMCI/K1OM instruction subset.

Each entry says: timing class, Intel-order operand roles, whether exact functional
semantics are implemented, and notes. Anything not in this table is rejected as
unsupported: it never gets a default cost.

Operand role syntax (Intel operand order: destination first):
  w:   written          r:   read          rw:  read and written
  a:   address only (lea)                   t:   branch target label
  kinds after the colon: g (gpr, any width), v (zmm), k (mask), m (memory), i (immediate),
  x (x87 st register), combinations such as gm, gmi, vm, km, xm, xgm; mi = memory with a
  vector index (gather/scatter). A spec's "ops" may be a list of alternatives (different arities).
"""

CLASSES = {
    "scalar_alu":        {"pipes": "UV", "latency": "latency.scalar_alu", "kind": "scalar"},
    "scalar_rmw":        {"pipes": "UV", "latency": "latency.scalar_alu", "kind": "rmw"},
    "scalar_imul":       {"pipes": "U", "latency": "latency.scalar_imul", "kind": "scalar", "occupancy": "occupancy.scalar_imul"},
    "scalar_idiv":       {"pipes": "UV_both", "latency": "latency.scalar_idiv", "kind": "scalar", "occupancy": "latency.scalar_idiv"},
    "scalar_load":       {"pipes": "UV", "latency": "memory", "kind": "load"},
    "scalar_store":      {"pipes": "UV", "latency": None, "kind": "store"},
    "branch":            {"pipes": "UV", "latency": None, "kind": "branch"},
    "indirect_transfer":  {"pipes": "U", "latency": None, "kind": "branch"},
    "mask_op":           {"pipes": "UV", "latency": "latency.mask_op", "kind": "scalar"},
    "vector_arith":      {"pipes": "U", "latency": "latency.vector_arith", "kind": "vector"},
    "vector_long":       {"pipes": "U", "latency": "latency.vector_long", "kind": "vector"},
    "vector_convert_df": {"pipes": "U", "latency": "latency.vector_convert_df", "kind": "vector"},
    "vector_load":       {"pipes": "U", "latency": "memory", "kind": "load"},
    "vector_store":      {"pipes": "UV", "latency": None, "kind": "store"},
    "vector_packstore":  {"pipes": "UV", "latency": None, "kind": "store"},
    "vector_gather":     {"pipes": "U", "latency": "gather", "kind": "gather", "occupancy": "occupancy.gather_cycles_per_line"},
    "vector_scatter":    {"pipes": "UV_both", "latency": None, "kind": "scatter", "occupancy": "occupancy.scatter_cycles_per_line"},
    "prefetch_l1":       {"pipes": "UV", "latency": None, "kind": "prefetch"},
    "prefetch_l2":       {"pipes": "UV", "latency": None, "kind": "prefetch"},
    "x87_add":           {"pipes": "U", "latency": "latency.x87_add", "kind": "x87"},
    "x87_mul":           {"pipes": "U", "latency": "latency.x87_mul", "kind": "x87", "occupancy": "occupancy.x87_mul"},
    "x87_div":           {"pipes": "U", "latency": "latency.x87_div", "kind": "x87", "occupancy": "occupancy.x87_div"},
    "x87_sqrt":          {"pipes": "U", "latency": "latency.x87_sqrt", "kind": "x87", "occupancy": "latency.x87_sqrt"},
    "x87_move":          {"pipes": "U", "latency": "latency.x87_move", "kind": "x87"},
    "x87_load":          {"pipes": "U", "latency": "memory", "kind": "x87load"},
    "x87_store":         {"pipes": "U", "latency": None, "kind": "x87store"},
    "x87_compare":       {"pipes": "U", "latency": "latency.x87_compare", "kind": "x87"},
    "x87_control":       {"pipes": "UV_both", "latency": "latency.x87_control", "kind": "x87"},
    "fence":             {"pipes": "UV_both", "latency": "latency.fence", "kind": "fence"},
    "locked_rmw":        {"pipes": "UV_both", "latency": "latency.fence", "kind": "rmw", "occupancy": "latency.fence"},
    "call":              {"pipes": "U", "latency": None, "kind": "branch"},
    "ret":               {"pipes": "U", "latency": None, "kind": "branch"},
}

FLAGS = ("ZF", "SF", "CF", "OF", "PF")
SWIZZLES = ("cdab", "badc", "dacb", "aaaa", "bbbb", "cccc", "dddd")
# Every modifier name there is. Which of them an instruction takes depends on the instruction: see FORMS.
BROADCASTS = ("1to16", "4to16", "1to8", "4to8")
CONVERSIONS = ("float16", "uint8", "sint8", "uint16", "sint16")
# What the vector operand of an instruction may carry: (broadcasts, conversions, register swizzles).
# R27 Tables 2.4 to 2.13 (pp.30-35), Table 4.2 (p.60) and the table of each instruction.
_INT = ("uint8", "sint8", "uint16", "sint16")
FORMS = {
    "sf32": (("1to16", "4to16"), ("float16", "uint8", "uint16", "sint16"), True),   # float32 operand; code 101 (sint8): see UNORM8
    "si32": (("1to16", "4to16"), _INT, True),                                       # int32 operand
    "s64": (("1to8", "4to8"), (), True),                                            # float64 or int64 operand
    "half32": (("1to8", "4to8"), (), True),                                         # eight 32-bit elements (vcvtps2pd): 32, 4 or 16 bytes
    "group32": (("4to16",), (), False),                                             # vpmadd233d, vfmadd233ps
    "load_ps": ((), CONVERSIONS, True),                                             # loads and stores of float32
    "load_d": ((), _INT, True),                                                     # loads and stores of int32
    "load_64": ((), (), True),
    "none": ((), (), False),
}
# Memory conversion code 101, which the assembler spells {sint8}, reads a byte as byte / 255 in these two
# (card, S18-203). Other float32 arithmetic with it was not tested and is refused.
UNORM8 = ("vfmadd231ps", "vmulps")

INSTRUCTIONS = {}


def _add(name, cls, ops, fn=None, flags_w=False, flags_r=False, mem_size=None, note="", aliases=(), **extra):
    rec = {"name": name, "class": cls, "ops": ops, "fn": fn, "flags_w": flags_w, "flags_r": flags_r,
           "mem_size": mem_size, "note": note}
    rec.update(extra)
    INSTRUCTIONS[name] = rec
    for a in aliases:
        INSTRUCTIONS[a] = dict(rec, name=a, alias_of=name)


# ---- scalar integer -------------------------------------------------------------
for _n in ("add", "sub", "and", "or", "xor", "adc", "sbb"):
    _add(_n, "scalar_alu", ["rw:gm", "r:gmi"], fn="alu2", flags_w=True, flags_r=(_n in ("adc", "sbb")),
         note="register or memory destination (memory destination is a read-modify-write, class scalar_rmw)")
_add("cmp", "scalar_alu", ["r:gm", "r:gmi"], fn="cmp", flags_w=True)
_add("test", "scalar_alu", ["r:gm", "r:gi"], fn="test", flags_w=True)
_add("bt", "scalar_alu", ["r:gm", "r:gi"], fn="bt", flags_w=True, note="CF = selected bit; other flags left unchanged (undefined)")
_add("mov", "scalar_alu", ["w:gm", "r:gmi"], fn="mov", note="8/16/32/64-bit register or memory move; memory forms take the load/store class")
_add("movabs", "scalar_alu", ["w:g", "r:i"], fn="mov")
_add("lea", "scalar_alu", ["w:g", "a:m"], fn="lea")
for _n, _sw, _dw, _sx in (("movslq", 32, 64, True), ("movsbl", 8, 32, True), ("movsbq", 8, 64, True), ("movswl", 16, 32, True), ("movswq", 16, 64, True),
                           ("movzbl", 8, 32, False), ("movzbq", 8, 64, False), ("movzwl", 16, 32, False), ("movzwq", 16, 64, False),
                           ("movsbw", 8, 16, True), ("movzbw", 8, 16, False)):
    _add(_n, "scalar_alu", ["w:g", "r:gm"], fn="movx", src_width=_sw, dst_width=_dw, sign=_sx, mem_size=_sw // 8)
# Sign/zero extension: no KNC source for their cost (R02 p.34 Table 3-1 lists no MOVSX/MOVZX); the timing
# model charges latency.scalar_extend_extra on top of mov/load and pairs them per pairing.extend_v_pairs
# (both evidence E, assumed in every profile).
EXTEND_OPS = frozenset(("movslq", "movsbl", "movsbq", "movswl", "movswq", "movzbl", "movzbq", "movzwl", "movzwq",
                        "movsbw", "movzbw", "cltq", "cltd", "cqto"))
_add("cltq", "scalar_alu", [], fn="cltq", note="rax = sign-extend eax")
_add("cltd", "scalar_alu", [], fn="cltd", note="edx = sign of eax")
_add("cqto", "scalar_alu", [], fn="cqto", note="rdx = sign of rax")
# R27 pp.630-633, 637-638: register source only, 32 and 64 bits only. Cost: S18-277, one Xeon Phi 7120A, one thread: that of
# an add, but two lzcnt never issue together (ONE_PER_SLOT). R02 p.34 lists all three for the V pipe.
BIT_COUNTS = frozenset(("popcnt", "lzcnt", "tzcnt"))
ONE_PER_SLOT = frozenset(("lzcnt",))
for _n in sorted(BIT_COUNTS):
    _add(_n, "scalar_alu", ["w:g", "r:g"], fn="bitcount", flags_w=True, widths=(32, 64),
         note="register source, 32 or 64 bits; costs what an add costs%s (measured, S18-277, one thread)" %
              (", but two never issue together" if _n in ONE_PER_SLOT else ""))
_add("inc", "scalar_alu", ["rw:gm"], fn="incdec", flags_w=True, note="does not change CF")
_add("dec", "scalar_alu", ["rw:gm"], fn="incdec", flags_w=True, note="does not change CF")
_add("neg", "scalar_alu", ["rw:gm"], fn="neg", flags_w=True)
_add("not", "scalar_alu", ["rw:gm"], fn="not")
for _n in ("shl", "shr", "sar", "sal"):
    _add(_n, "scalar_alu", [["rw:gm", "r:gi"], ["rw:gm"]], fn="shift", flags_w=True,
         note="immediate or %cl count; CF per the SDM, OF only defined for a count of 1 (left unchanged otherwise)")
_add("imul", "scalar_imul", [["rw:g", "r:gmi"], ["w:g", "r:gm", "r:i"], ["r:gm"]], fn="imul", flags_w=True,
     note="two- and three-operand forms are exact; the one-operand rdx:rax form is unsupported")
_add("idiv", "scalar_idiv", ["r:gm"], fn="idiv", flags_w=True, signed=True, note="rdx:rax / src; latency.scalar_idiv must be known")
_add("div", "scalar_idiv", ["r:gm"], fn="idiv", flags_w=True, signed=False)
_add("push", "scalar_store", ["r:gmi"], fn="push", mem_size=8, note="rsp -= 8; store")
_add("pop", "scalar_load", ["w:gm"], fn="pop", mem_size=8, note="load; rsp += 8")
_add("leave", "scalar_load", [], fn="leave", mem_size=8, note="rsp = rbp; pop rbp")
_add("nop", "scalar_alu", [], fn="nop", note="costs an issue slot only")
_add("movzx", "scalar_alu", ["w:g", "r:gm"], fn=None, note="use the GAS mnemonics movzbl/movzwl/movzbq/movzwq")
_add("call", "call", ["t"], fn="call", mem_size=8,
     note="pushes the return address and enters the callee when it is in the region; otherwise the callee must be declared in the kernel's 'calls' (costed stub)")
_add("ret", "ret", [], fn="ret", mem_size=8, note="pops the return address; returning to the entry sentinel ends the stream")
_add("xchg", "scalar_alu", ["rw:g", "rw:g"], fn="xchg", note="register-register exchange only (the memory form is implicitly locked: use lock_xchg)")
_add("sahf", "scalar_alu", [], fn="sahf", flags_w=True, note="SF, ZF, PF, CF from AH (AF not modeled); OF unchanged")
for _n in ("cmove", "cmovne", "cmovl", "cmovg", "cmovle", "cmovge", "cmova", "cmovb", "cmovae", "cmovbe"):
    _add(_n, "scalar_alu", ["rw:g", "r:gm"], fn=None, note="KNC has no CMOV; -march=knc never emits it (S1-04)")

# ---- branches and setcc ------------------------------------------------------------
_COND = {"z": "zf", "e": "zf", "nz": "nzf", "ne": "nzf", "l": "lt", "nge": "lt", "ge": "ge", "nl": "ge", "g": "gt", "nle": "gt",
         "le": "le", "ng": "le", "b": "cf", "c": "cf", "nae": "cf", "ae": "ncf", "nb": "ncf", "nc": "ncf", "a": "a", "nbe": "a",
         "be": "be", "na": "be", "s": "sf", "ns": "nsf", "p": "pf", "pe": "pf", "np": "npf", "po": "npf"}
_add("jmp", "branch", ["t"], fn="jmp")
_add("indirect_transfer", "indirect_transfer", [], fn="indirect_transfer",
     note="indirect transfers are accepted when never executed")
_add("jmp_table", "branch", ["r:g"], fn="jmp_table", note="resolved read-only switch table; indirect prediction follows the branch scenario (assumed)")
for _suf, _c in _COND.items():
    _add("j" + _suf, "branch", ["t"], fn="jcc", flags_r=True, cond=_c)
    _add("set" + _suf, "scalar_alu", ["w:gm"], fn="setcc", flags_r=True, cond=_c, mem_size=1)
_add("jkzd", "branch", ["r:k", "t"], fn="jk", cond="kz", note="branch if mask is zero")
_add("jknzd", "branch", ["r:k", "t"], fn="jk", cond="knz", note="branch if mask is nonzero")

# ---- mask ops ------------------------------------------------------------------------
_add("kmov", "mask_op", ["w:kg", "r:kg"], fn="kmov", note="k<-k, k<-gpr (low 16 bits), gpr<-k (zero-extended)")
for _n in ("kand", "kor", "kxor", "kxnor", "kandn", "kandnr"):
    _add(_n, "mask_op", ["rw:k", "r:k"], fn="klogic")
_add("knot", "mask_op", ["w:k", "r:k"], fn="knot")
_add("kortest", "mask_op", ["r:k", "r:k"], fn="kortest", flags_w=True, note="ZF = (k1|k2)==0, CF = (k1|k2)==0xffff")

# ---- vector FP ------------------------------------------------------------------------
for _fmt, _suf in (("f32", "ps"), ("f64", "pd")):
    for _op, _k in (("vadd", "add"), ("vsub", "sub"), ("vsubr", "subr"), ("vmul", "mul")):
        _add(_op + _suf, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vfp2", fmt=_fmt, opk=_k, mem_size=64)
    for _op in ("vmax", "vmin"):
        _add(_op + _suf, "vector_arith", ["w:v", "r:v", "r:vm"], fn=None, mem_size=64,
             note="not an IMCI instruction (R27 lists vgmaxps/vgminps/vgmaxpd/vgminpd); GCC-KNC never emits it")
    _add("vgmax" + _suf, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vgminmax", fmt=_fmt, want_max=True, mem_size=64,
         note="R27 FpMax: a NaN operand returns the other operand, two NaNs the first (unquieted); max(-0,+0) returns the second source; DAZ applies, no FTZ")
    _add("vgmin" + _suf, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vgminmax", fmt=_fmt, want_max=False, mem_size=64,
         note="R27 FpMin: a NaN operand returns the other operand, two NaNs the first; min(-0,+0) returns the first source; DAZ applies, no FTZ")
    _add("vgetexp" + _suf, "vector_arith", ["w:v", "r:vm"], fn="vgetexp", fmt=_fmt, mem_size=64,
         note="unbiased exponent as a float; denormals normalized first unless DAZ; 0 -> -inf, inf -> +inf, NaN quieted (R27 pp.313-317)")
    _add("vgetmant" + _suf, "vector_arith", ["w:v", "r:vm", "r:i"], fn="vgetmant", fmt=_fmt, mem_size=64,
         note="significand normalized to the interval imm[1:0] ([1,2) [1/2,2) [1/2,1) [3/4,3/2)) with sign control imm[3:2] (keep, zero, NaN if negative); 0 and inf pass through (R27 pp.319-326)")
    _add("vfixupnan" + _suf, "vector_arith", ["rw:v", "r:v", "r:vm"], fn="vfixupnan", fmt=_fmt, mem_size=64,
         note="fix-up of special values of src1 by a 21-bit token table in src2 (classes -inf, <0, -0, +0, >0, +inf; tokens no change, -inf, -0, +0, +inf, QNaN, NMAX, -NMAX); NaN passes through quieted (R27 pp.193-198)")
    for _base, _negp, _negc in (("vfmadd", False, False), ("vfmsub", False, True), ("vfnmadd", True, False), ("vfnmsub", True, True)):
        _add("%s132%s" % (_base, _suf), "vector_arith", ["rw:v", "r:v", "r:vm"], fn="vfma", fmt=_fmt, form="132", negp=_negp, negc=_negc, mem_size=64)
        _add("%s213%s" % (_base, _suf), "vector_arith", ["rw:v", "r:v", "r:vm"], fn="vfma", fmt=_fmt, form="213", negp=_negp, negc=_negc, mem_size=64)
        _add("%s231%s" % (_base, _suf), "vector_arith", ["rw:v", "r:v", "r:vm"], fn="vfma", fmt=_fmt, form="231", negp=_negp, negc=_negc, mem_size=64)
    _add("vcmp" + _suf, "vector_arith", ["w:k", "r:v", "r:vm", "r:i"], fn="vcmp", fmt=_fmt, mem_size=64,
         note="predicate immediate: 0 eq, 1 lt, 2 le, 3 unord, 4 neq, 5 nlt, 6 nle, 7 ord")
    for _pred, _pn in enumerate(("eq", "lt", "le", "unord", "neq", "nlt", "nle", "ord")):
        _add("vcmp%s%s" % (_pn, _suf), "vector_arith", ["w:k", "r:v", "r:vm"], fn="vcmp", fmt=_fmt, fixed_pred=_pred, mem_size=64)
    _add("vblendm" + _suf, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vblendm", fmt=_fmt, mem_size=64, note="dst = mask ? src2 : src1 per lane")
_FIX = "imm bits 6:4 give the fraction bits (0 4 5 8 16 24 31 32); bit 7 is #UD"
_I2F = "rounds by MXCSR.RC or the static mode of a register source, not by imm bits 1:0 (R27 pp.157-158, 177-178); " + _FIX
_F2I = "imm bits 1:0 rounding (0 rn, 1 rd, 2 ru, 3 rz); NaN gives 0, out of range the nearest representable value (R27 pp.161-176, card S5-02)"
_add("vcvtfxpntdq2ps", "vector_arith", ["w:v", "r:vm", "r:i"], fn="vcvt_i2f", signed=True, mem_size=64, note=_I2F)
_add("vcvtfxpntudq2ps", "vector_arith", ["w:v", "r:vm", "r:i"], fn="vcvt_i2f", signed=False, mem_size=64, note=_I2F)
_add("vcvtfxpntps2dq", "vector_arith", ["w:v", "r:vm", "r:i"], fn="vcvt_f2i", signed=True, mem_size=64, note=_F2I + "; " + _FIX)
_add("vcvtfxpntps2udq", "vector_arith", ["w:v", "r:vm", "r:i"], fn="vcvt_f2i", signed=False, mem_size=64, note=_F2I + "; " + _FIX)
_add("vcvtfxpntpd2dq", "vector_convert_df", ["w:v", "r:vm", "r:i"], fn="vcvt_d2i", signed=True, mem_size=64, note="8 doubles -> 8 int32 in the low lanes, under the mask; upper lanes always zero (documented: R27 p.162; card S5-02); " + _F2I)
_add("vcvtfxpntpd2udq", "vector_convert_df", ["w:v", "r:vm", "r:i"], fn="vcvt_d2i", signed=False, mem_size=64, note="as vcvtfxpntpd2dq, unsigned (R27 p.166)")
_add("vcvtps2pd", "vector_convert_df", ["w:v", "r:vm"], fn="vcvt_s2d", mem_size=32, note="low 8 floats, or 8 floats from 32 bytes of memory -> 8 doubles (exact; R27 pp.184-186); latency assumed equal to pd->dq (7)")
_add("vcvtpd2ps", "vector_convert_df", ["w:v", "r:vm"], fn="vcvt_d2s", mem_size=64, note="8 doubles -> low 8 floats, under the mask; upper lanes always zero (documented: R27 p.181; card S5-02); rounding per numerical policy")
_RND = "round to a whole number, or to a multiple of 2^-n, with the immediate's rounding mode; NaN quieted; "
_add("vrndfxpntps", "vector_arith", ["w:v", "r:vm", "r:i"], fn="vrnd", fmt="f32", mem_size=64, note=_RND + _FIX)
_add("vrndfxpntpd", "vector_arith", ["w:v", "r:vm", "r:i"], fn="vrnd", fmt="f64", mem_size=64, note=_RND + _FIX + "; cost assumed equal to vrndfxpntps (not measured)")
_add("vrcp23ps", "vector_long", ["w:v", "r:vm"], fn="vrcp23", mem_size=64, approximate=True,
     note="APPROXIMATE value: the correctly rounded reciprocal stands in for the hardware's 0.912-ulp result (R27 p.577), special values and flags per Table 6.26; "
          "results that depend on the exact bits are marked approximate; the characterization plan captures the 2^23-entry table that makes it exact")
_add("vrsqrt23ps", "vector_long", ["w:v", "r:vm"], fn="vrsqrt23", mem_size=64, approximate=True,
     note="APPROXIMATE value: the correctly rounded reciprocal square root stands in for the hardware's 0.775-ulp result (R27 p.588), special values and flags per Table 6.29")
_add("vlog2ps", "vector_long", ["w:v", "r:vm"], fn=None, mem_size=64, note="timing only")
_add("vexp223ps", "vector_long", ["w:v", "r:vm"], fn="vexp223", mem_size=64, approximate=True,
     note="2^x of an int32 with 24 fraction bits. APPROXIMATE value: the correctly rounded power stands in for the hardware's 0.99-ulp result (R27 p.190); "
          "whole numbers, the two limits (0 and +inf) and tiny results (flushed to 0) are exact")
_add("vscaleps", "vector_arith", ["w:v", "r:v", "r:vm"], fn="vscale", mem_size=64,
     note="src1 * 2^int32(src2) rounded like vmulps (rounding override or MXCSR.RC; FTZ/DAZ); out of range gives inf or 0 (R27 pp.591-592)")
_add("vpermd", "vector_long", ["w:v", "r:v", "r:vm"], fn="vpermd", mem_size=64, note="dword permute: dst[i] = src2[idx[i] & 15]")
_add("vpermf32x4", "vector_long", ["w:v", "r:vm", "r:i"], fn="vpermf32x4", mem_size=64, note="128-bit group permute: group i <- group (imm >> 2i) & 3")

# ---- vector int32 / int64 -----------------------------------------------------------------
for _n, _k in (("vpaddd", "add"), ("vpsubd", "sub"), ("vpsubrd", "subr"), ("vpandd", "and"), ("vpord", "or"), ("vpxord", "xor"), ("vpandnd", "andn"),
               ("vpmulld", "mullo"), ("vpmulhd", "mulhs"), ("vpmulhud", "mulhu"), ("vpminsd", "mins"), ("vpmaxsd", "maxs"), ("vpminud", "minu"), ("vpmaxud", "maxu"),
               ("vpsllvd", "shlv"), ("vpsrlvd", "shrv"), ("vpsravd", "sarv")):
    _add(_n, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vint2", opk=_k, mem_size=64)
_add("vpmadd231d", "vector_arith", ["rw:v", "r:v", "r:vm"], fn="vpmadd231d", mem_size=64,
     note="dst = dst + low32(src1 * src2) per lane; costed like vpmulld (class vector_arith; the integer multiply latency is not measured separately)")
# Not measured on the card: costed like vpaddd and vpmadd231d (class vector_arith); the mask result like that of a compare.
_NOCOST = "; cost assumed equal to the other vector arithmetic (not measured)"
for _n, _k in (("vpadcd", "adc"), ("vpaddsetcd", "addsetc"), ("vpsbbd", "sbb"), ("vpsbbrd", "sbbr"), ("vpsubsetbd", "subsetb"), ("vpsubrsetbd", "subrsetb")):
    _add(_n, "vector_arith", ["rw:v", "rw:k", "r:vm"], fn="vcarry", opk=_k, mem_size=64,
         note="carry or borrow of each lane in the second operand's mask bit; lanes the write mask leaves out keep both (R27 pp.429, 435, 524, 527, 562, 565)" + _NOCOST)
for _n, _k in (("vpaddsetsd", "i32"), ("vaddsetsps", "f32")):
    _add(_n, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vsetsign", fmt=_k, mem_size=64, writes_mask=True,
         note="sum; the sign of each result goes into the write mask itself (R27 pp.120, 438)" + _NOCOST)
for _n, _k in (("vpmadd233d", "i32"), ("vfmadd233ps", "f32")):
    _add(_n, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vmadd233", fmt=_k, mem_size=64,
         note="src1 * scale + bias, scale = element 1 and bias = element 0 of each group of four of src2 (R27 pp.224-226, 493-495)" + _NOCOST)
for _n, _k in (("vpandq", "and"), ("vporq", "or"), ("vpxorq", "xor"), ("vpandnq", "andn")):
    _add(_n, "vector_arith", ["w:v", "r:v", "r:vm"], fn="vint2q", opk=_k, mem_size=64, note="64-bit logic (KNC has no 64-bit integer arithmetic)")
for _n, _k in (("vpslld", "shl"), ("vpsrld", "shr"), ("vpsrad", "sar")):
    _add(_n, "vector_arith", ["w:v", "r:vm", "r:i"], fn="vshift_imm", opk=_k, mem_size=64)
_add("vpcmpd", "vector_arith", ["w:k", "r:v", "r:vm", "r:i"], fn="vpcmp", signed=True, mem_size=64, note="predicate: 0 eq, 1 lt, 2 le, 4 ne, 5 nlt, 6 nle")
_add("vpcmpud", "vector_arith", ["w:k", "r:v", "r:vm", "r:i"], fn="vpcmp", signed=False, mem_size=64)
for _n, _pred in (("vpcmpeqd", 0), ("vpcmpltd", 1), ("vpcmpled", 2), ("vpcmpneqd", 4), ("vpcmpnltd", 5), ("vpcmpnled", 6), ("vpcmpgtd", 6)):
    _add(_n, "vector_arith", ["w:k", "r:v", "r:vm"], fn="vpcmp", signed=True, fixed_pred=_pred, mem_size=64)
for _n, _pred in (("vpcmpequd", 0), ("vpcmpltud", 1), ("vpcmpleud", 2), ("vpcmpnequd", 4), ("vpcmpnltud", 5), ("vpcmpnleud", 6)):
    _add(_n, "vector_arith", ["w:k", "r:v", "r:vm"], fn="vpcmp", signed=False, fixed_pred=_pred, mem_size=64)
_add("vpblendmd", "vector_arith", ["w:v", "r:v", "r:vm"], fn="vblendm", fmt="i32", mem_size=64, note="dst = mask ? src2 : src1 per dword lane (the mask selects, it does not write-mask)")
_add("vpblendmq", "vector_arith", ["w:v", "r:v", "r:vm"], fn="vblendm", fmt="i64", mem_size=64)
_add("stmxcsr", "scalar_store", ["w:m"], fn="stmxcsr", mem_size=4, note="stores MXCSR (RC, FTZ, DAZ, masks, sticky flags); the twin keeps MXCSR from the numerical policy and the flags its vector operations raise")
_add("vpbroadcastd", "vector_load", ["w:v", "r:m"], fn="vbroadcast", elem=4, mem_size=4, note="dword broadcast from memory")
_add("vbroadcastss", "vector_load", ["w:v", "r:m"], fn="vbroadcast", elem=4, mem_size=4)
_add("vbroadcastsd", "vector_load", ["w:v", "r:m"], fn="vbroadcast", elem=8, mem_size=8)
_add("vpbroadcastq", "vector_load", ["w:v", "r:m"], fn="vbroadcast", elem=8, mem_size=8)
for _n in ("vbroadcastf32x4", "vbroadcasti32x4"):
    _add(_n, "vector_load", ["w:v", "r:m"], fn="vbroadcast4", elem=4, mem_size=16, note="16-byte group broadcast to 4 groups")
for _n in ("vbroadcastf64x4", "vbroadcasti64x4"):
    _add(_n, "vector_load", ["w:v", "r:m"], fn="vbroadcast4", elem=8, mem_size=32)

# ---- vector memory --------------------------------------------------------------------------
for _n in ("vmovaps", "vmovapd", "vmovdqa32", "vmovdqa64"):
    _add(_n, "vector_load", ["w:vm", "r:vm"], fn="vmov", mem_size=64,
         note="register<->aligned memory, masked merge; store forms take the vector_store class; {float16}/{uint8}/... up- and down-conversions on the memory side")
for _n in ("vmovnrngoaps", "vmovnraps", "vmovnrngoapd", "vmovnrapd"):
    _add(_n, "vector_store", ["w:m", "r:v"], fn="vstore_ngo", mem_size=64, note="no-read store; functionally a store, timing as a store without a fill")
for _half in ("l", "h"):
    for _suf, _elem in (("ps", 4), ("pd", 8), ("d", 4), ("q", 8)):
        _add("vloadunpack%s%s" % (_half, _suf), "vector_load", ["rw:v", "r:m"], fn="vunpack", half=_half, elem=_elem, mem_size=64,
             note="unpacking load half: the lanes the mask selects lie side by side in memory; l takes those before the next 64-byte boundary, h those at or after it; other lanes keep their value; up-conversions on the memory operand")
        _add("vpackstore%s%s" % (_half, _suf), "vector_packstore", ["w:m", "r:v"], fn="vpackstore", half=_half, elem=_elem, mem_size=64,
             note="packing store half: the lanes the mask selects are stored side by side; halves as in the load; down-conversions on the register operand")
_add("vgatherdps", "vector_gather", ["w:v", "r:mi"], fn="vgather", elem=4, fmt="f32", note="dword gather with masked completion: gathered lanes have their mask bit cleared")
_add("vpgatherdd", "vector_gather", ["w:v", "r:mi"], fn="vgather", elem=4, fmt="i32")
_add("vgatherdpd", "vector_gather", ["w:v", "r:mi"], fn="vgather", elem=8, fmt="f64", note="8 doubles; the low 8 dword indices are used")
_add("vpgatherdq", "vector_gather", ["w:v", "r:mi"], fn="vgather", elem=8, fmt="i64")
_add("vscatterdps", "vector_scatter", ["w:mi", "r:v"], fn="vscatter", elem=4, note="dword scatter with masked completion; occupancy.scatter_cycles_per_line must be known")
_add("vpscatterdd", "vector_scatter", ["w:mi", "r:v"], fn="vscatter", elem=4)
_add("vscatterdpd", "vector_scatter", ["w:mi", "r:v"], fn="vscatter", elem=8)
_add("vpscatterdq", "vector_scatter", ["w:mi", "r:v"], fn="vscatter", elem=8)
# R01 p.164: VPREFETCH0, VPREFETCHNTA, VPREFETCHE0 and VPREFETCHENTA target the L1;
# VPREFETCH1, VPREFETCH2, VPREFETCHE1 and VPREFETCHE2 target the L2.
for _n in ("vprefetch0", "vprefetche0", "vprefetchnta", "vprefetchenta"):
    _add(_n, "prefetch_l1", ["r:m"], fn="prefetch", level="l1", mem_size=64)
for _n in ("vprefetch1", "vprefetch2", "vprefetche1", "vprefetche2"):
    _add(_n, "prefetch_l2", ["r:m"], fn="prefetch", level="l2", mem_size=64)

# ---- x87 (GAS AT&T mnemonics; stack modeled exactly; extended precision with the control word) ----
_X87_MEM = {"s": 4, "l": 8, "t": 10}
for _suf, _sz in _X87_MEM.items():
    _add("fld" + _suf, "x87_load", ["r:m"], fn="x87", op="fld", mem_size=_sz)
    _add("fst" + _suf, "x87_store", ["w:m"], fn="x87", op="fst", mem_size=_sz, pop=False)
    _add("fstp" + _suf, "x87_store", ["w:m"], fn="x87", op="fst", mem_size=_sz, pop=True)
for _suf, _sz in (("s", 2), ("l", 4), ("q", 8)):
    _add("fild" + _suf, "x87_load", ["r:m"], fn="x87", op="fild", mem_size=_sz)
    _add("fistp" + _suf, "x87_store", ["w:m"], fn="x87", op="fistp", mem_size=_sz, pop=True, note="rounds with the control word's RC")
    _add("fisttp" + _suf, "x87_store", ["w:m"], fn="x87", op="fisttp", mem_size=_sz, pop=True, note="truncates")
    _add("fist" + _suf, "x87_store", ["w:m"], fn="x87", op="fistp", mem_size=_sz, pop=False)
_add("fld", "x87_move", ["r:x"], fn="x87", op="fld")
_add("fst", "x87_move", ["w:x"], fn="x87", op="fst", pop=False)
_add("fstp", "x87_move", ["w:x"], fn="x87", op="fst", pop=True)
_add("fldz", "x87_move", [], fn="x87", op="fldconst", const="zero")
_add("fld1", "x87_move", [], fn="x87", op="fldconst", const="one")
_add("fxch", "x87_move", [["r:x"], []], fn="x87", op="fxch")
_add("fchs", "x87_move", [], fn="x87", op="fchs")
_add("fabs", "x87_move", [], fn="x87", op="fabs")
_add("fsqrt", "x87_sqrt", [], fn="x87", op="fsqrt", note="correctly rounded in the control word's precision and RC; latency.x87_sqrt must be known")
for _op, _cls in (("fadd", "x87_add"), ("fsub", "x87_add"), ("fsubr", "x87_add"), ("fmul", "x87_mul"), ("fdiv", "x87_div"), ("fdivr", "x87_div")):
    _add(_op, _cls, [["rw:x", "r:x"], []], fn="x87", op=_op, pop=False,
         note="AT&T forms: '%st(i), %st' -> st0 = st0 OP st(i); '%st, %st(i)' -> st(i) = st0 OP st(i) for fsub/fdiv and st(i) OP st0 for fsubr/fdivr (GAS reversal); no operands -> faddp-like st(1), st0 with pop")
    _add(_op + "p", _cls, [["rw:x", "r:x"], []], fn="x87", op=_op, pop=True)
    for _suf, _sz in (("s", 4), ("l", 8)):
        _add(_op + _suf, _cls, ["r:m"], fn="x87", op=_op, mem=True, mem_size=_sz, note="memory source: st0 = st0 OP mem (OP reversed for fsubr/fdivr)")
for _op, _suf, _sz in ((op, suf, sz) for op in ("fiadd", "fisub", "fisubr", "fimul", "fidiv", "fidivr") for suf, sz in (("s", 2), ("l", 4))):
    _add(_op + _suf, "x87_add" if "mul" not in _op and "div" not in _op else ("x87_mul" if "mul" in _op else "x87_div"), ["r:m"], fn="x87", op=_op[1:], mem=True, mem_int=True, mem_size=_sz)
for _op in ("fcom", "fcomp", "fucom", "fucomp"):
    _add(_op, "x87_compare", [["r:x"], []], fn="x87", op="fcom", pop=_op.endswith("p"), unordered_ok=_op.startswith("fu"), note="sets C0/C2/C3 in the status word")
for _op in ("fcom", "fcomp"):
    for _suf, _sz in (("s", 4), ("l", 8)):
        _add(_op + _suf, "x87_compare", ["r:m"], fn="x87", op="fcom", pop=_op.endswith("p"), unordered_ok=False, mem=True, mem_size=_sz,
             note="compares st0 with a binary32/64 memory operand; sets C0/C2/C3")
_add("fcompp", "x87_compare", [], fn="x87", op="fcom", pop=2, unordered_ok=False)
_add("fucompp", "x87_compare", [], fn="x87", op="fcom", pop=2, unordered_ok=True)
for _op in ("fcomi", "fcomip", "fucomi", "fucomip"):
    _add(_op, "x87_compare", ["r:x", "r:x"], fn="x87", op="fcomi", pop=_op.endswith("p"), unordered_ok=_op.startswith("fu"), flags_w=True, note="sets ZF/PF/CF")
_add("fnstsw", "x87_control", ["w:gm"], fn="x87", op="fnstsw", mem_size=2, note="status word: C0 bit 8, C1 bit 9, C2 bit 10, C3 bit 14, TOP bits 11-13")
_add("fnstcw", "x87_control", ["w:m"], fn="x87", op="fnstcw", mem_size=2)
_add("fldcw", "x87_control", ["r:m"], fn="x87", op="fldcw", mem_size=2, note="RC bits 10-11 and PC bits 8-9 take effect for later instructions")
_add("fxam", "x87_compare", [], fn="x87", op="fxam", note="classifies st0 into C3/C2/C0 and its sign into C1 (empty 101, zero 100, normal 010, infinity 011, NaN 001, denormal 110)")
_add("ftst", "x87_compare", [], fn="x87", op="ftst", note="compares st0 with +0.0")
_add("frndint", "x87_add", [], fn="x87", op="frndint", note="rounds st0 to an integer with the control word's RC; costed as an x87 add (assumed)")
_add("fwait", "x87_move", [], fn="x87", op="nop")
_add("fnclex", "x87_control", [], fn="x87", op="nop")

# ---- fences ------------------------------------------------------------------------------------
for _n in ("add", "sub", "and", "or", "xor"):
    _add("lock_" + _n, "locked_rmw", ["rw:m", "r:gi"], fn="alu2", flags_w=True, base_op=_n,
         note="locked read-modify-write (also the publication fence 'lock add $0,(%rsp)'); exact on the sequential functional model; latency.fence must be known")
for _n in ("inc", "dec"):
    _add("lock_" + _n, "locked_rmw", ["rw:m"], fn="incdec", flags_w=True, base_op=_n)
_add("lock_xadd", "locked_rmw", ["rw:m", "rw:g"], fn="xadd", flags_w=True, note="tmp = mem; mem += reg; reg = tmp")
_add("lock_cmpxchg", "locked_rmw", ["rw:m", "r:g"], fn="cmpxchg", flags_w=True, note="compare rax with mem; equal: mem = reg, ZF=1; else rax = mem, ZF=0")
_add("lock_xchg", "locked_rmw", ["rw:m", "rw:g"], fn="xchg")
_add("mfence", "fence", [], fn=None, note="latency.fence must be known")


for _a, _b in (("fildll", "fildq"), ("fistpll", "fistpq"), ("fisttpll", "fisttpq"), ("fistll", "fistq")):
    if _b in INSTRUCTIONS:
        INSTRUCTIONS[_a] = dict(INSTRUCTIONS[_b], name=_a, alias_of=_b)


def _forms_of(name, rec):
    if not name.startswith("v") or name.startswith("vprefetch"):
        return "none"
    if rec["class"] in ("vector_load", "vector_store", "vector_packstore", "vector_gather", "vector_scatter"):
        if name.endswith(("pd", "q", "sd", "64x4", "dqa64")):
            return "load_64"
        return "load_ps" if name.endswith("ps") or name in ("vbroadcastss", "vbroadcastf32x4") else "load_d"
    if name in ("vpermd", "vpermf32x4", "vrcp23ps", "vrsqrt23ps", "vlog2ps", "vexp223ps"):
        return "none"
    if name in ("vpmadd233d", "vfmadd233ps"):
        return "group32"
    if name == "vcvtps2pd":
        return "half32"
    if name in ("vcvtfxpntdq2ps", "vcvtfxpntudq2ps", "vscaleps", "vfixupnanps"):
        return "si32"
    if name.startswith("vcvtfxpntps2"):
        return "sf32"
    if name.startswith(("vcvtpd2", "vcvtfxpntpd2")) or name.endswith(("pd", "q")) and name != "vpcmpd":
        return "s64"
    if name.endswith("ps"):
        return "sf32"
    return "si32"


for _n, _rec in INSTRUCTIONS.items():
    _rec["forms"] = _forms_of(_n, _rec)


def lookup(mnemonic):
    return INSTRUCTIONS.get(mnemonic.lower())


def class_info(cls):
    return CLASSES[cls]


def capabilities_table():
    rows = []
    for name in sorted(INSTRUCTIONS):
        rec = INSTRUCTIONS[name]
        if "alias_of" in rec:
            continue
        rows.append({"mnemonic": name, "class": rec["class"], "pipes": CLASSES[rec["class"]]["pipes"],
                     "functional": rec["fn"] is not None, "forms": rec["forms"], "note": rec.get("note", "")})
    return rows
