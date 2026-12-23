"""Tests for the card-scale rules added in 0.5.0 after the first comparison with the card
(CHANGELOG.md): which thread of a core gets a freed request entry, the limit on the transactions a
tag directory has in hand, mirror cores, the probe's wrong-map controls, and the result class.

Model tests on small cases. They are not hardware validation: the comparison with the card is
scripts/validate_card.py and references/card-validation.md.
"""
import json
import os
import tempfile
import unittest

import helpers
from helpers import profile

from knc_model import cardcases as cc, cardlayout as cl, functional, multicore
from knc_model.errors import InvalidInput
from knc_model.multicore import Fabric
from knc_model.util import resource_path

RING = resource_path("profiles", "ring-7120.json")
TURBO = resource_path("profiles", "state-turbo-on.json")


def overlay(tmp, **params):
    """A profile overlay file with the given parameter values."""
    path = os.path.join(tmp, "overlay-%d.json" % len(os.listdir(tmp)))
    body = {"schema": "knc-twin.profile/1", "id": "test-overlay", "version": "1", "kind": "overlay",
            "description": "test", "parameters": {k: {"value": v, "unit": "test", "status": "synthetic", "source": "test"}
                                                  for k, v in params.items()}}
    with open(path, "w") as f:
        json.dump(body, f)
    return path


