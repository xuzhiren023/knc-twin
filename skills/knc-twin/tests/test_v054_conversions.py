"""0.5.4: conversions, memory-operand forms and the carry instructions (K43 to K50).

Expected values are worked out from the KNC instruction manual (R27, page numbers in each class) and, where the
class says "card", from the project's probe on a Xeon Phi 7120P (S5-02). They are written as constants, or computed
here with Python integers and fractions, never with the engine's own code.
"""
import math
import random
import struct
import unittest
from fractions import Fraction

from helpers import kernel
from knc_model import asm, functional, isa
from knc_model.errors import InvalidInput, TwinError, Unsupported

SRC = 0x1000
OLD = 0x11111111


def f32(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


def f64(x):
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def words(values):
    return b"".join(struct.pack("<I", v & 0xFFFFFFFF) for v in values)


def qwords(values):
    return b"".join(struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF) for v in values)


def run(op, ops, z1=None, z2=None, z3=None, mem=b"", k1=None, k2=None, policy=None, **fields):
    """Run one instruction; zmm1 to zmm3, k1 (as write mask) and k2 are set, rax points at `mem`. Returns the context."""
    insns = []
    init = {"registers": {"rax": hex(SRC)}, "memory": []}
    for i, z in enumerate((z1, z2, z3), 1):
        if z is not None:
            z = list(z) + [0] * (16 - len(z))
            insns.append({"op": "vmovdqa32", "ops": ["zmm%d" % i, {"base": "rbx", "disp": 64 * i}]})
            init["memory"].append({"addr": hex(0x2000 + 64 * i), "hex": words(z).hex()})
    init["registers"]["rbx"] = hex(0x2000)
    for reg, name, k in (("rcx", "k1", k1), ("rdx", "k2", k2)):
        if k is not None:
            init["registers"][reg] = hex(k)
            insns.append({"op": "kmov", "ops": [name, {"rcx": "ecx", "rdx": "edx"}[reg]]})
    if mem:
        init["memory"].append({"addr": hex(SRC), "hex": (mem + bytes(-len(mem) % 64)).hex()})
    rec = dict({"op": op, "ops": ops}, **fields)
    if k1 is not None and "mask" not in rec:
        rec["mask"] = "k1"
    insns.append(rec)
    extra = {"numerical_policy": policy} if policy else {}
    interp, _, _ = functional.run_functional(kernel(insns, init=init, **extra))
    cx = interp.contexts[0]
    cx.assumptions = list(interp.assumptions)
    return cx


def m(**kw):
    return dict({"base": "rax"}, **kw)


class FloatToInt(unittest.TestCase):
    """K43. R27 pp.161-176: NaN gives 0, out of range the nearest representable value. Card: S5-02."""
    S = [(0x4F32D05E, 0x7FFFFFFF), (0x4F000000, 0x7FFFFFFF), (0x7F800000, 0x7FFFFFFF), (0x7FC00000, 0), (0xFFC00000, 0),
         (0x7F800001, 0), (f32(-3e9), 0x80000000), (0xFF800000, 0x80000000), (0xCF000000, 0x80000000), (0x4EFFFFFF, 0x7FFFFF80)]
    U = [(0x7FC00000, 0), (0xBF800000, 0), (0xFF800000, 0), (f32(5e9), 0xFFFFFFFF), (0x7F800000, 0xFFFFFFFF),
         (0x4F800000, 0xFFFFFFFF), (0x4F7FFFFF, 0xFFFFFF00), (f32(-0.25), 0), (0x4F32D05E, 0xB2D05E00)]

    def test_float32(self):
        for op, rows in (("vcvtfxpntps2dq", self.S), ("vcvtfxpntps2udq", self.U)):
            for imm in (0, 1, 2, 3):
                got = run(op, ["zmm1", "zmm2", imm], z2=[r[0] for r in rows]).zmm["zmm1"]
                self.assertEqual([hex(x) for x in got[:len(rows)]], [hex(r[1]) for r in rows], (op, imm))

    def test_float64(self):
        s = [(3e9, 0x7FFFFFFF), (2147483647.5, 0x7FFFFFFF), (math.inf, 0x7FFFFFFF), (math.nan, 0), (-3e9, 0x80000000),
             (-math.inf, 0x80000000), (-2147483648.5, 0x80000000), (7.0, 7)]
        u = [(math.nan, 0), (-1.0, 0), (-math.inf, 0), (5e9, 0xFFFFFFFF), (math.inf, 0xFFFFFFFF), (4294967295.0, 0xFFFFFFFF), (3e9, 3000000000), (-0.5, 0)]
        for op, rows in (("vcvtfxpntpd2dq", s), ("vcvtfxpntpd2udq", u)):
            got = run(op, ["zmm1", m(), 0], mem=qwords([f64(r[0]) for r in rows])).zmm["zmm1"]
            self.assertEqual([hex(x) for x in got[:8]], [hex(r[1]) for r in rows], op)

    def test_in_range_rounding_of_the_last_half(self):
        """2147483647.5 rounds into range when the mode is down or toward zero."""
        for imm in (1, 3):
            self.assertEqual(run("vcvtfxpntpd2dq", ["zmm1", m(), imm], mem=qwords([f64(2147483647.5)])).zmm["zmm1"][0], 0x7FFFFFFF)
        self.assertEqual(run("vcvtfxpntpd2dq", ["zmm1", m(), 3], mem=qwords([f64(-2147483648.5)])).zmm["zmm1"][0], 0x80000000)

    def test_no_claim_of_the_x86_indefinite_value(self):
        cx = run("vcvtfxpntps2dq", ["zmm1", "zmm2", 0], z2=[0x7FC00000])
        self.assertFalse([a for a in cx.assumptions if "indefinite" in a])


