"""0.5.5: packing stores and unpacking loads under a mask (K51), the three bit counts (K52).

`stream_half` is a second model of the instructions, written from the text of the KNC instruction manual (R27) and not
from the engine. Element values are packed with Python's struct module, never with the engine's own code.
"""
import random
import struct
import unittest

from helpers import kernel, profile, simulate
import from_binary
from knc_model import asm, bounds, functional
from knc_model.errors import InvalidInput, TwinError, Unsupported

LAYOUT = {"float16": "<e", "uint8": "<B", "sint8": "<b", "uint16": "<H", "sint16": "<h"}
REGISTER = {"ps": "<f", "d": "<i", "pd": "<d", "q": "<q"}
FORMS = ([("ps", c) for c in (None, "float16", "uint8", "sint8", "uint16", "sint16")] +
         [("d", c) for c in (None, "uint8", "sint8", "uint16", "sint16")] + [("pd", None), ("q", None)])
WINDOW, SIZE = 0x10000, 320                   # five lines; every operand address below lies in the second or third
OLD = 0x7A7A7A7A
random.seed(277)
MASKS = [0, 1 << 0, 1 << 5, 1 << 9, 1 << 15, 0x5555, 0xAAAA, 0xFFFF, 0x00FF, 0xFF00] + [random.randrange(1 << 16) for _ in range(6)]