def one_core(spec, lines, prof, record=True):
    """One core running a probe case with its two threads, as scripts/validate_card.py runs it."""
    args = dict(ncores=1, siblings=2, excluded=(), buffer_lines=cl.BUFFER_LINES // 4)
    b, scenario, scale = cl.build(spec, lines=lines, mode="ring", layout_args=args)
    kernel = b.kernel(scenario)
    interp, steps, check = functional.run_functional(kernel)
    return multicore.simulate(kernel, prof, interp.traces, scale, None, None, record_issue=record)


class TestRequestEntryGrant(unittest.TestCase):
    """Two threads of a core that both wait for a request entry: with the strict rule the one that
    issued longest ago gets it and the two stay in step; the 7120 profile draws between them, and
    they drift apart as a random walk. That drift is what keeps a whole-card block walk from
    settling into even channel use (card: 6.4% below the ordered case with two threads per core,
    1.2% with one)."""

    def drift(self, rule):
        with tempfile.TemporaryDirectory() as tmp:
            extra = [overlay(tmp, **{"l2.request_entry_grant": rule})] if rule else []
            pred, _, _, log = one_core("block", 500, profile(overlays=[RING, TURBO] + extra))
        loads = sorted((e["cycle"], e["ctx"]) for e in log if e["op"] == "vmovaps")
        first = min(c for _, c in loads)
        lead, series = 0, []
        for _, c in loads:
            lead += 1 if c == first else -1
            series.append(lead)
        middle = series[len(series) // 5: len(series) * 4 // 5]     # without the start and the end
        return max(middle) - min(middle), pred["steady_state"]["card_gbs"]

    def test_strict_order_keeps_two_threads_in_step(self):
        self.assertLessEqual(self.drift("oldest")[0], 8)

    def test_a_draw_lets_two_threads_drift_apart(self):
        self.assertGreaterEqual(self.drift("random")[0], 16)

    def test_the_card_profile_draws_and_a_run_repeats_exactly(self):
        self.assertEqual(profile().get("l2.request_entry_grant"), "random")
        self.assertEqual(self.drift(None), self.drift("random"))
        self.assertEqual(self.drift(None), self.drift(None))

    def test_the_rate_of_one_core_does_not_depend_on_the_rule(self):
        self.assertAlmostEqual(self.drift("oldest")[1], self.drift("random")[1], delta=0.04 * self.drift("oldest")[1])

    def test_profiles_without_the_parameter_keep_the_strict_rule(self):
        self.assertFalse(helpers.load_profile("knc-common").has("l2.request_entry_grant"))
        k = helpers.kernel([{"op": "nop"}])
        self.assertFalse(helpers.simulate(k, helpers.load_profile("core-x100-measured"))[1].random_grant)

    def test_an_unknown_rule_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            prof = profile(overlays=[overlay(tmp, **{"l2.request_entry_grant": "newest"})])
            with self.assertRaises(InvalidInput):
                helpers.simulate(helpers.kernel([{"op": "nop"}]), prof)


class TestDirectoryEntries(unittest.TestCase):
    """td.entries: a tag directory has at most this many transactions in hand, from lookup to
    acknowledgement; a request that finds them taken waits at the directory."""
    LINES = (0, 62, 124, 186)       # four channels, so the channels do not queue

    def reads(self, entries):
        with tempfile.TemporaryDirectory() as tmp:
            prof = profile(overlays=[overlay(tmp, **{"td.entries": entries})])
        fabric = Fabric(prof, {0: 0}, scenario={"td_interleave": "single_slice"})
        txs = [fabric.request(0, line * 64, "read") for line in self.LINES]
        fabric.drain()
        return [t.result()["completed_cycle"] for t in txs], fabric

    def test_zero_means_no_limit(self):
        done, fabric = self.reads(0)
        self.assertEqual(fabric.td_entry_wait, 0)
        self.assertLess(done[-1] - done[0], done[0])        # the four reads overlap

    def test_requests_beyond_the_limit_wait_at_the_directory(self):
        free, _ = self.reads(0)
        done, fabric = self.reads(2)
        self.assertEqual(done[:2], free[:2])                # the first two are not held
        self.assertGreater(fabric.td_entry_wait, 0)
        self.assertGreater(done[2], free[2] + 100)
        self.assertGreater(done[3], free[3] + 100)

    def test_an_entry_is_held_until_the_acknowledgement(self):
        done, fabric = self.reads(1)
        # one at a time: each read starts its lookup after the acknowledgement of the one before
        # has gone back to the directory, so they follow each other a whole read apart
        for a, b in zip(done, done[1:]):
            self.assertGreater(b - a, 0.9 * done[0])

    def test_the_limit_is_a_whole_number(self):
        for bad in (-1, 2.5, True):
            with tempfile.TemporaryDirectory() as tmp:
                prof = profile(overlays=[overlay(tmp, **{"td.entries": bad})])
            with self.assertRaises(InvalidInput):
                Fabric(prof, {0: 0})

    def test_the_ring_profile_states_what_is_measured_and_what_is_not(self):
        raw = json.load(open(RING))["parameters"]
        for name in ("td.entries", "td.lookup_cycles"):
            self.assertEqual(raw[name]["status"], "derived")
            self.assertIn("provisional", raw[name]["note"])
            self.assertIn("not established", raw[name]["note"])
            self.assertEqual(raw[name]["uncertainty"].split(";")[0], "mechanism not identified")


class TestScenarioKeys(unittest.TestCase):
    """scenario.multicore is checked before anything runs: an unknown key, a detailed-core limit
    outside the card and more detailed cores than the limit are invalid input, not a number."""

    def run_cores(self, cores, **scenario):
        streams = [{"core": c, "context": 0, "instructions": [{"id": "n", "op": "add", "ops": ["rax", "rax"]}]} for c in cores]
        k = helpers.kernel(None, streams=streams, scenario={"multicore": scenario} if scenario else None)
        interp, steps, check = functional.run_functional(k)
        return multicore.simulate(k, profile(overlays=[RING]), interp.traces, "unit", None, None)[0]

    def test_eight_detailed_cores_is_the_limit_unless_the_scenario_raises_it(self):
        self.assertEqual(len(self.run_cores(range(8))["cores"]), 8)
        with self.assertRaises(InvalidInput):
            self.run_cores(range(9))
        self.assertEqual(len(self.run_cores(range(9), detailed_cores_limit=9)["cores"]), 9)

    def test_the_limit_stays_inside_the_card(self):
        for bad in (0, 61, True, "8"):
            with self.assertRaises(InvalidInput, msg=repr(bad)):
                self.run_cores(range(2), detailed_cores_limit=bad)

    def test_unknown_keys_are_refused(self):
        for bad in ({"epoch_cycles": 256}, {"background": {"seed": 1}}, {"background": {"epoch_cycles": 256}}):
            with self.assertRaises(InvalidInput, msg=str(bad)):
                self.run_cores(range(2), **bad)

    def test_a_core_sits_at_its_own_ring_stop_by_default(self):
        stops = profile(overlays=[RING]).get("ring.core_stops")
        pred = self.run_cores([0, 30, 59])
        self.assertEqual([c["placement"] for c in pred["cores"]], [stops[0], stops[30], stops[59]])
        with self.assertRaises(InvalidInput):
            self.run_cores([0, 30], placement={"0": 0})          # every detailed core must be named


class TestMirrorCores(unittest.TestCase):
    """A mirror core repeats the off-core requests of a detailed core on its own lines, from its own
    ring stop, inside its own request window."""

    def fabric(self, listed, **kw):
        f = Fabric(profile(), {0: 0}, background=True)
        f.start_mirrors([0], 2, 64 * 992, listed)
        return f

    def test_a_listed_mirror_sits_at_its_own_ring_stop(self):
        f = self.fabric([{"core": 30, "of": 0, "offset_bytes": 64 * 992}])
        self.assertEqual(f.placement[30], f.core_stops[30])
        self.assertNotEqual(f.placement[30], f.placement[0])
        self.assertEqual([m["core"] for m in f.mirror_cores], [30])

    def test_a_listed_mirror_must_be_complete_and_distinct(self):
        for bad in ({"core": 30, "of": 0},                                  # no offset
                    {"core": 30, "of": 0, "offset_bytes": 0},               # on the detailed core's own lines
                    {"core": 30, "of": 0, "offset_bytes": 100},             # not whole lines
                    {"core": 30, "of": 7, "offset_bytes": 64},              # not a detailed core
                    {"core": 0, "of": 0, "offset_bytes": 64},               # the detailed core itself
                    {"core": 30, "of": 0, "offset_bytes": 64, "lag_requests": -1},
                    {"core": 30, "of": 0, "offset_bytes": 64, "speed": 2}):
            with self.assertRaises(InvalidInput, msg=str(bad)):
                self.fabric([bad])

    def test_a_mirror_repeats_each_request_on_its_own_lines(self):
        f = self.fabric([{"core": 30, "of": 0, "offset_bytes": 64 * 992}])
        for line in range(40):
            f.request(0, line * 64, "read")
        f.drain()
        m = f.mirror_cores[0]
        self.assertEqual(m["issued"], 40)
        self.assertEqual(f.sources["background:memory"], 40)
        self.assertEqual(f.sources["memory"], 40)

    def test_every_finished_line_can_be_observed(self):
        """on_line: the caller sees each line that reached its core or controller, with its core,
        address, operation and whether a mirror asked for it. The card comparison counts the probe's
        buffer lines with it; the twin's own figure counts every line, the bookkeeping included."""
        seen = []
        f = self.fabric([{"core": 30, "of": 0, "offset_bytes": 64 * 992}])
        f.on_line = lambda now, core, address, operation, background: seen.append((core, address, operation, background))
        for line in range(5):
            f.request(0, line * 64, "read")
        f.request(0, 640, "no_read")
        f.drain()
        self.assertEqual(sorted(seen), sorted(
            [(0, line * 64, "read", False) for line in range(5)] + [(0, 640, "no_read", False)]
            + [(30, (992 + line) * 64, "read", True) for line in range(5)] + [(30, 992 * 64 + 640, "no_read", True)]))

    def test_simulate_passes_the_observer_on(self):
        seen = []
        prof = profile(overlays=[RING, TURBO])
        args = dict(ncores=1, siblings=2, excluded=(), buffer_lines=cl.BUFFER_LINES // 4)
        b, scenario, scale = cl.build("block", lines=200, mode="ring", layout_args=args)
        kernel = b.kernel(scenario)
        interp, steps, check = functional.run_functional(kernel)
        multicore.simulate(kernel, prof, interp.traces, scale, None, None, record_issue=False,
                           on_line=lambda now, core, address, operation, background: seen.append(address))
        buffer_lines = {a for a in seen if a >= cc.DATA}
        self.assertGreaterEqual(len(buffer_lines), 400)        # two threads, 200 lines each
        self.assertTrue(any(a < cc.DATA for a in seen))        # the stack and run list are traffic too

    def test_a_mirror_keeps_its_own_request_window(self):
        f = self.fabric([{"core": 30, "of": 0, "offset_bytes": 64 * 992}])
        window = profile().get("l2.outstanding_read_requests_per_core")
        for line in range(3 * window):
            f.request(0, line * 64, "read")
        m = f.mirror_cores[0]
        self.assertEqual(m["reads"], window)                 # the rest wait in its backlog
        self.assertEqual(m["waiting"], 2 * window)
        f.drain()
        self.assertEqual((m["reads"], m["waiting"], m["issued"]), (0, 0, 3 * window))

    def test_a_mirror_with_a_lag_starts_after_that_many_requests(self):
        f = self.fabric([{"core": 30, "of": 0, "offset_bytes": 64 * 992, "lag_requests": 10}])
        m = f.mirror_cores[0]
        for line in range(10):
            f.request(0, line * 64, "read")
        self.assertIsNone(m["started"])
        self.assertEqual(m["issued"], 0)
        f.request(0, 10 * 64, "read")
        self.assertIsNotNone(m["started"])
        f.drain()
        self.assertEqual(m["issued"], 11)

    def test_a_mirror_that_never_starts_is_an_error_not_a_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = dict(ncores=10, siblings=2, excluded=())
            b, scenario, scale = cl.build("block", lines=4 * cc.RUN, mode="ring", layout_args=args, lag=(10 ** 6, 10 ** 6 + 1))
            kernel = b.kernel(scenario)
            interp, steps, check = functional.run_functional(kernel)
            with self.assertRaises(InvalidInput) as caught:
                multicore.simulate(kernel, profile(overlays=[RING, TURBO]), interp.traces, scale, None, None, record_issue=False)
        self.assertIn("never started", str(caught.exception))


class TestWrongMapControls(unittest.TestCase):
    """The probe's two controls: --shuffle-map gives every 62-line run a class that has nothing to
    do with its channel; --phase 31 moves the run boundaries by half a run."""

    def test_probe_class_without_shuffle_is_the_channel(self):
        self.assertEqual([cl.probe_class(cl.RUN_BASE + r) for r in range(18)], [r % 16 for r in range(18)])

    def test_shuffled_classes_are_spread_over_all_channels(self):
        runs = cl.class_run_list({0}, 62 * 16 * 400, shuffle=True)
        self.assertTrue(runs)
        channels = {}
        for start, count in runs:
            ch = ((cl.BUFFER_OFFSET + start) // cc.RUN) % cc.CHANNELS
            channels[ch] = channels.get(ch, 0) + count
        self.assertEqual(len(channels), 16)
        total = sum(channels.values())
        self.assertLess(max(channels.values()), 2.0 * total / 16)
        self.assertAlmostEqual(total / float(62 * 16 * 400), 1 / 16.0, delta=0.02)

    def test_a_phase_of_31_puts_half_of_each_run_on_the_next_channel(self):
        runs = cl.class_run_list({3}, 62 * 16 * 8, phase=31)
        lines = [start + i for start, count in runs for i in range(count)]
        channels = [((cl.BUFFER_OFFSET + line) // cc.RUN) % cc.CHANNELS for line in lines]
        self.assertEqual(set(channels), {3, 4})
        self.assertAlmostEqual(channels.count(3) / float(len(channels)), 0.5, delta=0.05)

    def test_the_layout_carries_the_control_to_every_worker(self):
        ws = cl.layout("comb", ncores=4, siblings=2, excluded=(), shuffle=True)
        self.assertTrue(all(w["shuffle"] for w in ws))
        ws = cl.layout("comb", ncores=4, siblings=2, excluded=(), phase=31)
        self.assertTrue(all(w["phase"] == 31 and not w["shuffle"] for w in ws))


class TestResultClass(unittest.TestCase):
    """A unit/ring result is a calibrated forecast only for a run inside a scope the ring profile's
    validation block names; it then carries that scope's tolerance, evidence and conditions. A run
    outside every scope is an unvalidated estimate, and the reasons say which condition failed."""

    def block(self):
        with open(RING) as f:
            return json.load(f)["validation"]

    def scopes(self):
        return self.block()["scopes"]

    def run_case(self, spec, lines, cores=60, seed=1):
        args = dict(ncores=cores, siblings=2, excluded=(), buffer_lines=cl.BUFFER_LINES)
        b, scenario, scale = cl.build(spec, lines=lines, mode="ring", detailed=8, seed=seed, page_bytes=2 << 20, layout_args=args)
        kernel = b.kernel(scenario)
        interp, steps, check = functional.run_functional(kernel)
        pred = multicore.simulate(kernel, profile(overlays=[RING, TURBO]), interp.traces, scale, None, None, record_issue=False)[0]
        return pred["result_class"]

    def test_every_scope_states_tolerance_evidence_and_conditions(self):
        scopes = self.scopes()
        self.assertIn("stream_read", scopes)
        self.assertIn("one_core", scopes)
        for name, scope in scopes.items():
            self.assertGreater(scope["tolerance_percent"], 0, name)
            self.assertTrue(scope["evidence"] and scope["conditions"], name)

    def test_the_features_without_a_scope_state_their_measured_error(self):
        known = self.block()["known_errors"]
        for feature in ("stream_write", "mixed_read_write", "shared_lines"):
            self.assertNotIn(feature, self.scopes())
            self.assertTrue(known[feature], feature)

    def test_one_core_reading_is_a_forecast_with_the_stated_tolerance(self):
        pred = one_core("block", 2600, profile(overlays=[RING, TURBO]), record=False)[0]
        rc = pred["result_class"]
        self.assertEqual(rc["class"], "calibrated_forecast")
        self.assertEqual(rc["shape"], "one_core")
        self.assertEqual(rc["tolerance_percent"], self.scopes()["one_core"]["tolerance_percent"])
        self.assertEqual(rc["observed"]["active_cores"], 1)

    def test_eight_cores_reading_are_inside_the_read_scope(self):
        """The run here is short, to keep the test quick: the length of its steady-state window is the
        only condition of the scope it fails (TestRunLength), and with a window as long as the
        compared runs had it is a forecast."""
        rc = self.run_case("block@8", 300)
        self.assertEqual(rc["shape"], "stream_read")
        self.assertEqual(rc["observed"]["active_cores"], 8)
        self.assertEqual(rc["observed"]["threads_per_core"], 1)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertEqual([r for r in rc["reasons"] if "core cycles" not in r], [self.block()["known_errors"]["stream_read"]])
        block = self.block()
        long_enough = dict(rc["observed"], steady_cycles=120000)
        self.assertEqual(multicore.scope_failures(block["scopes"]["stream_read"]["requires"], long_enough, block["states"]), [])

    def test_thirty_cores_reading_are_outside_the_core_counts_validated(self):
        rc = self.run_case("rhalf@60", 1000)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertEqual(rc["observed"]["active_cores"], 30)
        self.assertTrue(any("30 active cores" in r for r in rc["reasons"]), rc["reasons"])

    def test_sixteen_cores_on_one_channel_are_outside_the_scope(self):
        rc = self.run_case("conc1@16", 1000)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertGreater(rc["observed"]["cores_per_channel"], 8)
        self.assertTrue(any("one channel" in r for r in rc["reasons"]), rc["reasons"])

    def test_stores_from_several_cores_are_named_with_their_measured_error(self):
        rc = self.run_case("wblock@15", 1000)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertTrue(any(self.block()["known_errors"]["stream_write"] in r for r in rc["reasons"]), rc["reasons"])

    def test_reads_without_software_hints_on_many_cores_are_outside_the_scope(self):
        rc = self.run_case("block@8~0,0", 300)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertFalse(rc["observed"]["software_hints"])
        self.assertTrue(any("hint" in r for r in rc["reasons"]), rc["reasons"])

    def test_lines_shared_between_cores_are_named_as_outside_the_scope(self):
        self.assertNotIn("shared_lines", self.scopes())
        import test_multicore_protocol as proto
        raw = proto.read_kernel(2, False)
        for stream in raw["streams"]:           # both cores read the same lines
            stream["init"] = {"registers": {"rax": 0x100000}}
            stream["expected"] = {}
        raw["init"] = {"memory": []}
        raw["memory_default"] = 0
        raw["scenario"]["multicore"].pop("channel_interleave")
        kernel = helpers.Kernel(raw, None)
        interp, steps, check = functional.run_functional(kernel)
        pred = multicore.simulate(kernel, profile(overlays=[RING, TURBO]), interp.traces, "unit", None, None, record_issue=False)[0]
        rc = pred["result_class"]
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate")
        self.assertTrue(any("shared" in r for r in rc["reasons"]), rc["reasons"])

    def test_a_replaced_channel_map_is_not_a_forecast(self):
        import test_multicore_protocol as proto
        raw = proto.read_kernel(2, False)
        for stream in raw["streams"]:
            stream["expected"] = {}
        raw["init"] = {"memory": []}
        raw["memory_default"] = 0
        kernel = helpers.Kernel(raw, None)
        interp, steps, check = functional.run_functional(kernel)
        pred = multicore.simulate(kernel, profile(overlays=[RING, TURBO]), interp.traces, "unit", None, None, record_issue=False)[0]
        rc = pred["result_class"]
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate")
        self.assertTrue(any("channel map" in r for r in rc["reasons"]), rc["reasons"])


ECC_OFF = resource_path("profiles", "state-ecc-off.json")


class TestComparedStates(unittest.TestCase):
    """A scope holds for the card states and the page size it was compared in. One core, and read
    latency, were measured with Turbo on and ECC on only; reads by many cores also with ECC off. A run
    in any other state, with 4 KiB pages, or with a sub-model of the comparison switched off is an
    estimate, and the reason says so."""

    def block(self):
        with open(RING) as f:
            return json.load(f)["validation"]

    def one(self, prof, page_bytes=2 << 20, hardware_prefetcher="auto", lines=300):
        args = dict(ncores=1, siblings=2, excluded=(), buffer_lines=cl.BUFFER_LINES // 4)
        b, scenario, scale = cl.build("block", lines=lines, mode="ring", page_bytes=page_bytes, layout_args=args)
        b.scenario["memory"]["hardware_prefetcher"] = hardware_prefetcher
        kernel = b.kernel(scenario)
        interp, steps, check = functional.run_functional(kernel)
        return multicore.simulate(kernel, prof, interp.traces, scale, None, None, record_issue=False)[0]["result_class"]

    def test_the_block_lists_the_states_by_the_parameters_that_change(self):
        states = self.block()["states"]
        self.assertEqual(sorted(states), ["A", "B", "C", "D"])
        for sid, overlays in (("A", [RING]), ("B", [RING, TURBO]), ("C", [RING, ECC_OFF]), ("D", [RING, TURBO, ECC_OFF])):
            prof = profile(overlays=overlays)
            self.assertEqual(multicore.card_state(prof, self.block()), sid)
            for key, value in states[sid]["values"].items():
                self.assertEqual(prof.get(key), value, (sid, key))
            self.assertTrue(states[sid]["text"])

    def test_a_profile_of_another_card_or_clock_is_no_measured_state(self):
        self.assertIsNone(multicore.card_state(profile("card-3120-documented", overlays=[RING]), self.block()))
        with tempfile.TemporaryDirectory() as tmp:
            fast = overlay(tmp, **{"card.clock_hz": 1551000000})
            prof = profile(overlays=[RING, TURBO, ECC_OFF, fast])
            self.assertIsNone(multicore.card_state(prof, self.block()))
            rc = self.one(prof)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertTrue(any("not among the measured" in r for r in rc["reasons"]), rc["reasons"])

    def test_one_core_is_a_forecast_where_it_was_measured(self):
        rc = self.one(profile(overlays=[RING, TURBO]), lines=2600)
        self.assertEqual(rc["class"], "calibrated_forecast", rc)
        self.assertEqual(rc["observed"]["card_state"], "B")
        self.assertEqual(rc["observed"]["page_bytes"], 2 << 20)

    def test_one_core_with_ecc_off_is_an_estimate(self):
        for overlays, sid in (([RING, TURBO, ECC_OFF], "D"), ([RING, ECC_OFF], "C"), ([RING], "A")):
            rc = self.one(profile(overlays=overlays))
            self.assertEqual(rc["class"], "unvalidated_scenario_estimate", (sid, rc))
            self.assertEqual(rc["observed"]["card_state"], sid)
            self.assertTrue(any(self.block()["states"][sid]["text"] in r and "compared" in r for r in rc["reasons"]), rc["reasons"])

    def test_four_kib_pages_are_an_estimate(self):
        rc = self.one(profile(overlays=[RING, TURBO]), page_bytes=4096)
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertEqual(rc["observed"]["page_bytes"], 4096)
        self.assertTrue(any("4096-byte pages" in r for r in rc["reasons"]), rc["reasons"])

    def test_a_sub_model_switched_off_is_an_estimate(self):
        rc = self.one(profile(overlays=[RING, TURBO]), hardware_prefetcher="off")
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertTrue(any("hardware_prefetcher" in r for r in rc["reasons"]), rc["reasons"])

    def test_every_scope_names_the_states_it_was_compared_in(self):
        block = self.block()
        for name, scope in block["scopes"].items():
            compared = scope["requires"]["compared"]
            self.assertTrue(compared and set(compared) <= set(block["states"]), name)
        self.assertEqual(sorted(block["scopes"]["one_core"]["requires"]["compared"]), ["B"])
        self.assertEqual(sorted(block["scopes"]["latency"]["requires"]["compared"]), ["B"])
        self.assertEqual(sorted(block["scopes"]["stream_read"]["requires"]["compared"]), ["B", "C", "D"])
        self.assertEqual(block["scopes"]["stream_read"]["requires"]["compared"]["D"], [[60, 60]])

    def test_the_scope_conditions_follow_the_state(self):
        block = self.block()
        req = block["scopes"]["stream_read"]["requires"]
        base = dict(threads_per_core=2, cores_per_channel=3.75, software_hints=True, page_bytes=2 << 20, steady_cycles=150000,
                    instructions_per_line=5.8)
        ok = lambda **o: multicore.scope_failures(req, dict(base, **o), block["states"])      # noqa: E731
        self.assertEqual(ok(card_state="B", active_cores=8), [])
        self.assertEqual(ok(card_state="C", active_cores=48), [])
        self.assertEqual(ok(card_state="D", active_cores=60), [])
        self.assertTrue(ok(card_state="D", active_cores=8))            # few cores with Turbo on and ECC off: no row
        self.assertTrue(ok(card_state="A", active_cores=60))           # the 4 KiB state was not rebuilt
        self.assertTrue(ok(card_state=None, active_cores=60))
        self.assertTrue(ok(card_state="B", active_cores=60, page_bytes=4096))


class TestRunLength(unittest.TestCase):
    """A forecast needs a run that shows a steady state. Each scope names the shortest steady-state
    window among the runs it was compared with; a run with a shorter window is an estimate.
    (Two threads of one core reading: 4.46 GB/s with 300 lines per thread, 5.38 with 2,000 and 5.33
    with 12,492, where the card reads 5.33. Eight cores: 29.8, 42.3 and 43.1 GB/s with 300, 2,000
    and 8,000 lines per thread.)"""

    def block(self):
        with open(RING) as f:
            return json.load(f)["validation"]

    def test_the_stream_scopes_name_their_shortest_compared_window(self):
        scopes = self.block()["scopes"]
        self.assertEqual(scopes["one_core"]["requires"]["min_steady_cycles"], 50000)
        self.assertEqual(scopes["stream_read"]["requires"]["min_steady_cycles"], 100000)
        for name in ("one_core", "stream_read"):
            self.assertIn("core cycles", scopes[name]["conditions"], name)

    def test_a_short_one_core_run_is_an_estimate_and_a_long_one_a_forecast(self):
        prof = profile(overlays=[RING, TURBO])
        short = one_core("block", 300, prof, record=False)[0]
        rc = short["result_class"]
        self.assertEqual(rc["class"], "unvalidated_scenario_estimate", rc)
        self.assertLess(rc["observed"]["steady_cycles"], 50000)
        self.assertEqual(len(rc["reasons"]), 1, rc["reasons"])
        self.assertIn("core cycles", rc["reasons"][0])
        self.assertIn("50000", rc["reasons"][0])
        long = one_core("block", 2600, prof, record=False)[0]
        rc = long["result_class"]
        self.assertEqual(rc["class"], "calibrated_forecast", rc)
        self.assertGreaterEqual(rc["observed"]["steady_cycles"], 50000)
        self.assertEqual(rc["observed"]["steady_cycles"], long["steady_state"]["to_cycle"] - long["steady_state"]["from_cycle"])
        # why the rule exists: the short run's figure is more than the scope's tolerance below the long one
        self.assertLess(short["steady_state"]["card_gbs"], 0.9 * long["steady_state"]["card_gbs"])

    def test_the_window_is_a_condition_like_the_others(self):
        block = self.block()
        req = block["scopes"]["stream_read"]["requires"]
        base = dict(card_state="B", active_cores=8, threads_per_core=2, cores_per_channel=1.0, software_hints=True, page_bytes=2 << 20,
                    instructions_per_line=5.8)
        fails = lambda **o: multicore.scope_failures(req, dict(base, **o), block["states"])      # noqa: E731
        self.assertEqual(fails(steady_cycles=100000), [])
        self.assertEqual(len(fails(steady_cycles=99999)), 1)
        self.assertEqual(len(fails()), 1)                      # a run that does not state its window is not inside the scope
        self.assertEqual(len(fails(steady_cycles=20000, active_cores=30)), 2)


if __name__ == "__main__":
    unittest.main()