class UpperHalf(unittest.TestCase):
    """K44. R27 pp.161-168, 180-181: the mask covers the eight results; lanes 8 to 15 are always zero. Card: S5-02."""

    def test_mask_does_not_reach_the_upper_half(self):
        src = qwords([f64(float(i)) for i in range(1, 9)])
        for op, ops, conv in (("vcvtfxpntpd2dq", ["zmm1", m(), 0], int), ("vcvtfxpntpd2udq", ["zmm1", m(), 0], int), ("vcvtpd2ps", ["zmm1", m()], lambda i: f32(float(i)))):
            new = [conv(i) for i in range(1, 9)]
            for k in (0x0000, 0x000F, 0x00FF, 0xFF00, 0xFF05, 0xFFFF):
                want = [new[i] if k >> i & 1 else OLD for i in range(8)] + [0] * 8
                cx = run(op, ops, z1=[OLD] * 16, mem=src, k1=k)
                self.assertEqual(cx.zmm["zmm1"], want, (op, hex(k)))
                self.assertFalse([a for a in cx.assumptions if "upper 8" in a])


class IntToFloatRounding(unittest.TestCase):
    """K45. R27 pp.157-158, 177-178 and 63: MXCSR.RC (card: S5-02), or the static mode of a register source (manual only)."""
    BITS = [0x01000003, 0xFEFFFFFD]
    NEAREST, ZERO = [0x4B800002, 0xCB800002], [0x4B800001, 0xCB800001]
    DOWN, UP = [0x4B800001, 0xCB800002], [0x4B800002, 0xCB800001]

    def test_mxcsr_decides_and_the_immediate_does_not(self):
        for mode, want in (("rn", self.NEAREST), ("rz", self.ZERO), ("rd", self.DOWN), ("ru", self.UP)):
            for imm in range(4):
                for src in ("zmm2", m()):
                    cx = run("vcvtfxpntdq2ps", ["zmm1", src, imm], z2=self.BITS, mem=words(self.BITS), policy={"rounding": mode})
                    self.assertEqual(cx.zmm["zmm1"][:2], want, (mode, imm, src))

    def test_unsigned(self):
        for mode, want in (("rn", 0x4F800000), ("rz", 0x4F7FFFFF)):
            self.assertEqual(run("vcvtfxpntudq2ps", ["zmm1", "zmm2", 3], z2=[0xFFFFFFFF], policy={"rounding": mode}).zmm["zmm1"][0], want)

    def test_static_rounding_of_a_register_source(self):
        cx = run("vcvtfxpntdq2ps", ["zmm1", "zmm2", 0], z2=self.BITS, rounding="rz")
        self.assertEqual(cx.zmm["zmm1"][:2], self.ZERO)
        self.assertTrue([a for a in cx.assumptions if "static rounding" in a])

    def test_static_rounding_needs_a_register_source(self):
        with self.assertRaises(InvalidInput):
            run("vcvtfxpntdq2ps", ["zmm1", m(), 0], mem=words(self.BITS), rounding="rz")

    def test_float_to_int_keeps_the_immediate(self):
        """The immediate wins over the static mode and MXCSR (p.63)."""
        for imm, want in ((0, 2), (1, 2), (2, 3), (3, 2)):
            for mode in ("rn", "rz", "ru", "rd"):
                cx = run("vcvtfxpntps2dq", ["zmm1", "zmm2", imm], z2=[0x40200000], policy={"rounding": mode})
                self.assertEqual(cx.zmm["zmm1"][0], want, (imm, mode))

    def test_emitted_text_puts_the_modifier_where_the_assembler_takes_it(self):
        k = kernel([{"op": "vcvtfxpntdq2ps", "ops": ["zmm1", "zmm2", 0], "rounding": "rz"}])
        text = asm.emit_gas(k.streams[0])
        self.assertIn("vcvtfxpntdq2ps $0, {rz-sae}, %zmm2, %zmm1", text)


