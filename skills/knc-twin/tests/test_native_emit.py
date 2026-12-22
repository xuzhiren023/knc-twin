import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parents[1]
TWIN = ROOT
SCRIPT = TWIN / "scripts" / "knc_twin.py"
PHIWEATHER = ROOT.parent.parent / "twin-study-20261116" / "sixth" / "held-out"


class NativeEmit(unittest.TestCase):
    def test_prepare_native_emits_host_smoke_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "smoke.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1", "name": "host-smoke",
                "entry": "function", "init": {},
                "streams": [{"asm": "ret"}],
            }), encoding="utf-8")
            output = tmp / "native"
            result = subprocess.run([sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check"], cwd=tmp, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            smoke = output / "host-smoke"
            self.assertTrue((smoke / "kernel_host.S").is_file())
            self.assertTrue((smoke / "driver_host.c").is_file())
            gcc = shutil.which("gcc")
            if gcc:
                built = subprocess.run([gcc, "-O1", "-pthread", "-o", str(smoke / "smoke.exe"),
                    "driver_host.c", "kernel_host.S"], cwd=smoke, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True)
                self.assertEqual(built.returncode, 0, built.stdout[-3000:])
                run = subprocess.run([str(smoke / "smoke.exe"), "--reps", "2", "--cpus", "0"],
                    cwd=smoke, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
                self.assertLess(run.returncode, 128, run.stdout[-3000:])

    def test_prepare_native_entry_function_calls_body_as_subroutine(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "function.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1", "name": "function-entry",
                "entry": "function", "init": {"registers": {"rsp": "0x2000"}},
                "streams": [{"context": 0, "asm": "movq 8(%rsp), %rax\nret"}],
            }), encoding="utf-8")
            output = tmp / "native"
            region_output = tmp / "region-native"
            result = subprocess.run([sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(region_output), "--no-check"], cwd=tmp, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            asm = (region_output / "kernel.S").read_text(encoding="utf-8")
            rsp = asm.index("leaq knc_twin_stack_top_ctx0(%rip), %rsp")
            call = asm.index("call knc_twin_kernel_ctx0_body")
            label = asm.index("knc_twin_kernel_ctx0_body:")
            body = asm.index("movq 8(%rsp), %rax")
            ret = asm.index("\tret", body)
            dump = asm.index("# ---- save architectural state")
            jump = asm.index("jmp knc_twin_kernel_ctx0_after_body")
            after = asm.index("knc_twin_kernel_ctx0_after_body:")
            self.assertLess(rsp, call)
            self.assertLess(call, jump)        # the call must be followed by a jump over the body,
            self.assertLess(jump, label)       # otherwise the body re-enters itself on return (T1-19)
            self.assertLess(label, body)
            self.assertLess(body, ret)
            self.assertLess(ret, after)
            self.assertLess(after, dump)
            self.assertEqual(asm.count("leaq knc_twin_stack_top_ctx0(%rip), %rsp"), 1)

            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1", "name": "region-entry",
                "init": {}, "streams": [{"context": 0, "asm": "ret"}],
            }), encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check"], cwd=tmp, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            asm = (output / "kernel.S").read_text(encoding="utf-8")
            self.assertNotIn("call knc_twin_kernel_ctx0_body", asm)

    def test_generated_two_context_program_is_k1om_legal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "two-context.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1", "name": "two-context-fence",
                "init": {}, "expected": {},
                "streams": [{"context": 0, "asm": "movl $1, %eax\n.Lloop:\nvsubps {rn-sae}, %zmm1, %zmm0, %zmm0\njknzd .Lloop, %k4\nret"}, {"context": 1, "asm": "ret"}],
            }), encoding="utf-8")
            output = tmp / "native"
            result = subprocess.run([sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check"], cwd=tmp, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            sources = [output / "driver.c", output / "kernel.S"]
            denied = {"emms", "femms", "fcomi", "fcomip", "fucomi", "fucomip", "cmpxchg16b",
                      "pause", "mfence", "lfence", "sfence", "monitor", "mwait", "sysenter", "sysexit"}
            for source in sources:
                text = source.read_text(encoding="utf-8")
                for mnemonic in denied:
                    self.assertNotRegex(text, r"(?i)(?<![A-Za-z0-9_])" + mnemonic + r"(?![A-Za-z0-9_])",
                                        "%s contains denied mnemonic %s" % (source.name, mnemonic))
            asm = (output / "kernel.S").read_text(encoding="utf-8")
            self.assertRegex(asm, r"jknzd knc_twin_kernel_ctx0_\.Lloop, %k4")
            self.assertRegex(asm, r"vsubps \{rn-sae\}, %zmm1, %zmm0, %zmm0")
            self.assertNotRegex(asm, r"\{r[nduz]\}(?:\s|,)")
            self.assertNotIn("_%k", asm)
            roots = [ROOT.parent.parent / "_shared" / "gcc-knc-16.2.0" / "bin",
                     ROOT.parent.parent / "_shared" / "toolchain" / "cross"]
            compiler = next((root / "k1om-mpss-linux-gcc" for root in roots
                             if (root / "k1om-mpss-linux-gcc").is_file()), None)
            if compiler is None:
                self.skipTest("K1OM toolchain absent; generated source mnemonic lint passed")
            probe = subprocess.run([str(compiler), "-x", "c", "-c", "-o", str(tmp / "probe.o"), "-"],
                                   input="int main(void) { return 0; }\n", cwd=tmp,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if probe.returncode:
                self.skipTest("K1OM compiler probe failed; build and lint skipped: " + probe.stdout[-2000:])
            binary = output / "knc_twin_native"
            built = subprocess.run([str(compiler), "-O2", "-pthread", "-o", str(binary),
                                    "driver.c", "kernel.S"], cwd=output,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(built.returncode, 0, built.stdout[-3000:])
            # the project's instruction lint: named by KNC_LINT, or tools/knc_lint of a repository the skill sits in
            named = [Path(os.environ["KNC_LINT"])] if os.environ.get("KNC_LINT") else []
            lint = next((p for p in named + [parent / "tools" / "knc_lint" for parent in ROOT.parents] if p.is_file()), None)
            if lint is None:
                self.skipTest("knc_lint not found (set KNC_LINT); the generated program built")
            checked = subprocess.run([sys.executable, str(lint), str(binary)], cwd=output,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(checked.returncode, 0, checked.stdout[-3000:])

    def test_prepare_native_places_initialized_stack_in_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "stack.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1",
                "name": "initialized-stack",
                "init": {"registers": {"rsp": "0x2000", "rbp": "0x2008"},
                         "memory": [{"addr": "0x2000", "u64": [7, 9]}]},
                "streams": [{"asm": "movq (%rsp), %rax\nmovq 8(%rbp), %rbx\nret"}],
            }), encoding="utf-8")
            output = tmp / "output"
            result = subprocess.run([
                sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check",
            ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            asm = (output / "kernel.S").read_text(encoding="utf-8")
            self.assertIn("movabsq $0x2000, %rsp", asm)
            self.assertIn("movabsq $0x2008, %rbp", asm)
            self.assertLess(asm.index("movq %rsp, knc_twin_saved_rsp+0(%rip)"), asm.index("movabsq $0x2000, %rsp"))
            self.assertLess(asm.index("movq knc_twin_saved_rsp+0(%rip), %rsp"), asm.index("popq %r15"))
            self.assertNotIn("NOTE: the region adjusts rsp", asm)
            self.assertLess(asm.index("knc_twin_saved_rsp:\n\t.zero 8"), asm.index("knc_twin_mem:"))
            self.assertLess(asm.rindex(".p2align 12"), asm.index("knc_twin_mem:"))

    def test_prepare_native_uses_private_stack_for_external_rsp(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "stack.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1",
                "name": "external-stack",
                "init": {"registers": {"rsp": "0x9000"}},
                "streams": [{"asm": "pushq %rax\npopq %rbx\nret"}],
            }), encoding="utf-8")
            output = tmp / "output"
            result = subprocess.run([
                sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check",
            ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            asm = (output / "kernel.S").read_text(encoding="utf-8")
            self.assertIn("leaq knc_twin_stack_top_ctx0(%rip), %rsp", asm)
            self.assertLess(asm.index(".zero 65536"), asm.index("knc_twin_stack_top_ctx0:"))
            self.assertLess(asm.index("movq knc_twin_saved_rsp+0(%rip), %rsp"), asm.index("popq %r15"))

    def test_prepare_native_uses_per_context_stack_and_saved_rsp(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "streams.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1",
                "name": "two-external-stacks",
                "init": {"registers": {"rsp": "0x9000"}},
                "streams": [
                    {"context": 0, "asm": "pushq %rax\npopq %rbx\nret"},
                    {"context": 1, "asm": "pushq %rax\npopq %rbx\nret"},
                ],
            }), encoding="utf-8")
            output = tmp / "output"
            result = subprocess.run([
                sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check",
            ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            asm = (output / "kernel.S").read_text(encoding="utf-8")
            self.assertIn("movq %rsp, knc_twin_saved_rsp+0(%rip)", asm)
            self.assertIn("movq %rsp, knc_twin_saved_rsp+8(%rip)", asm)
            self.assertIn("movq knc_twin_saved_rsp+0(%rip), %rsp", asm)
            self.assertIn("movq knc_twin_saved_rsp+8(%rip), %rsp", asm)
            self.assertIn("leaq knc_twin_stack_top_ctx0(%rip), %rsp", asm)
            self.assertIn("leaq knc_twin_stack_top_ctx1(%rip), %rsp", asm)
            self.assertLess(asm.index(".zero 131072"), asm.index("knc_twin_stack_top_ctx0:"))
            self.assertLess(asm.index("knc_twin_stack_top_ctx0:"), asm.index("knc_twin_stack_top_ctx1:"))
            self.assertLess(asm.index("knc_twin_saved_rsp:"), asm.index("knc_twin_mem:"))
            self.assertLess(asm.rindex(".p2align 12"), asm.index("knc_twin_mem:"))

    def test_rollup_classification_requires_candidate_held_out_band(self):
        sys.path.insert(0, str(TWIN / "scripts"))
        from knc_model.cli import rollup_result_class

        self.assertEqual(rollup_result_class([{"ratio": 1.0}], [])["class"],
                         "unvalidated_scenario_estimate")
        self.assertEqual(rollup_result_class([], [])["class"],
                         "unvalidated_scenario_estimate")
        self.assertEqual(rollup_result_class([{"candidate": {}, "band_basis": "held-out S12-31"}], [])["class"],
                         "calibrated_forecast")

    def test_prepare_native_relocates_absolute_memory_operands(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            kernel = tmp / "kernel.json"
            kernel.write_text(json.dumps({
                "schema": "knc-twin.kernel/1",
                "name": "absolute-memory-relocation",
                "init": {"memory": [{"addr": "0x1000", "u64": [7]}]},
                "streams": [{"asm": "movq 0x1000, %rax\nret"}],
            }), encoding="utf-8")
            output = tmp / "output"
            result = subprocess.run([
                sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                "--out", str(output), "--no-check",
            ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            asm = (output / "kernel.S").read_text(encoding="utf-8")
            self.assertIn("movq 4096, %rax", asm)
            self.assertNotIn("knc_twin_mem+", asm)
            self.assertNotRegex(asm, r"\(\s*\)")

            symbol = tmp / "symbol.json"
            symbol.write_text(json.dumps({
                "schema": "knc-twin.kernel/1",
                "name": "resolved-rip-symbol-relocation",
                "init": {
                    "memory": [{"addr": "0x1000", "u64": [7]}],
                    "symbols": {"data": "0x1000"},
                },
                "streams": [{"asm": "movq data(%rip), %rax\nret"}],
            }), encoding="utf-8")
            symbol_output = tmp / "symbol-output"
            symbol_result = subprocess.run([
                sys.executable, str(SCRIPT), "prepare-native", str(symbol),
                "--out", str(symbol_output), "--no-check",
            ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(symbol_result.returncode, 0, symbol_result.stdout[-3000:])
            symbol_asm = (symbol_output / "kernel.S").read_text(encoding="utf-8")
            self.assertIn("movq 4096, %rax", symbol_asm)
            self.assertNotIn("knc_twin_mem+", symbol_asm)
            self.assertNotRegex(symbol_asm, r"\(\s*\)")

            outside = tmp / "outside.json"
            outside.write_text(json.dumps({
                "schema": "knc-twin.kernel/1",
                "name": "absolute-memory-outside-image",
                "init": {"memory": [{"addr": "0x1000", "u64": [7]}]},
                "streams": [{"asm": "movq 0x2000, %rax\nret"}],
            }), encoding="utf-8")
            rejected = subprocess.run([
                sys.executable, str(SCRIPT), "prepare-native", str(outside),
                "--out", str(tmp / "outside-output"), "--no-check",
            ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("absolute memory address 0x2000 lies outside", rejected.stdout)

    def test_rollup_needs_a_validated_candidate_shape(self):
        base = {
            "schema": "knc-twin.kernel/1", "unit_of_work": {"description": "x", "count": 1},
            "init": {}, "expected": {}, "streams": [{"context": 0, "instructions": []}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name, extra in (("baseline", {}), ("candidate", {}),
                                ("validated", {"provenance": {"shape": "register_vector_chain_l1"}})):
                (tmp / (name + ".json")).write_text(json.dumps(dict(base, name=name, **extra)), encoding="utf-8")
            def classify(candidate):
                manifest = tmp / "manifest.json"
                region = {"name": "r", "share": 0.5, "baseline": "baseline.json"}
                if candidate:
                    region["candidate"] = candidate
                manifest.write_text(json.dumps({"schema": "knc-twin.rollup/1", "regions": [region]}), encoding="utf-8")
                output = tmp / ("out-" + str(candidate))
                result = subprocess.run([sys.executable, str(SCRIPT), "rollup", str(manifest), "--profile", "card-7120-measured", "--out", str(output)],
                                        cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.assertEqual(result.returncode, 0, result.stdout[-3000:])
                return json.loads((output / "result.json").read_text(encoding="utf-8"))["prediction"]["result_class"]["class"]
            self.assertEqual(classify(None), "unvalidated_scenario_estimate")
            self.assertEqual(classify("candidate.json"), "unvalidated_scenario_estimate")

    @unittest.skipUnless(PHIWEATHER.exists(), "PhiWeather held-out kernel is not available")
    def test_phiweather_kernel_has_no_empty_memory_operands(self):
        kernels = list(PHIWEATHER.rglob("*.json"))
        kernels = [p for p in kernels if "kernel" in p.name.lower()]
        self.assertTrue(kernels, "no PhiWeather kernel JSON found")
        for kernel in kernels:
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "native"
                result = subprocess.run([
                    sys.executable, str(SCRIPT), "prepare-native", str(kernel),
                    "--out", str(output), "--no-check",
                ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                self.assertEqual(result.returncode, 0, result.stdout[-3000:])
                asm = (output / "kernel.S").read_text(encoding="utf-8")
                self.assertNotRegex(asm, r"\(\s*\)", str(kernel))


if __name__ == "__main__":
    unittest.main()
