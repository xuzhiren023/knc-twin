"""S14-33 catalog replay, row conversion and reciprocal capture imports."""
import json
import os
import struct
import tempfile
import unittest
from unittest.mock import patch

import helpers
from import_catalog_rows import summarize
from knc_model import native, reciprocal_tables
from validate_heldout import predict_case


class TestCatalogCalibration(unittest.TestCase):
    def test_scatter_calibration_reproduces_both_one_thread_rows(self):
        directory = os.path.join(helpers.ROOT, "tests", "heldout_native", "w10-scatter")
        with open(os.path.join(directory, "measurement.json"), encoding="utf-8") as stream:
            measured = json.load(stream)["per_variant"]
        prediction = predict_case(directory, max_seconds=None)
        for row in prediction["variants"]:
            if row["variant"] not in ("scatter_all_t1", "scatter_scattered_t1"):
                continue
            with self.subTest(variant=row["variant"]):
                self.assertEqual(row["status"], "ok", row)
                error = abs(row["predicted_cycles_per_unit"] / measured[row["variant"]] - 1)
                self.assertLessEqual(error, 0.15, row)

    def test_scatter_parameter_table_has_measured_and_fitted_context_entries(self):
        profile_path = os.path.join(helpers.ROOT, "profiles", "core-x100-measured.json")
        with open(profile_path, encoding="utf-8") as stream:
            params = json.load(stream)["parameters"]
        table = params["occupancy.scatter_cycles_per_line_by_contexts"]
        self.assertEqual(set(table["value"]), {"1", "2", "4"})
        self.assertEqual(table["status"], "derived")   # t2/t4 are fitted to the catalog rows (derived), not held out
        self.assertEqual(table["value"]["1"], 11.198651298694818)
        # The one-context entry is the measured slope; the multi-context entries are the shared-unit cost that
        # reproduces the rows under the engine's context serialization, and must stay below the raw slopes.
        for contexts in (2, 4):
            with open(os.path.join(helpers.ROOT, "tests", "heldout_native", "w10-scatter", "measurement-t%d.json" % contexts), encoding="utf-8") as stream:
                rows = json.load(stream)["rows"]
            by_test = {row["test"]: row["median_ticks_per_execution"] for row in rows}
            raw_slope = (by_test["scatter_scattered.rt"] - by_test["scatter_all.rt"]) / (32 * 15)
            self.assertLess(table["value"][str(contexts)], raw_slope)
            self.assertGreater(table["value"][str(contexts)], 4.0)
        self.assertIn("window10-scatter-t2", table["source"])
        self.assertIn("claude-9ff69c42d2f445e1ab72247e84215189", table["source"])

    def test_scatter_recorded_predictions_use_context_specific_costs(self):
        directory = os.path.join(helpers.ROOT, "tests", "heldout_native", "w10-scatter")
        prediction = predict_case(directory, max_seconds=None)
        measured = {}
        for contexts in (1, 2, 4):
            filename = "measurement%s.json" % ("" if contexts == 1 else "-t%d" % contexts)
            with open(os.path.join(directory, filename), encoding="utf-8") as stream:
                rows = json.load(stream)["per_variant"] if contexts == 1 else {
                    row["test"].replace(".rt", "") + "_t%d" % contexts: row["median_ticks_per_execution"]
                    for row in json.load(stream)["rows"]}
            measured.update(rows)
        by_name = {row["variant"]: row for row in prediction["variants"]}
        for contexts in (2, 4):
            name = "scatter_scattered_t%d" % contexts
            error = abs(by_name[name]["predicted_cycles_per_unit"] / measured[name] - 1)
            self.assertLessEqual(error, 0.15, by_name[name])

    def test_reciprocal_case_skips_when_local_captures_are_absent(self):
        directory = os.path.join(helpers.ROOT, "tests", "heldout_native", "w11-rcp23")
        with tempfile.TemporaryDirectory() as missing:
            with patch.object(reciprocal_tables, "table_path",
                              side_effect=lambda name: os.path.join(missing, name)):
                prediction = predict_case(directory, max_seconds=None)
        row = prediction["variants"][0]
        self.assertEqual(row["status"], "skipped", row)
        self.assertIn("table", row["message"].lower())
        self.assertIn("absent", row["message"].lower())

    def test_reciprocal_import_uses_portable_local_table_paths(self):
        directory = os.path.join(helpers.ROOT, "tests", "heldout_native", "w11-rcp23")
        with open(os.path.join(directory, "import.json"), encoding="utf-8") as stream:
            measurement = json.load(stream)
        with open(os.path.join(directory, "numerical-policy.json"), encoding="utf-8") as stream:
            tables = json.load(stream)["reciprocal_tables"]
        for row in measurement["results"]:
            with self.subTest(op=row["op"]):
                expected = "../../../fixtures/tables/" + tables[row["op"]]["file"]
                self.assertEqual(row["file"], expected)

    def test_catalog_replay_uses_static_trip_count(self):
        # Driver-dependent branches cannot terminate in functional execution.
        # A catalog case must instead replay the declared body three times.
        with tempfile.TemporaryDirectory() as directory:
            kernel = {
                "schema": helpers.SCHEMA, "name": "catalog-body",
                "unit_of_work": {"description": "one body", "count": 1},
                "loop": {"label": "body", "trip_count": 3},
                "max_steps": 20,
                "streams": [{"context": 0, "instructions": [
                    {"label": "body", "op": "nop", "ops": []},
                    {"op": "jmp", "ops": ["body"]}]}],
            }
            case = {
                "schema": "knc-twin.heldout-case/3", "kind": "catalog_microbenchmark",
                "scale": "core", "unit": "one body",
                "variants": [{"name": "body", "kernel": "kernel.json"}],
            }
            for name, data in (("case.json", case), ("kernel.json", kernel)):
                with open(os.path.join(directory, name), "w", encoding="utf-8") as stream:
                    json.dump(data, stream)
            prediction = predict_case(directory, max_seconds=1)
            row = prediction["variants"][0]
            self.assertEqual(row["status"], "ok", row)
            self.assertGreater(row["predicted_cycles_per_unit"], 0)

    def test_converter_keeps_thread_groups_and_execution_units(self):
        # driver.c prints rounds, elapsed nanoseconds, then worker TSC ticks.
        # The penultimate field is wall time, not the per-worker cycle count.
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "native.out")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write('policy ignored\nsample math.lat 1 0 0 0 10 100 200\n'
                             'sample math.lat 1 0 1 0 20 240 400\n'
                             'sample math.lat 4 0 0 0 10 300 500\n')
            rows = summarize(path)
            self.assertEqual([(r["threads"], r["median_ticks_per_execution"])
                              for r in rows], [(1, 20.0), (4, 50.0)])

    def test_table_import_preserves_captured_words(self):
        with tempfile.TemporaryDirectory() as directory:
            capture = os.path.join(directory, "capture.bin")
            with open(capture, "wb") as stream:
                stream.write(struct.pack("<I", 0x3f7fffff) * 1024)
            measurement = {
                "schema": native.NATIVE_MEASUREMENT_SCHEMA,
                "job_id": "s14-33-test", "measured_utc": "2026-11-16",
                "card_profile": "synthetic-demo", "synthetic": True,
                "kind": "rcp23-table", "results": [{
                    "op": "vrcp23ps", "file": "capture.bin", "entries": 1024,
                    "exponent_scaling_verified": True}],
            }
            path = os.path.join(directory, "measurement.json")
            with open(path, "w", encoding="utf-8") as stream:
                json.dump(measurement, stream)
            with patch.object(reciprocal_tables, "table_path",
                              side_effect=lambda name: os.path.join(directory, name)):
                result = native.import_native(path, None, os.path.join(directory, "import"))
                tables = reciprocal_tables.Tables(result["numerical_policy"]["reciprocal_tables"])
                self.assertEqual(tables.lookup("vrcp23ps", 0x3f800000), 0x3f7fffff)


if __name__ == "__main__":
    unittest.main()