class MemoryForms(unittest.TestCase):
    """K46, K47. R27 Tables 2.4 to 2.13 (pp.30-35) and the table of each instruction. The K1OM assembler gives the same
    lists, except that it also takes {sint8} on float32 arithmetic."""

    def refused(self, op, ops, **kw):
        with self.assertRaises(TwinError, msg="%s %s" % (op, ops)):
            kernel([dict({"op": op, "ops": ops}, **kw)])

    def test_code_101_reads_byte_over_255_in_the_two_tested_instructions(self):
        """The sixteen bytes and results of the card run S18-203 (Xeon Phi 7120A, no mask), z2 = 1.0."""
        data = bytes.fromhex("80ff00017f0240c081fe1020303f417e")
        one = [0x3F800000] * 16
        for op in ("vmulps", "vfmadd231ps"):
            interp = run(op, ["zmm1", "zmm2", m(conv="sint8")], z2=one, mem=data)
            got = interp.zmm["zmm1"]
            self.assertEqual(got[:7], [0x3F008081, 0x3F800000, 0, 0x3B808081, 0x3EFEFEFF, 0x3C008081, 0x3E808081], op)
            self.assertTrue(any("255" in a for a in interp.assumptions), op)

    def test_sint8_is_refused_by_other_float_arithmetic_only(self):
        for op in ("vaddps", "vfmadd213ps", "vgmaxps", "vcmpltps"):
            with self.assertRaises(Unsupported) as e:
                kernel([{"op": op, "ops": ["k2" if op.startswith("vcmp") else "zmm1", "zmm2", m(conv="sint8")]}])
            self.assertIn("reserved", str(e.exception))
        data = bytes([0x80, 0xFF, 0x7F, 0x01]) + bytes(12)
        self.assertEqual(run("vmovaps", ["zmm1", m(conv="sint8")], mem=data).zmm["zmm1"][:4], [0xC3000000, 0xBF800000, 0x42FE0000, 0x3F800000])
        self.assertEqual(run("vpaddd", ["zmm1", "zmm2", m(conv="sint8")], z2=[1] * 16, mem=data).zmm["zmm1"][:4], [0xFFFFFF81, 0, 0x80, 2])
        self.assertEqual(run("vmulps", ["zmm1", "zmm2", m(conv="uint8")], z2=[0x3F800000] * 16, mem=data).zmm["zmm1"][:2], [0x43000000, 0x437F0000])

    def test_broadcast_must_fit_the_element(self):
        for op in ("vmulps", "vpaddd", "vfmadd231ps", "vpcmpeqd"):
            d = "k2" if op.startswith("vpcmp") else "zmm1"
            for b in ("1to8", "4to8"):
                self.refused(op, [d, "zmm2", m(broadcast=b)])
            for b in ("1to16", "4to16"):
                kernel([{"op": op, "ops": [d, "zmm2", m(broadcast=b)]}])
        for op in ("vmulpd", "vpandq", "vpblendmq"):
            for b in ("1to16", "4to16"):
                self.refused(op, ["zmm1", "zmm2", m(broadcast=b)])
            for b in ("1to8", "4to8"):
                kernel([{"op": op, "ops": ["zmm1", "zmm2", m(broadcast=b)]}])

    def test_no_conversion_of_64_bit_elements_or_float16_into_integers(self):
        for op in ("vmulpd", "vpandq"):
            self.refused(op, ["zmm1", "zmm2", m(conv="uint8")])
        self.refused("vpaddd", ["zmm1", "zmm2", m(conv="float16")])
        self.refused("vmovdqa32", ["zmm1", m(conv="float16")])
        self.refused("vmovapd", ["zmm1", m(conv="uint8")])

    def test_instructions_without_any_form(self):
        for op, ops in (("vpermd", ["zmm1", "zmm2", None]), ("vpermf32x4", ["zmm1", None, 0]), ("vrcp23ps", ["zmm1", None]), ("vexp223ps", ["zmm1", None])):
            for operand in (m(broadcast="1to16"), m(conv="uint8"), {"reg": "zmm3", "swizzle": "cdab"}):
                self.refused(op, [operand if o is None else o for o in ops])
        for op in ("vmovaps", "vprefetch0"):
            self.refused(op, (["zmm1"] if op == "vmovaps" else []) + [m(broadcast="1to16")])

    def test_modifier_on_an_operand_that_cannot_carry_it(self):
        self.refused("vpmadd231d", ["zmm1", {"reg": "zmm2", "swizzle": "cdab"}, "zmm3"])
        self.refused("vpermd", ["zmm1", {"reg": "zmm2", "swizzle": "cdab"}, "zmm3"])
        self.refused("vaddps", ["zmm1", "zmm2", {"reg": "zmm3", "conv": "uint8"}])

    # from the table of each instruction in the manual; the K1OM assembler gives the same lists
    TABLE = {
        "sf32": "vaddps vsubps vsubrps vmulps vblendmps vcmpps vcmpltps vcvtfxpntps2dq vcvtfxpntps2udq vfmadd132ps vfmadd213ps vfmadd231ps vfmsub132ps "
                "vfmsub213ps vfmsub231ps vfnmadd132ps vfnmadd213ps vfnmadd231ps vfnmsub132ps vfnmsub213ps vfnmsub231ps vgetexpps vgetmantps vgmaxps vgminps "
                "vrndfxpntps vaddsetsps",
        "si32": "vcvtfxpntdq2ps vcvtfxpntudq2ps vfixupnanps vscaleps vpadcd vpaddsetcd vpsbbd vpsbbrd vpsubsetbd vpsubrsetbd vpaddsetsd vpaddd vpsubd vpsubrd "
                "vpandd vpandnd vpord vpxord vpblendmd vpcmpd vpcmpud vpcmpeqd vpcmpgtd vpcmpltd vpmadd231d vpmaxsd vpmaxud vpminsd vpminud vpmulhd vpmulhud "
                "vpmulld vpslld vpsllvd vpsrad vpsravd vpsrld vpsrlvd",
        "s64": "vaddpd vsubpd vsubrpd vmulpd vblendmpd vcmppd vcmpltpd vcvtfxpntpd2dq vcvtfxpntpd2udq vcvtpd2ps vfixupnanpd vfmadd132pd vfmadd213pd vfmadd231pd "
               "vfmsub132pd vfmsub213pd vfmsub231pd vfnmadd132pd vfnmadd213pd vfnmadd231pd vfnmsub132pd vfnmsub213pd vfnmsub231pd vgetexppd vgetmantpd vgmaxpd "
               "vgminpd vrndfxpntpd vpandq vpandnq vporq vpxorq vpblendmq",
        "half32": "vcvtps2pd",
        "group32": "vpmadd233d vfmadd233ps",
        "load_ps": "vmovaps vbroadcastss vbroadcastf32x4 vloadunpacklps vloadunpackhps vpackstorelps vpackstorehps vgatherdps vscatterdps vmovnraps vmovnrngoaps",
        "load_d": "vmovdqa32 vpbroadcastd vbroadcasti32x4 vloadunpackld vloadunpackhd vpackstoreld vpackstorehd vpgatherdd vpscatterdd",
        "load_64": "vmovapd vmovdqa64 vbroadcastsd vpbroadcastq vbroadcastf64x4 vbroadcasti64x4 vloadunpacklpd vloadunpackhpd vloadunpacklq vloadunpackhq "
                   "vpackstorelpd vpackstorehpd vpackstorelq vpackstorehq vgatherdpd vpgatherdq vscatterdpd vpscatterdq vmovnrapd vmovnrngoapd",
        "none": "vpermd vpermf32x4 vrcp23ps vrsqrt23ps vexp223ps vlog2ps vprefetch0 vprefetch1 vprefetch2 vprefetche0 vprefetche1 vprefetche2 vprefetchnta "
                "vprefetchenta"}

    def test_every_vector_mnemonic_has_its_forms(self):
        listed = {}
        for form, names in self.TABLE.items():
            for name in names.split():
                listed[name] = form
                self.assertEqual(isa.INSTRUCTIONS[name].get("forms"), form, name)
        for name, spec in isa.INSTRUCTIONS.items():      # what the table leaves out are the named compares
            if name.startswith("v") and spec["fn"] is not None and name not in listed:
                self.assertRegex(name, "^vp?cmp")
                self.assertEqual(spec.get("forms"), {"ps": "sf32", "pd": "s64"}[name[-2:]] if name.startswith("vcmp") else "si32", name)

    def test_text_modifiers_are_never_dropped(self):
        for line in ("vaddps %zmm3{1to16}, %zmm2, %zmm1", "vaddps (%rax){cdab}, %zmm2, %zmm1", "vpackstorelps %zmm2{1to16}, (%rax)"):
            with self.assertRaises(InvalidInput):
                asm.parse_gas(line)

    def test_forms_the_twin_does_not_compute_are_refused_not_ignored(self):
        self.refused("vmovnrngoaps", [m(), {"reg": "zmm1", "conv": "uint8"}])
        self.refused("vgatherdps", ["zmm1", {"base": "rax", "vindex": "zmm3", "conv": "uint8"}], mask="k1")
        self.refused("vscatterdps", [{"base": "rax", "vindex": "zmm3"}, {"reg": "zmm1", "conv": "uint8"}], mask="k1")

    def test_broadcast_loads_convert(self):
        """0.5.3 ignored the conversion and broadcast the four raw bytes."""
        data = bytes([0x80, 0xFF, 0x7F, 0x01]) + bytes(60)
        self.assertEqual(run("vbroadcastss", ["zmm1", m(conv="uint8")], mem=data).zmm["zmm1"], [0x43000000] * 16)
        self.assertEqual(run("vpbroadcastd", ["zmm1", m(conv="sint8")], mem=data).zmm["zmm1"], [0xFFFFFF80] * 16)
        self.assertEqual(run("vbroadcasti32x4", ["zmm1", m(conv="sint8")], mem=data).zmm["zmm1"], [0xFFFFFF80, 0xFFFFFFFF, 0x7F, 1] * 4)
        self.assertEqual(run("vbroadcastf32x4", ["zmm1", m(conv="float16")], mem=struct.pack("<4H", 0x3C00, 0x4000, 0xC000, 0)).zmm["zmm1"],
                         [0x3F800000, 0x40000000, 0xC0000000, 0] * 4)
        k = kernel([{"op": "vbroadcastss", "ops": ["zmm1", m(conv="uint8")]}, {"op": "vbroadcasti32x4", "ops": ["zmm1", m(conv="uint16")]}])
        self.assertEqual([i.mem_bytes for i in k.streams[0].insns], [1, 8])

    def test_vcvtps2pd_reads_32_16_or_4_bytes(self):
        """R27 pp.184-186. 0.5.3 read 64 bytes and took {1to8} as one double."""
        data = words([f32(float(i)) for i in range(1, 9)])
        full = run("vcvtps2pd", ["zmm1", m()], mem=data).zmm["zmm1"]
        self.assertEqual(words(full), qwords([f64(float(i)) for i in range(1, 9)]))
        one = run("vcvtps2pd", ["zmm1", m(broadcast="1to8")], mem=data).zmm["zmm1"]
        self.assertEqual(words(one), qwords([f64(1.0)] * 8))
        four = run("vcvtps2pd", ["zmm1", m(broadcast="4to8")], mem=data).zmm["zmm1"]
        self.assertEqual(words(four), qwords([f64(float(i)) for i in (1, 2, 3, 4)] * 2))
        half = run("vcvtps2pd", ["zmm1", m(disp=32)], mem=bytes(32) + data).zmm["zmm1"]
        self.assertEqual(half, full)
        k = kernel([{"op": "vcvtps2pd", "ops": ["zmm1", m(**b)]} for b in ({}, {"broadcast": "1to8"}, {"broadcast": "4to8"})])
        self.assertEqual([i.mem_bytes for i in k.streams[0].insns], [32, 4, 16])

    def test_vfixupnanpd_swizzles_doubles(self):
        """Token table: class +0 (bits 9 to 11) gives +inf in the element that comes from table element 1, else no change."""
        table = [0, 0, 4 << 9, 0] + [0] * 12              # doubles 0 and 1 of the source: 0 and the token
        got = run("vfixupnanpd", ["zmm1", "zmm2", {"reg": "zmm3", "swizzle": "cdab"}], z1=[7] * 16, z2=[0] * 16, z3=table).zmm["zmm1"]
        self.assertEqual(words(got[:4]), qwords([f64(math.inf), 0x0000000700000007]))


