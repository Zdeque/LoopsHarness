"""State-versioning coverage for the v2 command surface.

The main flow module owns the basic contract; this file pins the commands and
failure paths that are easy to miss: every CHECK lifecycle command, amend-spec,
reset-breaker, breaker trips, and a whole-loop chained walk with no extra polls.
"""

import json
import shlex
import sys
import unittest

from tests.test_prumo_flow import PrumoTestCase, load_state, write_state_polled


class VersionCase(PrumoTestCase):
    def versions(self):
        s = load_state(self.target)
        return s["state_version"], s["last_polled_version"]

    def assert_one_bump(self, label, run):
        self.must("next")
        before = self.versions()[0]
        run()
        after, polled = self.versions()
        self.assertEqual(after - before, 1, f"{label}: {before} -> {after}")
        self.assertEqual(polled, after, f"{label}: chained success must record the poll")

    def make_build_amendable(self):
        self.goto_build()
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        spec = self.target / ".prumo" / "artifacts" / "01_spec.md"
        text = spec.read_text(encoding="utf-8")
        spec.write_text(text.replace("  - `src/app.py`", "  - `src/app.py`\n  - `src/helpers.py`", 1),
                        encoding="utf-8")

    def trip_breaker(self):
        self.goto_build()
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg["gates"] = [{"name": "Lint", "cmd": f"{shlex.quote(sys.executable)} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.must("next")
        before = self.versions()[0]
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertTrue(load_state(self.target)["circuit_broken"])
        return before


class TestOneIncrementPerCommand(VersionCase):
    def test_amend_spec_increments_once(self):
        self.make_build_amendable()
        self.assert_one_bump("amend-spec", lambda: self.must(
            "amend-spec", "--reason", "bolt 1 needs a helper", "--approved-by", "Ana", "--json"))

    def test_next_bolt_increments_once(self):
        self.goto_check(planned=2)
        self.commit_all("bolt1")
        self.assert_one_bump("next-bolt", lambda: self.must("next-bolt", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "BUILD")

    def test_steer_increments_once(self):
        self.goto_check(planned=2)
        self.assert_one_bump("steer", lambda: self.must("steer", "--feedback", "tighten it", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "BUILD")

    def test_rework_increments_once(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_spec()
        self.must_mutate("advance")
        self.assert_one_bump("rework", lambda: self.must(
            "rework", "--feedback", "tighten the contract", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "SPEC")

    def test_close_loop_increments_once(self):
        self.goto_check(planned=1)
        self.assert_one_bump("close-loop", lambda: self.must("close-loop", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "DONE")

    def test_drop_increments_once(self):
        self.goto_check(planned=1)
        self.assert_one_bump("drop", lambda: self.must(
            "drop", "--reason", "wrong direction", "--approved-by", "Ana", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "DONE")

    def test_reset_breaker_increments_once(self):
        self.trip_breaker()
        self.assert_one_bump("reset-breaker", lambda: self.must("reset-breaker", "--json"))

    def test_breaker_trip_is_a_mutation_too(self):
        before = self.trip_breaker()
        self.assertEqual(self.versions()[0] - before, 1)

    def test_failing_gate_without_a_trip_also_bumps_once(self):
        self.goto_build()
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 5
        cfg["gates"] = [{"name": "Lint", "cmd": f"{shlex.quote(sys.executable)} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.must("next")
        before = self.versions()[0]
        self.assertEqual(self.run_cmd("gate").returncode, 1)
        self.assertEqual(self.versions()[0] - before, 1)
        state = load_state(self.target)
        self.assertEqual((state["stage"], state["retries"]), ("BUILD", 1))


class TestStaleAcrossEveryPath(VersionCase):
    def stale(self, *args):
        state = load_state(self.target)
        state["last_polled_version"] = 0
        (self.target / ".prumo" / "state.json").write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        r = self.run_cmd(*args)
        self.assertEqual(r.returncode, 1, f"{args}: {r.stderr}")
        self.assertIn("STALE_STATE", r.stderr)
        return r

    def test_amend_spec_is_stale_gated(self):
        self.goto_build()
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        self.stale("amend-spec", "--reason", "why", "--approved-by", "Ana")

    def test_next_bolt_is_stale_gated(self):
        self.goto_check(planned=2)
        self.stale("next-bolt", "--approved-by", "Ana")

    def test_close_loop_is_stale_gated(self):
        self.goto_check(planned=1)
        self.stale("close-loop", "--approved-by", "Ana")

    def test_drop_is_stale_gated(self):
        self.goto_check(planned=1)
        self.stale("drop", "--reason", "wrong", "--approved-by", "Ana")

    def test_stale_refusal_leaves_state_byte_identical(self):
        self.goto_build()
        path = self.target / ".prumo" / "state.json"
        state = load_state(self.target)
        state["last_polled_version"] = 0
        path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        before = path.read_bytes()
        self.run_cmd("advance")
        self.assertEqual(path.read_bytes(), before)


class TestWholeLoopChainedWalk(VersionCase):
    def chained(self, label, *args):
        r = self.must(*args, "--json")
        idx = r.stdout.find("\n{")
        self.assertGreater(idx, 0, f"{label}: no chained payload:\n{r.stdout}")
        payload = json.loads(r.stdout[idx + 1:])
        state = load_state(self.target)
        self.assertEqual(payload["stage"], state["stage"], label)
        self.assertEqual(payload["loop"], state["loop"], label)
        self.assertEqual(payload["bolt"], state["bolt"], label)
        expected = {"SPEC": "DISPATCH_WORKER", "BUILD": "DISPATCH_WORKER",
                    "REVIEW": "DISPATCH_WORKER", "GATE": "RUN_LOCAL", "DONE": "DONE"}.get(
                        state["stage"], "WAIT_HUMAN")
        self.assertEqual(payload["directive"], expected, label)
        return payload

    def test_a_whole_loop_needs_exactly_one_poll(self):
        self.fill_seed()
        self.must("next")
        start = self.versions()[0]
        self.chained("seed", "seed")
        self.fill_spec(planned=1)
        self.chained("advance/SPEC", "advance")
        self.chained("approve-spec", "approve-spec")
        self.fill_bolt(1)
        self.chained("advance/BUILD", "advance")
        self.chained("gate", "gate")
        self.fill_review("APPROVED")
        self.chained("advance/REVIEW", "advance")
        payload = self.chained("close-loop", "close-loop")
        self.assertEqual(payload["directive"], "DONE")
        end, polled = self.versions()
        self.assertEqual(polled, end)
        self.assertGreater(end, start)


if __name__ == "__main__":
    unittest.main()
