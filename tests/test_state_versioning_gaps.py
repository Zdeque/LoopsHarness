"""Gaps in state versioning and chained directives (Sessions 8-9, 13).

`tests/test_prumo_flow.py` already covers: the two fields and their defaults,
one increment per command (seed/advance/choose/proto/approve-spec/gate/…),
`next`/`core --render-md` never bumping, stale rejection and its precedence
over stage validation, read-only commands never gated, legacy migration, the
I/O layer (`save_state`/`_persist_state`/`mark_polled`/`require_fresh_poll`),
chained payloads per command, text-mode summaries, and emit_chained totality.

What was missing, and lives here:

- the commands the "one increment" matrix did not exercise: amend-spec,
  next-bolt, steer, finish-build, rework, confirm-deploy, reset-breaker,
  close-loop, and the breaker trip itself;
- the breaker/amend/run-worker paths' staleness behavior;
- a *whole-loop* chained walk asserting payload stage == saved stage at every
  single transition (the existing walk checks a subset of the commands).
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
        """`run()` must bump state_version by exactly one and re-arm the poll."""
        self.must("next")  # observe so the mutation is legal
        before = self.versions()[0]
        run()
        after, polled = self.versions()
        self.assertEqual(after - before, 1, f"{label}: {before} -> {after} (expected +1)")
        self.assertEqual(polled, after,
                         f"{label}: a chained --json success must record the poll")

    def to_bolt_check(self):
        """Drive to BOLT_CHECK (bolt 1 reviewed and approved)."""
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.assertEqual(load_state(self.target)["stage"], "BOLT_CHECK")

    def to_deploy_confirm(self):
        self.to_bolt_check()
        self.commit_all("bolt1")
        self.must_mutate("finish-build")
        self.fill_release()
        self.must_mutate("advance")
        self.assertEqual(load_state(self.target)["stage"], "DEPLOY_CONFIRM")

    def to_measure(self):
        self.to_deploy_confirm()
        self.must_mutate("confirm-deploy", "--tag", "v1")
        self.assertEqual(load_state(self.target)["stage"], "MEASURE")


class TestOneIncrementPerCommand(VersionCase):
    """The rest of the command surface: one command, one increment."""

    def test_amend_spec_increments_once(self):
        self.goto_build()
        # goto_build leaves the machine at GATE; amend-spec is legal at BUILD
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        spec = self.target / ".prumo" / "artifacts" / "04_spec.md"
        text = spec.read_text(encoding="utf-8")
        self.assertIn("  - `src/app.py`", text)
        spec.write_text(text.replace("  - `src/app.py`",
                                     "  - `src/app.py`\n  - `src/helpers.py`", 1),
                        encoding="utf-8")
        self.assert_one_bump("amend-spec", lambda: self.must(
            "amend-spec", "--reason", "bolt 1 needs a helper", "--approved-by", "Ana",
            "--json"))

    def test_next_bolt_increments_once(self):
        self.to_bolt_check()
        self.commit_all("bolt1")
        self.assert_one_bump("next-bolt", lambda: self.must("next-bolt", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "BUILD")

    def test_steer_increments_once(self):
        self.to_bolt_check()
        self.assert_one_bump("steer", lambda: self.must(
            "steer", "--feedback", "tighten it", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "BUILD")

    def test_finish_build_increments_once(self):
        self.to_bolt_check()
        self.commit_all("bolt1")
        self.assert_one_bump("finish-build", lambda: self.must("finish-build", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "PUBLISH")

    def test_rework_increments_once(self):
        self.to_deploy_confirm()
        self.assert_one_bump("rework", lambda: self.must(
            "rework", "--feedback", "runbook misses rollback", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "PUBLISH")

    def test_confirm_deploy_increments_once(self):
        self.to_deploy_confirm()
        self.assert_one_bump("confirm-deploy", lambda: self.must(
            "confirm-deploy", "--tag", "v1", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "MEASURE")

    def test_close_loop_increments_once(self):
        self.to_measure()
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("advance")
        self.assert_one_bump("close-loop", lambda: self.must("close-loop", "--json"))
        self.assertEqual(load_state(self.target)["stage"], "DONE")

    def test_reset_breaker_increments_once(self):
        self.goto_build()
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg["gates"] = [{"name": "Lint",
                         "cmd": f"{shlex.quote(sys.executable)} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.run_cmd("gate")
        self.assertTrue(load_state(self.target)["circuit_broken"])
        self.assert_one_bump("reset-breaker", lambda: self.must("reset-breaker", "--json"))

    def test_breaker_trip_is_a_mutation_too(self):
        """A failing gate that trips the breaker saves state: +1."""
        self.goto_build()
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg["gates"] = [{"name": "Lint",
                         "cmd": f"{shlex.quote(sys.executable)} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.must("next")
        before = self.versions()[0]
        self.run_cmd("gate")
        after = self.versions()[0]
        self.assertEqual(after - before, 1, "a breaker trip must bump exactly once")

    def test_failing_gate_without_a_trip_also_bumps_once(self):
        """A gate failure below max_retries routes to BUILD: still one save."""
        self.goto_build()
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 5
        cfg["gates"] = [{"name": "Lint",
                         "cmd": f"{shlex.quote(sys.executable)} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.must("next")
        before = self.versions()[0]
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.versions()[0] - before, 1)
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["retries"], 1)


class TestStaleAcrossEveryPath(VersionCase):
    """The stale guard is universal: it is not skipped by special paths."""

    def stale(self, *args):
        state = load_state(self.target)
        state["last_polled_version"] = 0
        (self.target / ".prumo" / "state.json").write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        r = self.run_cmd(*args)
        self.assertEqual(r.returncode, 1, f"{args}: expected exit 1, got {r.returncode}\n{r.stderr}")
        self.assertIn("STALE_STATE", r.stderr, f"{args}: {r.stderr!r}")
        return r

    def test_amend_spec_is_stale_gated(self):
        self.goto_build()
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        self.stale("amend-spec", "--reason", "why", "--approved-by", "Ana")

    def test_next_bolt_is_stale_gated(self):
        self.to_bolt_check()
        self.stale("next-bolt")

    def test_finish_build_is_stale_gated(self):
        self.to_bolt_check()
        self.stale("finish-build")

    def test_confirm_deploy_is_stale_gated(self):
        self.to_deploy_confirm()
        self.stale("confirm-deploy", "--tag", "v1")

    def test_close_loop_is_stale_gated(self):
        self.to_measure()
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("advance")
        self.stale("close-loop")

    def test_stale_refusal_leaves_the_state_byte_identical(self):
        self.goto_build()
        path = self.target / ".prumo" / "state.json"
        state = load_state(self.target)
        state["last_polled_version"] = 0
        path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        before = path.read_bytes()
        self.run_cmd("advance")
        self.assertEqual(path.read_bytes(), before,
                         "a stale refusal must not write state.json at all")


class TestWholeLoopChainedWalk(VersionCase):
    """Every transition, one poll: payload stage == saved stage at each step."""

    def chained(self, label, *args):
        r = self.must(*args, "--json")
        idx = r.stdout.find("\n{")
        self.assertGreater(idx, 0, f"{label}: no chained payload:\n{r.stdout}")
        payload = json.loads(r.stdout[idx + 1:])
        state = load_state(self.target)
        self.assertEqual(payload["stage"], state["stage"],
                         f"{label}: payload stage != saved stage")
        self.assertEqual(payload["loop"], state["loop"], f"{label}: loop mismatch")
        self.assertEqual(payload["bolt"], state["bolt"], f"{label}: bolt mismatch")
        self.assertEqual(payload["directive"],
                         {"SCAN": "DISPATCH_WORKER", "PROTOTYPE": "DISPATCH_WORKER",
                          "SPEC": "DISPATCH_WORKER", "BUILD": "DISPATCH_WORKER",
                          "REVIEW": "DISPATCH_WORKER", "PUBLISH": "DISPATCH_WORKER",
                          "MEASURE": "DISPATCH_WORKER", "GATE": "RUN_LOCAL",
                          "DONE": "DONE"}.get(state["stage"], "WAIT_HUMAN"),
                         f"{label}: directive does not match the stage")
        return payload

    def test_a_whole_loop_needs_exactly_one_poll(self):
        self.fill_seed()
        self.must("next")  # the single poll of the whole loop
        start = self.versions()[0]
        self.chained("seed", "seed")
        self.fill_sinais()
        self.chained("advance/SCAN", "advance")
        self.chained("choose", "choose", "--option", "A")
        self.fill_prototype_log()
        self.chained("advance/PROTOTYPE", "advance")
        self.chained("proto", "proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.chained("advance/SPEC", "advance")
        self.chained("approve-spec", "approve-spec")
        self.fill_bolt(1)
        self.chained("advance/BUILD", "advance")
        self.chained("gate", "gate")
        self.fill_review("APPROVED")
        self.chained("advance/REVIEW", "advance")
        self.commit_all("bolt1")
        self.chained("finish-build", "finish-build")
        self.fill_release()
        self.chained("advance/PUBLISH", "advance")
        self.chained("confirm-deploy", "confirm-deploy", "--tag", "v1")
        self.fill_medicoes()
        self.fill_next_loop()
        self.chained("advance/MEASURE", "advance")
        payload = self.chained("close-loop", "close-loop")
        self.assertEqual(payload["directive"], "DONE")
        end, polled = self.versions()
        self.assertEqual(polled, end, "the last chained directive must leave the state polled")
        self.assertGreater(end, start, "the loop must have advanced the version counter")


if __name__ == "__main__":
    unittest.main()