class BinaryPoint(unittest.TestCase):
    """K48. R27 pp.157, 170, 581, 585: immediate bits 6:4 give the number of fraction bits; bit 7 set is #UD."""
    N = {0: 0, 1: 4, 2: 5, 3: 8, 4: 16, 5: 24, 6: 31, 7: 32}

    def test_float_to_int(self):
        rows = {0x10: (0x28, 0xFFFFFFD8, 5), 0x20: (0x50, 0xFFFFFFB0, 0xA), 0x30: (0x280, 0xFFFFFD80, 0x4D), 0x40: (0x28000, 0xFFFD8000, 0x4CCD),
                0x50: (0x2800000, 0xFD800000, 0x4CCCCD), 0x60: (0x7FFFFFFF, 0x80000000, 0x26666680), 0x70: (0x7FFFFFFF, 0x80000000, 0x4CCCCD00)}
        for imm, want in rows.items():
            self.assertEqual(run("vcvtfxpntps2dq", ["zmm1", "zmm2", imm], z2=[0x40200000, 0xC0200000, 0x3E99999A]).zmm["zmm1"][:3], list(want), hex(imm))

    def test_float_to_uint(self):
        got = run("vcvtfxpntps2udq", ["zmm1", "zmm2", 0x73], z2=[f32(0.5), f32(1.0), f32(-0.5), f32(0.9999999)]).zmm["zmm1"][:4]
        self.assertEqual(got, [0x80000000, 0xFFFFFFFF, 0, 0xFFFFFE00])

    def test_int_to_float(self):
        self.assertEqual(run("vcvtfxpntdq2ps", ["zmm1", "zmm2", 0x40], z2=[0x28000, 0xFFFD8000, 1]).zmm["zmm1"][:3], [0x40200000, 0xC0200000, 0x37800000])
        self.assertEqual(run("vcvtfxpntudq2ps", ["zmm1", "zmm2", 0x70], z2=[0x80000000, 1, 0]).zmm["zmm1"][:3], [0x3F000000, 0x2F800000, 0])

    def test_round_to_fixed_point(self):
        self.assertEqual(run("vrndfxpntps", ["zmm1", "zmm2", 0x40], z2=[0x3F800054, 0xBF800054, 0x3E99999A]).zmm["zmm1"][:3], [0x3F800080, 0xBF800080, 0x3E999A00])

    def test_round_special_values(self):
        """Tables 6.27 and 6.28: NaN quieted, infinities and signed zeros kept, a result of zero keeps the sign."""
        z = [0x7F800001, 0xFFC12345, 0x7F800000, 0xFF800000, 0, 0x80000000, f32(-0.25), f32(3e38)]
        self.assertEqual(run("vrndfxpntps", ["zmm1", "zmm2", 0], z2=z).zmm["zmm1"][:8], [0x7FC00001, 0xFFC12345, 0x7F800000, 0xFF800000, 0, 0x80000000, 0x80000000, f32(3e38)])
        self.assertEqual(run("vrndfxpntps", ["zmm1", "zmm2", 2], z2=[1, 0x80000001], policy={"rounding": "rn", "daz": True}).zmm["zmm1"][:2], [0, 0x80000000])

    def test_round_float64(self):
        vals = [2.5, -2.5, 0.3, 1e300, -0.2, math.inf, 3.5, 1.0000152587890625]
        for imm, n in ((0x00, 0), (0x40, 16)):
            got = run("vrndfxpntpd", ["zmm1", m(), imm], mem=qwords([f64(v) for v in vals])).zmm["zmm1"]
            want = [v if math.isinf(v) else math.copysign(float(Fraction(round(Fraction(v) * 2 ** n), 2 ** n)), v) for v in vals]
            self.assertEqual(words(got), qwords([f64(v) for v in want]), hex(imm))

    def test_reserved_bits(self):
        for op in ("vcvtfxpntps2dq", "vcvtfxpntdq2ps", "vrndfxpntps", "vrndfxpntpd"):
            with self.assertRaises(InvalidInput):
                run(op, ["zmm1", "zmm2", 0x80], z2=[0])
            for imm in (4, 8):                     # bit 2 ends in SIGILL on the card (S5-02); bit 3 is not described
                with self.assertRaises(TwinError):
                    run(op, ["zmm1", "zmm2", imm], z2=[0])
        for op in ("vcvtfxpntpd2dq", "vcvtfxpntpd2udq"):
            with self.assertRaises(TwinError):
                run(op, ["zmm1", "zmm2", 0x40], z2=[0])

    def test_random_against_exact_fractions(self):
        rnd = random.Random(54)
        for imm in range(0, 0x80, 0x10):
            n = self.N[imm >> 4]
            for mode in range(4):
                z = [f32(rnd.uniform(-1, 1) * 2.0 ** rnd.randint(-20, 34)) for _ in range(16)]
                want = []
                for b in z:
                    v = Fraction(struct.unpack("<f", struct.pack("<I", b))[0]) * 2 ** n
                    q = {0: round(v), 1: math.floor(v), 2: math.ceil(v), 3: math.trunc(v)}[mode]
                    want.append(max(-2 ** 31, min(2 ** 31 - 1, q)) & 0xFFFFFFFF)
                self.assertEqual(run("vcvtfxpntps2dq", ["zmm1", "zmm2", imm | mode], z2=z).zmm["zmm1"], want, hex(imm | mode))


