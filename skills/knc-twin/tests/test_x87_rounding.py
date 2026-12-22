"""Regression for x87 precision-control single rounding."""
import unittest

import helpers
from knc_model import fp, functional


class TestX87SingleRounding(unittest.TestCase):
    def test_knc_boinc_product_repro(self):
        # Exact product is just below a binary64 midpoint. Rounding to 64 bits
        # first incorrectly selects the lower binary64 value.
        a = 0xbf3982440b271580
        b = 0x3fc697fb0ebad540
        kernel = helpers.kernel([
            {"op": "fldl", "ops": [{"disp": 0x1008, "abs": True}]},
            {"op": "fmull", "ops": [{"disp": 0x1000, "abs": True}]},
            {"op": "fstpl", "ops": [{"disp": 0x2000, "abs": True}]},
        ], init={"memory": [{"addr": "0x1000", "u64": ["0x%016x" % a, "0x%016x" % b]}]},
            expected={"memory": [{"addr": "0x2000", "u64": ["0xbf1202b59a43239f"]}]},
            numerical_policy={"x87_control_word": "0x027f"})
        interp, _, _ = functional.run_functional(kernel)
        self.assertEqual(int.from_bytes(interp.memory.read(0x2000, 8), "little"), 0xbf1202b59a43239f)

    def test_single_rounding_all_operations_at_pc_53_and_24(self):
        # Explicit integer-bit extended values near selected-precision midpoints.
        vectors = {
            53: {
                "add": (0x3fff8000000000000000, 0x3fca8000001000000000, 0x3fff8000000000000800),
                "sub": (0x3fff8000000000000800, 0x3fc9ffffffe000000000, 0x3fff8000000000000800),
                "mul": (0x3ffff4609f1f1a990d01, 0x3ffff154ca695b983eb5, 0x4000e65fe6b94ede4800),
                "div": (0x3fffdda45ee9b9841162, 0x3fffa47c2ab28023e68b, 0x3fffac7a94c87623e800),
                "sqrt": (0x3fffc722fa70c9645b12, None, 0x3fff9fa77ee5e7b82800),
            },
            24: {
                "add": (0x3fff8000000000000000, 0x3fe78000000000020000, 0x3fff8000010000000000),
                "sub": (0x3fff8000010000000000, 0x3fe6fffffffffffc0000, 0x3fff8000010000000000),
                "mul": (0x3ffecbe969beb9f6e935, 0x3fffa0b26c1c9f767c45, 0x3fff8000010000000000),
                "div": (0x4001d86090c82c21be03, 0x4001d8608fefcb91ce37, 0x3fff8000010000000000),
                "sqrt": (0x3fff80000500000c8001, None, 0x3fff8000030000000000),
            },
        }
        for pc, control in ((53, 0x027f), (24, 0x007f)):
            for op, (a, b, want) in vectors[pc].items():
                # The exact expectation is a fixed bit pattern, derived from the
                # rational operands and IEEE ties-to-even rule.
                insns = [{"op": "fldt", "ops": [{"disp": 0x1000, "abs": True}]}]
                if op == "sqrt":
                    insns.append({"op": "fsqrt"})
                else:
                    insns.extend([
                        {"op": "fldt", "ops": [{"disp": 0x100a, "abs": True}]},
                        {"op": {"add": "faddp", "sub": "fsubp", "mul": "fmulp", "div": "fdivp"}[op]},
                    ])
                mem = a.to_bytes(10, "little") + (b.to_bytes(10, "little") if b is not None else b"")
                insns.append({"op": "fstpt", "ops": [{"disp": 0x2000, "abs": True}]})
                k = helpers.kernel(insns, init={"memory": [{"addr": "0x1000", "hex": mem.hex()}]},
                    numerical_policy={"x87_control_word": "0x%04x" % control})
                interp, _, _ = functional.run_functional(k)
                got = int.from_bytes(interp.memory.read(0x2000, 10), "little")
                self.assertEqual(got, want, "%s at PC=%d" % (op, pc))

    def test_x87_nan_payload_survives_precision_control(self):
        nan = 0x7fff8000000000001000
        want = 0x7fffc000000000001000
        for control in (0x027f, 0x007f):
            k = helpers.kernel([
                {"op": "fldt", "ops": [{"disp": 0x1000, "abs": True}]},
                {"op": "fsqrt"},
                {"op": "fstpt", "ops": [{"disp": 0x2000, "abs": True}]},
            ], init={"memory": [{"addr": "0x1000", "hex": nan.to_bytes(10, "little").hex()}]},
                numerical_policy={"x87_control_word": "0x%04x" % control})
            interp, _, _ = functional.run_functional(k)
            self.assertEqual(int.from_bytes(interp.memory.read(0x2000, 10), "little"), want)


if __name__ == "__main__":
    unittest.main()
