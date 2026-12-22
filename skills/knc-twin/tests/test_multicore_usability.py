"""T1-05 synthetic usability contracts; no native validation claims."""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

import helpers
from knc_model import cli
from knc_model.kernel import Kernel
from knc_model.functional import run_functional
from knc_model.errors import InvalidInput
from test_multicore_cli import register_kernel, copy_kernel


class TestMulticoreUsability(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="knc-twin-T1-05-")
        self.addCleanup(self.tmp.cleanup)
        self.serial = 0

    def save(self, raw):
        self.serial += 1
        path = os.path.join(self.tmp.name, "%d.json" % self.serial)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        return path

    def invoke(self, *args):
        self.serial += 1
        out = os.path.join(self.tmp.name, "out%d" % self.serial)
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
            try:
                code = cli.main(list(args) + ["--out", out])
            except SystemExit as e:
                code = e.code
        path = os.path.join(out, "result.json")
        self.assertTrue(os.path.isfile(path), capture.getvalue())
        with open(path, encoding="utf-8") as f:
            result = json.load(f)
        return code, result, path

    def test_cross_scale_streams_and_batch(self):
        for factory in (register_kernel, copy_kernel):
            base = factory(1)
            del base["streams"][0]["core"]
            core_path = self.save(base)
            code, core, core_result = self.invoke("simulate", core_path)
            self.assertEqual(code, 0)
            for scale in ("unit", "ring"):
                raw = factory(2)
                candidate_path = self.save(raw)
                code, candidate, candidate_result = self.invoke("simulate", candidate_path, "--scale", scale)
                self.assertEqual(code, 0)
                self.assertEqual(core["profile"]["core_profile_hash"], candidate["profile"]["core_profile_hash"])
                self.assertIsNotNone(candidate["profile"]["multicore_overlay_hash"])
                code, comparison, _ = self.invoke("compare", core_result, candidate_result, "--cross-scale")
                self.assertEqual(code, 0, comparison.get("message"))
                pred = comparison["prediction"]
                self.assertEqual(pred["result_class"]["class"], "unvalidated_scenario_estimate")
                row = next(x for x in pred["metrics"] if x["metric"] == "per_context_cycles_per_unit")
                self.assertEqual(row["baseline"], core["prediction"]["predicted_cycles"] / (base["unit_of_work"]["count"]))
                self.assertEqual(row["candidate"], candidate["prediction"]["predicted_cycles"] / (raw["unit_of_work"]["count"] / 2))
                self.assertAlmostEqual(row["ratio_candidate_over_baseline"], row["candidate"] / row["baseline"])
                bad = copy.deepcopy(candidate)
                bad["profile"]["core_profile_hash"] = "changed"
                code, result, _ = self.invoke("compare", core_result, self.save(bad), "--cross-scale")
                self.assertEqual(result["status"], "incompatible")
                bad = copy.deepcopy(candidate)
                bad["input"]["kernel"]["unit_of_work"]["count"] += 1
                code, result, _ = self.invoke("compare", core_result, self.save(bad), "--cross-scale")
                self.assertEqual(result["status"], "incompatible")
                manifest = self.save({"schema": cli.BATCH_SCHEMA, "baseline": "core", "candidates": [
                    {"name": "core", "kernel": core_path},
                    {"name": scale, "kernel": candidate_path, "scale": scale}]})
                code, batch, _ = self.invoke("batch", manifest, "--cross-scale")
                self.assertEqual(code, 0, batch.get("message"))
                rows = batch["prediction"]["candidates"]
                self.assertTrue(all(x["status"] == "ok" for x in rows), rows)
                self.assertAlmostEqual(rows[1]["ratio_to_baseline"], row["ratio_candidate_over_baseline"], places=4)

    def function(self):
        raw = register_kernel(2)
        raw.update(entry="function", calls={"GOMP_loop_end": {"cycles": 17, "model": "none"}})
        raw["scenario"] = {"memory": {"type": "line_tracking", "cold_level": "memory", "hardware_prefetcher": "off"},
                           "branch": {"type": "all_mispredicted"}}
        for c, stream in enumerate(raw["streams"]):
            stream["calls_table"] = [{"registers": {"rdi": 0x10000 + c * 0x1000, "rsi": 3}, "count": 1},
                                     {"registers": {"rdi": 0x10040 + c * 0x1000, "rsi": 7}, "count": 2}]
            stream.pop("expected")
            stream["instructions"] = [{"op": "mov", "ops": [{"base": "rdi", "size": 8}, "rsi"]},
                                      {"op": "call", "ops": ["GOMP_loop_end"]}, {"op": "ret"}]
        raw["expected"] = {"memory": [{"addr": 0x10000 + c * 0x1000 + offset, "u64": [value]}
                                        for c in range(2) for offset, value in ((0, 3), (64, 7))]}
        return raw

    def test_repeated_function_calls_and_costed_stubs(self):
        raw = self.function()
        interp, steps, check = run_functional(Kernel(raw))
        self.assertEqual(check["status"], "ok")
        self.assertEqual(steps, 18)
        for scale in ("unit", "ring"):
            code, result, _ = self.invoke("simulate", self.save(raw), "--scale", scale)
            self.assertEqual(code, 0, result.get("message"))
            self.assertEqual(result["prediction"]["stub_cycles_total"], 102)
            self.assertEqual(result["prediction"]["stub_calls"]["GOMP_loop_end"]["calls"], 6)
            # One issue decision or one first-cause stall per live context cycle,
            # including branches whose diagnostic penalty is precharged at issue.
            contexts = [ctx for tile in result["prediction"]["cores"] for ctx in tile["per_context"].values()]
            self.assertEqual(result["prediction"]["stall_attribution"]["total_cycles"],
                             sum(ctx["last_issue"] + 1 - ctx["issued"] + ctx["pairs"] for ctx in contexts))
            missing = copy.deepcopy(raw)
            del missing["calls"]["GOMP_loop_end"]["cycles"]
            code, result, _ = self.invoke("simulate", self.save(missing), "--scale", scale)
            self.assertEqual(result["status"], "missing_parameter")
        for count in (0, -1, True, 1.5):
            bad = copy.deepcopy(raw)
            bad["streams"][0]["calls_table"][0]["count"] = count
            with self.assertRaises(InvalidInput):
                Kernel(bad)

    def test_separated_first_blocking_stalls_and_sampling_refusal(self):
        raw = copy_kernel(2)
        raw["scenario"]["multicore"] = {"channel_interleave": "single_channel"}
        overlay = self.save({"schema": "knc-twin.profile/1", "id": "T1-05-queue-test", "version": "1",
                             "parameters": {"memory.channel_service_cycles_per_line": {
                                 "value": 256, "status": "synthetic", "unit": "cycles",
                                 "source": "T1-05 synthetic queue attribution test"}}})
        for scale in ("unit", "ring"):
            code, result, path = self.invoke("simulate", self.save(raw), "--scale", scale, "--overlay", overlay)
            self.assertEqual(code, 0, result.get("message"))
            stalls = result["prediction"]["stall_attribution"]
            for cause in ("ring_hops", "directory_lookup", "controller_queue_wait", "core_local_miss"):
                self.assertIn(cause, stalls["cycles"])
            self.assertGreater(stalls["cycles"]["ring_hops"], 0)
            self.assertGreater(stalls["cycles"]["directory_lookup"], 0)
            self.assertGreater(stalls["cycles"]["core_local_miss"], 0)
            self.assertGreater(stalls["cycles"]["controller_queue_wait"], 0)
            self.assertEqual(sum(stalls["cycles"].values()), stalls["total_cycles"])
            self.assertAlmostEqual(sum(stalls["shares"].values()), 1)
            with open(os.path.join(os.path.dirname(path), "summary.md"), encoding="utf-8") as f:
                self.assertIn("controller_queue_wait", f.read())
            code, refused, _ = self.invoke("sample-loop", self.save(raw), "--loop", "any", "--scale", scale)
            self.assertEqual(refused["status"], "unsupported")
            self.assertIn("T1-05", refused["message"])