class Carry(unittest.TestCase):
    """K49. R27 pp.429, 435, 524, 527, 562, 565: lanes the mask leaves out keep both zmm1 and k2."""

    def test_against_python_integers(self):
        rnd = random.Random(7)
        pick = lambda: rnd.choice((0, 1, 0xFFFFFFFF, 0x80000000, 0x7FFFFFFF, rnd.getrandbits(32)))
        fns = {"vpadcd": lambda a, b, c: a + b + c, "vpaddsetcd": lambda a, b, c: a + b, "vpsbbd": lambda a, b, c: a - c - b,
               "vpsbbrd": lambda a, b, c: b - c - a, "vpsubsetbd": lambda a, b, c: a - b, "vpsubrsetbd": lambda a, b, c: b - a}
        for op, fn in fns.items():
            for k1 in (None, 0, 0xFFFF, 0xAAAA, rnd.getrandbits(16)):
                a, b, k2 = [pick() for _ in range(16)], [pick() for _ in range(16)], rnd.getrandbits(16)
                on = 0xFFFF if k1 is None else k1
                full = [fn(a[i], b[i], k2 >> i & 1) for i in range(16)]
                want = [full[i] & 0xFFFFFFFF if on >> i & 1 else a[i] for i in range(16)]
                wk = sum((int(not 0 <= full[i] < 2 ** 32) if on >> i & 1 else k2 >> i & 1) << i for i in range(16))
                for src in ("zmm3", m()):
                    cx = run(op, ["zmm1", "k2", src], z1=a, z3=b, mem=words(b), k1=k1, k2=k2)
                    self.assertEqual((cx.zmm["zmm1"], cx.k["k2"]), (want, wk), (op, k1, src))

    def test_exact_64_bit_sum(self):
        rnd = random.Random(8)
        a, b = [rnd.getrandbits(64) | 0xFFFFFFFF for _ in range(8)], [rnd.getrandbits(64) for _ in range(8)]
        text = """
            vmovdqa64 (%rax), %zmm1
            vmovdqa64 64(%rax), %zmm2
            vpxord %zmm0, %zmm0, %zmm0
            movl $0xaaaa, %ecx
            kmov %ecx, %k1
            vmovdqa32 %zmm1{cdab}, %zmm4
            vpaddsetcd %zmm2{cdab}, %k2, %zmm4
            vpaddd %zmm2, %zmm1, %zmm3
            vpadcd %zmm0, %k2, %zmm3{%k1}
        """
        k = kernel(asm.parse_gas(text)[0], init={"registers": {"rax": "0x1000"}, "memory": [{"addr": "0x1000", "hex": (qwords(a) + qwords(b)).hex()}]})
        interp, _, _ = functional.run_functional(k)
        self.assertEqual(words(interp.contexts[0].zmm["zmm3"]), qwords([x + y for x, y in zip(a, b)]))

    def test_dependencies(self):
        i = kernel([{"op": "vpadcd", "ops": ["zmm1", "k2", "zmm3"], "mask": "k1"}]).streams[0].insns[0]
        self.assertTrue({"zmm1", "k2", "zmm3", "k1"} <= i.reads)
        self.assertEqual(i.writes, {"zmm1", "k2"})


