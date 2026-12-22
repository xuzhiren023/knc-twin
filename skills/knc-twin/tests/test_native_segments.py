import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from knc_model.native import import_native
from knc_model.errors import InvalidInput
from knc_model import NATIVE_MEASUREMENT_SCHEMA


class NativeSegments(unittest.TestCase):
    def test_sparse_pointer_image_preserves_addresses_and_driver_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            far = 0x20100000 + (40 << 30)
            kernel = tmp / "kernel.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1", "name": "sparse-pointer",
                "entry": "function",
                "init": {"registers": {"rsp": "0x20100800", "rcx": hex(far)},
                         "memory": [{"addr": "0x20100808", "u64": [far]},
                                    {"addr": hex(far), "u64": [42]}]},
                "streams": [{"asm": "movq 8(%rsp), %rax\nmovq (%rax), %rbx\nret"}],
            }), encoding="utf-8")
            out = tmp / "native"
            result = subprocess.run([sys.executable, str(ROOT / "scripts/knc_twin.py"),
                                     "prepare-native", str(kernel), "--out", str(out), "--no-check"],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            request = json.loads((out / "request.json").read_text())
            table = request["segments"]
            self.assertEqual([(s["addr"], s["size"]) for s in table],
                             [(0x20100000, 65536), (far, 65536)])
            self.assertEqual((out / table[0]["file"]).read_bytes()[2056:2064], struct.pack("<Q", far))
            asm = (out / "kernel.S").read_text()
            driver = (out / "driver.c").read_text()
            self.assertNotIn("knc_twin_mem+", asm)
            self.assertIn("movabsq $0x20100808, %rsp", asm)
            self.assertIn("movabsq $0x%x, %%rcx" % far, asm)
            for segment in table:
                self.assertIn("mmap((void *)(uintptr_t)0x%x" % segment["addr"], driver)
            for token in ("/proc/self/maps", "MAP_FIXED", "MAP_PRIVATE", "MAP_ANONYMOUS",
                          "invalid_input", "return 7", "SA_SIGINFO", "REG_RIP", "SIGSEGV",
                          "SIGBUS", "SIGILL", "SIGALRM", "alarm(timeout_s)", "_exit(124)", "_exit(139)"):
                self.assertIn(token, driver)
            for phase in (2, 3, 4):
                self.assertIn("movl $%d, knc_twin_phase(%%rip)" % phase, asm)
            self.assertEqual(driver, (out / "host-smoke/driver_host.c").read_text())
            assembler = shutil.which("as")
            if assembler:
                assembled = subprocess.run([assembler, "--64", "-o", str(tmp / "fixture.o"),
                                             str(out / "host-smoke/kernel_host.S")],
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.assertEqual(assembled.returncode, 0, assembled.stdout[-3000:])
            measurement = tmp / "measurement.json"
            m = {"schema": NATIVE_MEASUREMENT_SCHEMA, "job_id": "fixture", "measured_utc": "fixture",
                 "card_profile": "fixture", "results": [{"threads_per_core": 1, "ticks_per_unit_per_thread": 1}]}
            for segments in (None, table[:-1], table):
                m["segments"] = segments
                measurement.write_text(json.dumps(m))
                if segments == table:
                    import_native(str(measurement), str(out / "request.json"), str(tmp / "import"))
                else:
                    with self.assertRaisesRegex(InvalidInput, "segments"):
                        import_native(str(measurement), str(out / "request.json"), str(tmp / "import"))

    def test_segments_closer_than_64k_are_merged(self):
        # Cygwin maps in 64 KiB granules; two pages 8 KiB apart must become one segment or the host smoke collides.
        from knc_model.kernel import Kernel
        from knc_model.native import _memory_image
        raw = {"schema": "knc-twin.kernel/1", "name": "gap", "entry": "function", "unit_of_work": {"count": 1},
               "init": {"memory": [{"addr": "0x20100000", "u8": [1]}, {"addr": "0x20103000", "u8": [2]},
                                   {"addr": "0x20200000", "u8": [3]}]},
               "streams": [{"asm": "ret"}]}
        segs = [s for s, _ in _memory_image(Kernel(raw))]
        self.assertEqual([(s["addr"], s["size"]) for s in segs], [(0x20100000, 0x10000), (0x20200000, 0x10000)])


if __name__ == "__main__":
    unittest.main()