def stream_half(half, operand, size, lanes, mask):
    """{lane: byte address} of what one half moves (R27 pp.405-428 for the stores, pp.349-372 for the loads).

    The lanes with their mask bit set form a queue, lowest lane first, that lies in memory without holes. The low half
    names the queue's first byte; the high half names the byte 64 above it. The first line boundary above the
    queue's start cuts it: the low half moves the part before the cut, the high half the rest, which may be nothing.
    """
    queue = operand if half == "l" else operand - 64
    cut = (queue // 64 + 1) * 64
    moved = {}
    for position, lane in enumerate(n for n in range(lanes) if mask >> n & 1):
        byte = queue + position * size
        if (byte < cut) == (half == "l"):
            moved[lane] = byte
    return moved


def value(suffix, conv, n):
    """A number that both the register format and the memory format hold exactly; n names it."""
    if conv == "float16":
        return n % 500 + 0.5
    v = n % 120 + 1
    if conv in ("sint8", "sint16") or conv is None:
        v = -v if n % 2 else v
    return float(v) if suffix in ("ps", "pd") else v


def pack(fmt, v):
    return struct.pack(fmt, v if fmt in ("<e", "<f", "<d") else int(v))


class Half(object):
    """One instruction, run on the given memory, register and mask."""

    def __init__(self, op, suffix, conv, masked=True):
        self.store = op == "vpackstore"
        self.size = struct.calcsize(LAYOUT[conv] if conv else REGISTER[suffix])
        self.lanes = 64 // struct.calcsize(REGISTER[suffix])
        self.halves = {}
        for half in "lh":
            mem, reg = {"base": "rax"}, "zmm1"
            if conv and self.store:
                reg = {"reg": "zmm1", "conv": conv}
            elif conv:
                mem["conv"] = conv
            rec = {"op": op + half + suffix, "ops": [mem, reg] if self.store else [reg, mem]}
            if masked:
                rec["mask"] = "k1"
            k = kernel([rec])
            self.halves[half] = (functional.Interpreter(k), k.streams[0])

    def run(self, half, operand, mask, memory, register):
        """(memory bytes, register bytes, trace event) after one execution."""
        interp, stream = self.halves[half]
        cx = functional.Context(0)
        cx.gpr["rax"], cx.k["k1"] = operand, mask
        cx.zmm["zmm1"] = list(struct.unpack("<16I", register))
        interp.memory = functional.Memory()
        interp.memory.write(WINDOW, memory)
        trace = []
        interp.execute(cx, stream.insns[0], stream, trace, 0)
        return interp.memory.read(WINDOW, SIZE), struct.pack("<16I", *cx.zmm["zmm1"]), trace[0]


class Packing(unittest.TestCase):
    """K51. All forms and conversions, sixteen masks, the 64 start offsets; each half alone and both together."""

    def check_trace(self, ev, moved, size, operand, what):
        first = min(moved.values()) if moved else operand
        self.assertEqual((ev.addr, ev.nbytes, ev.lines), (first, size * len(moved), (first // 64 * 64,) if moved else ()), what)

    def forms(self, op):
        for suffix, conv in FORMS:
            h = Half(op, suffix, conv)
            for offset in range(64):
                start = WINDOW + 64 + offset
                if start % h.size:
                    for half, operand in (("l", start), ("h", start + 64)):
                        with self.assertRaises(InvalidInput, msg="an element that is not aligned faults (R27 pp.369, 413)"):
                            h.run(half, operand, 0xFFFF, bytes(SIZE), bytes(64))
                    continue
                for mask in MASKS:
                    yield h, suffix, conv, start, mask, (op + suffix, conv, offset, hex(mask))

    def test_stores(self):
        for h, suffix, conv, start, mask, what in self.forms("vpackstore"):
            values = [value(suffix, conv, n) for n in range(h.lanes)]
            register = b"".join(pack(REGISTER[suffix], v) for v in values)
            item = [pack(LAYOUT[conv] if conv else REGISTER[suffix], v) for v in values]
            blank = b"\xEE" * SIZE
            for half, operand in (("l", start), ("h", start + 64)):
                moved = stream_half(half, operand, h.size, h.lanes, mask)
                want = bytearray(blank)
                for lane, byte in moved.items():
                    want[byte - WINDOW:byte - WINDOW + h.size] = item[lane]
                got, _, ev = h.run(half, operand, mask, blank, register)
                self.assertEqual(got.hex(), want.hex(), (half,) + what)
                self.check_trace(ev, moved, h.size, operand, (half,) + what)
            got = h.run("h", start + 64, mask, h.run("l", start, mask, blank, register)[0], register)[0]
            queue = b"".join(item[n] for n in range(h.lanes) if mask >> n & 1)
            at = start - WINDOW
            self.assertEqual(got.hex(), (blank[:at] + queue + blank[at + len(queue):]).hex(), ("both",) + what)

    def test_loads(self):
        old = struct.pack("<I", OLD) * 16
        for h, suffix, conv, start, mask, what in self.forms("vloadunpack"):
            numbers = [value(suffix, conv, n) for n in range(SIZE // h.size)]
            memory = b"".join(pack(LAYOUT[conv] if conv else REGISTER[suffix], v) for v in numbers)
            wide = 64 // h.lanes
            both = old
            for half, operand in (("l", start), ("h", start + 64)):
                moved = stream_half(half, operand, h.size, h.lanes, mask)
                want = b"".join(pack(REGISTER[suffix], numbers[(moved[n] - WINDOW) // h.size]) if n in moved else old[:wide]
                                for n in range(h.lanes))
                _, got, ev = h.run(half, operand, mask, memory, old)
                self.assertEqual(got.hex(), want.hex(), (half,) + what)
                self.check_trace(ev, moved, h.size, operand, (half,) + what)
                both = h.run(half, operand, mask, memory, both)[1]
            queue = iter(numbers[(start - WINDOW) // h.size:])
            want = b"".join(pack(REGISTER[suffix], next(queue)) if mask >> n & 1 else old[:wide] for n in range(h.lanes))
            self.assertEqual(both.hex(), want.hex(), ("both",) + what)

    def test_no_mask_is_every_lane(self):
        register = struct.pack("<16I", *range(100, 116))
        plain, full = Half("vpackstore", "d", None, masked=False), Half("vpackstore", "d", None)
        for start in range(WINDOW + 64, WINDOW + 128, 4):
            for half, operand in (("l", start), ("h", start + 64)):
                self.assertEqual(plain.run(half, operand, 0, bytes(SIZE), register)[0], full.run(half, operand, 0xFFFF, bytes(SIZE), register)[0])


def count(op, bits, width):
    """R27 pp.630-633 and 637-638, on the number written in binary: (result, ZF, CF)."""
    text = format(bits, "0%db" % width)
    if op == "popcnt":
        return text.count("1"), int("1" not in text), 0
    n = len(text) - len(text.lstrip("0") if op == "lzcnt" else text.rstrip("0"))
    return n, int(n == 0), int("1" not in text)


class BitCounts(unittest.TestCase):
    """K52. R27 pp.630-633, 637-638; the project's probe S15-06 found the card to do the same."""

    def test_result_and_flags(self):
        for width, suffix, src, dst in ((32, "l", "%ecx", "%eax"), (64, "q", "%rcx", "%rax"), (32, "", "%r9d", "%r10d"), (64, "", "%rcx", "%rcx")):
            values = [0, 1, (1 << width) - 1, 1 << (width - 1), 6, 1 << 31] + [random.getrandbits(width) & random.getrandbits(width) for _ in range(40)]
            for op in ("popcnt", "lzcnt", "tzcnt"):
                for v in values:
                    name = {"%ecx": "rcx", "%rcx": "rcx", "%r9d": "r9"}[src]
                    out = {"%eax": "rax", "%rax": "rax", "%r10d": "r10", "%rcx": "rcx"}[dst]
                    above = 0xABCD << 32 if width == 32 else 0          # the 32-bit form neither reads nor keeps the upper half
                    init = {"registers": {"rax": hex(2 ** 64 - 1), "r10": hex(2 ** 64 - 1), name: hex(v | above),
                                          "flags": dict.fromkeys(("ZF", "SF", "CF", "OF", "PF"), 1)}}
                    k = kernel(None, streams=[{"context": 0, "asm": "%s%s %s, %s" % (op, suffix, src, dst)}], init=init)
                    interp, _, _ = functional.run_functional(k)
                    cx, ev = interp.contexts[0], interp.traces[0][0]
                    result, zf, cf = count(op, v, width)
                    self.assertEqual((cx.gpr[out], cx.flags), (result, {"ZF": zf, "CF": cf, "SF": 0, "OF": 0, "PF": 0}), (op, width, hex(v)))
                    self.assertEqual((ev.addr, ev.lines), (None, ()))

    def test_forms_the_hardware_does_not_have(self):
        for op in ("popcnt", "lzcnt", "tzcnt"):
            for ops in ("(%rcx), %eax", "%cx, %ax", "%cl, %al", "$5, %eax", "%rcx, %eax"):
                with self.assertRaises(TwinError, msg=(op, ops)) as e:
                    kernel(None, streams=[{"context": 0, "asm": "%s %s" % (op, ops)}])
                self.assertNotIn("not in the supported subset", str(e.exception))

    def test_the_bytes_of_x86_are_another_instruction(self):
        """The K1OM disassembler prints the x86 encoding of tzcnt by that name; KNC runs a bsf there."""
        from_binary.check_bit_count("tzcnt %eax,%ecx", bytes.fromhex("c5fabcc8"))
        from_binary.check_bit_count("tzcnt %rax,%rcx", bytes.fromhex("c4e1fabcc8"))
        from_binary.check_bit_count("bsf %eax,%ecx", bytes.fromhex("0fbcc8"))
        for name, code in (("tzcnt", "f30fbcc8"), ("lzcnt", "f3480fbdc8"), ("popcnt", "f30fb8c8")):
            with self.assertRaises(Unsupported):
                from_binary.check_bit_count(name + " %eax,%ecx", bytes.fromhex(code))

    def test_cost_measured_on_the_card(self):
        """S18-277, one Xeon Phi 7120A, one thread: ticks per instruction in loops of 64, two ticks of them the loop's own."""
        regs = {"q": ("%rcx", "%rax %rdx %rsi %rbx %r8 %r9 %r10 %r11"), "l": ("%ecx", "%eax %edx %esi %ebx %r8d %r9d %r10d %r11d")}
        for op, chain, free, pair in (("popcnt", 2.0314, 1.0314, 1.0314), ("lzcnt", 2.0314, 2.0314, 1.0314), ("tzcnt", 2.0314, 1.0314, 1.0314)):
            for suffix, (src, dst) in regs.items():
                dst = dst.split()
                bodies = ((chain, ["%s%s %s, %s" % (op, suffix, dst[0], dst[0])] * 64),
                          (free, ["%s%s %s, %s" % (op, suffix, src, d) for d in dst] * 8),
                          (pair, [x for d in dst[:4] for x in ("%s%s %s, %s" % (op, suffix, src, d), "addq %rcx, %rdi")] * 8))
                for card, body in bodies:
                    k = kernel(None, streams=[{"context": 0, "asm": "\n".join(body)}])
                    result, _, _ = simulate(k)
                    self.assertAlmostEqual(result["completion_cycles"] / 64.0, card, delta=0.05, msg=(op, suffix, body[:2]))
                    lower = bounds.trace_bounds(k, profile(), functional.run_functional(k)[0].traces, lambda text: None)["lower_bound_cycles"]
                    if body[0] != body[1]:                    # the bound of a chain leaves the issue gap out, for an add too
                        self.assertAlmostEqual(lower / 64.0, card, delta=0.05, msg=("bound", op, suffix, body[:2]))

    def test_what_the_card_did_not_settle_is_said(self):
        for op, notes in (("popcnt", 1), ("lzcnt", 2), ("tzcnt", 1), ("add", 0)):
            k = kernel(None, streams=[{"context": 0, "asm": op + "q %rcx, %rax"}])
            self.assertIn(op + "q %rcx, %rax", asm.emit_gas(k.streams[0]))
            _, sim, _ = simulate(k)
            self.assertEqual(len([a for a in sim.assumptions if "S18-277" in a]), notes, (op, sim.assumptions))


if __name__ == "__main__":
    unittest.main()