class SetSign(unittest.TestCase):
    """K49. R27 pp.120, 438: the sign of each result goes into the write mask itself."""

    def test_int32(self):
        cx = run("vpaddsetsd", ["zmm1", "zmm2", "zmm3"], z1=[OLD] * 16, z2=[0x7FFFFFFF, 1, 0xFFFFFFFF, 5], z3=[1, 1, 0, 0xFFFFFFF0], k1=0b0111)
        self.assertEqual(cx.zmm["zmm1"][:4], [0x80000000, 2, 0xFFFFFFFF, OLD])
        self.assertEqual(cx.k["k1"], 0b0101)

    def test_float32(self):
        cx = run("vaddsetsps", ["zmm1", "zmm2", "zmm3"], z1=[OLD] * 16, z2=[f32(1.0), 0x80000000, f32(-3.0), f32(-1.0)], z3=[f32(-2.0), 0x80000000, f32(4.0), 0], k1=0b0111)
        self.assertEqual(cx.zmm["zmm1"][:4], [f32(-1.0), 0x80000000, f32(1.0), OLD])
        self.assertEqual(cx.k["k1"], 0b0011)

    def test_a_mask_is_required_and_written(self):
        for op in ("vpaddsetsd", "vaddsetsps"):
            with self.assertRaises(InvalidInput):
                kernel([{"op": op, "ops": ["zmm1", "zmm2", "zmm3"]}])
            self.assertIn("k1", kernel([{"op": op, "ops": ["zmm1", "zmm2", "zmm3"], "mask": "k1"}]).streams[0].insns[0].writes)


class ScaleAndBias(unittest.TestCase):
    """K49. R27 pp.224-226, 493-495: in each group of four, element 1 of the last source is the factor, element 0 the addend."""

    def test_both(self):
        a = list(range(1, 17))
        t = [10, 3, 99, 99, 20, 0xFFFFFFFF, 99, 99, 30, 5, 99, 99, 40, 7, 99, 99]
        want = [(a[i] * t[i // 4 * 4 + 1] + t[i // 4 * 4]) & 0xFFFFFFFF for i in range(16)]
        self.assertEqual(run("vpmadd233d", ["zmm1", "zmm2", "zmm3"], z2=a, z3=t).zmm["zmm1"], want)
        four = [f32(0.5), f32(2.0), 0, 0]
        got = run("vfmadd233ps", ["zmm1", "zmm2", m(broadcast="4to16")], z2=[f32(float(x)) for x in a], mem=words(four)).zmm["zmm1"]
        self.assertEqual(got, [f32(2.0 * x + 0.5) for x in a])

    def test_one_rounding(self):
        x = f32(1.0 + 2.0 ** -23)
        got = run("vfmadd233ps", ["zmm1", "zmm2", "zmm3"], z2=[x] * 16, z3=[f32(-1.0), x, 0, 0] * 4).zmm["zmm1"][0]
        self.assertEqual(got, f32(2.0 ** -22 + 2.0 ** -46))

    def test_refused_forms(self):
        for op in ("vpmadd233d", "vfmadd233ps"):
            for src in (m(broadcast="1to16"), m(conv="uint8"), {"reg": "zmm3", "swizzle": "cdab"}):
                with self.assertRaises(TwinError):
                    kernel([{"op": op, "ops": ["zmm1", "zmm2", src]}])


class Exp2(unittest.TestCase):
    """K50. R27 pp.190-192: input with 24 fraction bits; whole numbers, the limits and tiny results are exact, the rest
    is the correctly rounded value and marked approximate (the manual gives 0.99 ulp)."""

    def test_exact_and_special(self):
        one = 1 << 24
        z = [0, one, 10 * one, -one & 0xFFFFFFFF, 0x80000000, 0x7FFFFFFF, -126 * one & 0xFFFFFFFF, -127 * one & 0xFFFFFFFF, 127 * one]
        got = run("vexp223ps", ["zmm1", "zmm2"], z2=z).zmm["zmm1"][:9]
        self.assertEqual(got, [f32(1.0), f32(2.0), f32(1024.0), f32(0.5), 0, 0x7F800000, 0x00800000, 0, f32(2.0 ** 127)])

    def test_other_values(self):
        for v in (0.5, -3.25, 1.0 / 3, 100.7):
            fixed = round(v * 2 ** 24)
            got = run("vexp223ps", ["zmm1", "zmm2"], z2=[fixed & 0xFFFFFFFF]).zmm["zmm1"][0]
            self.assertEqual(got, f32(2.0 ** (fixed / 2 ** 24)))

    def test_marked_approximate(self):
        k = kernel([{"op": "vexp223ps", "ops": ["zmm1", "zmm2"]}])
        interp, _, _ = functional.run_functional(k)
        self.assertIn("vexp223ps", interp.approximate_instructions)


if __name__ == "__main__":
    unittest.main()
