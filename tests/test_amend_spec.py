"""Tests for `amend-spec`: the one controlled escape hatch from the frozen spec.

Freezing 01_spec.md by SHA-256 stops silent scope creep, but a real 0-to-1
build legitimately discovers a missing helper file or an interface that cannot
work. Without an explicit, audited path for that discovery the orchestrator
deadlocks. Because this is the only feature that deliberately loosens a
hardened invariant, every test here is about the invariant holding anyway:

* every refusal happens before anything is written;
* an unaudited edit still fails the gate with exit 2 (the freeze still bites);
* an amendment is recorded under a human name, with a reason, in the spec, in
  the state and in the tamper-evident audit chain.
"""

import json
import os
import re
import shlex
import subprocess
import sys
import unittest

from tests.test_prumo_flow import (
    PrumoTestCase,
    load_state,
    write_state,
    write_state_polled,
)

SPEC = "01_spec.md"


class AmendSpecTestCase(PrumoTestCase):
    """Shared helpers: a frozen spec at BUILD, and a legitimate contract edit."""

    def split_chained(self, r, label):
        """Split '<confirmation>\\n\\n<json>' into (confirmation, payload)."""
        idx = r.stdout.find("\n{")
        self.assertGreater(idx, 0, f"{label}: no chained JSON payload in stdout:\n{r.stdout}")
        return r.stdout[:idx].rstrip("\n"), json.loads(r.stdout[idx + 1:])

    def goto_frozen_build(self):
        """Drive the happy path to GATE, then sit at BUILD with a frozen spec."""
        self.goto_build()  # leaves the machine at GATE, observed
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        return state

    def spec_path(self):
        return self.target / ".prumo" / "artifacts" / SPEC

    def spec_text(self, planned=None):
        if planned is not None:
            return super().spec_text(planned)
        return self.spec_path().read_text(encoding="utf-8")

    def edit_spec(self, old, new):
        """Apply a real contract edit (the kind a bolt discovers it needs)."""
        text = self.spec_text()
        self.assertIn(old, text, "test setup: contract edit target not found in 01_spec.md")
        self.spec_path().write_text(text.replace(old, new, 1), encoding="utf-8")

    def amend_bolt1_files(self, extra="src/helpers.py"):
        self.edit_spec(
            "  - `src/app.py`",
            f"  - `src/app.py`\n  - `{extra}`",
        )

    def section6(self):
        text = self.spec_text()
        return text[text.index("## 6."):]

    def audit_lines(self):
        return (self.target / ".prumo" / "audit.log").read_text(encoding="utf-8").splitlines()

    def assert_nothing_written(self, old_hash, old_spec_text, label):
        """A refused amendment leaves state, spec and audit exactly as they were."""
        self.assertEqual(load_state(self.target)["spec_hash"], old_hash, label)
        self.assertEqual(self.spec_text(), old_spec_text, label)
        self.assertNotIn("SPEC_AMENDED", "\n".join(self.audit_lines()), label)


class TestAmendSpecHappyPath(AmendSpecTestCase):

    def test_amend_refreezes_and_resets_to_build(self):
        state = self.goto_frozen_build()
        old_hash = state["spec_hash"]
        old_bolt_base = state["bolt_base"]
        self.assertTrue(old_hash, "the spec must be frozen before it can be amended")

        self.amend_bolt1_files()
        r = self.must("amend-spec", "--reason",
                      "bolt 01 needs a shared helper file the plan missed",
                      "--approved-by", "Ana")

        new_hash = load_state(self.target)["spec_hash"]
        self.assertNotEqual(new_hash, old_hash, "the amendment must re-freeze the spec")
        self.assertRegex(new_hash, r"^[0-9a-f]{64}$")
        # the confirmation names both hashes and the stage reset
        self.assertIn(old_hash[:12], r.stdout)
        self.assertIn(new_hash[:12], r.stdout)
        self.assertIn("back to the builder", r.stdout)

        # both digest lines in the spec carry the new hash
        text = self.spec_text()
        self.assertIn(f"- **Frozen SHA-256:** `{new_hash}`", text)
        self.assertIn(f"- **Spec SHA-256 Digest:** `{new_hash}`", text)

        after = load_state(self.target)
        self.assertEqual(after["stage"], "BUILD", "the amended contract must be built again")
        self.assertEqual(after["bolt_base"], old_bolt_base,
                         "bolt_base is a fact about the diff, not the contract")
        self.assertFalse(after["awaiting_human"])
        # the stage was re-entered, so the baseline check is re-armed
        self.assertIn("bolts/bolt_01.md", after["baseline"])

    def test_amendment_is_recorded_in_the_spec_under_a_human_name(self):
        state = self.goto_frozen_build()
        approver_at_freeze = re.search(r"- \*\*Approved By:\*\* `([^`]+)`", self.spec_text()).group(1)
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "helper module missing from the plan",
                  "--approved-by", "Ana")

        sec6 = self.section6()
        self.assertIn("- **Decision:** `FROZEN`", sec6)
        self.assertRegex(sec6, r"- \*\*Last Amendment:\*\* `\d{4}-\d{2}-\d{2}T[^`]+ by Ana — helper module missing from the plan`")
        self.assertIn("by Ana — helper module missing from the plan", sec6)
        self.assertRegex(sec6, r"- \*\*Amendments:\*\* `\d{4}-\d{2}-\d{2}T")
        # the original freeze sign-off is preserved, not overwritten
        self.assertIn(f"- **Approved By:** `{approver_at_freeze}`", sec6)
        self.assertRegex(sec6, r"- \*\*Frozen At:\*\* `\d{4}-\d{2}-\d{2}T")
        # and no set_field label warning anywhere in this flow
        self.assert_no_set_field_warnings()

    def test_amend_audit_record_carries_the_full_story(self):
        state = self.goto_frozen_build()
        old_hash = state["spec_hash"]
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "bolt 01 needs a shared helper file",
                  "--approved-by", "Ana")
        new_hash = load_state(self.target)["spec_hash"]

        amended = [ln for ln in self.audit_lines() if "| SPEC_AMENDED |" in ln]
        self.assertEqual(len(amended), 1, amended)
        line = amended[0]
        self.assertIn("loop=1", line)
        self.assertIn("bolt=1", line)
        self.assertIn("approved_by=Ana", line)
        # the reason is kept verbatim (whitespace forces json quoting)
        self.assertIn('reason="bolt 01 needs a shared helper file"', line)
        self.assertIn(f"old_hash={old_hash}", line)
        self.assertIn(f"new_hash={new_hash}", line)
        # the chain is still verifiable after the amendment
        r = self.must("doctor")
        self.assertIn("PASS  audit", r.stdout)

    def test_amend_chains_the_build_directive(self):
        self.goto_frozen_build()
        self.amend_bolt1_files()
        r = self.must("amend-spec", "--reason", "helper file", "--approved-by", "Ana", "--json")
        head, payload = self.split_chained(r, "amend-spec")
        self.assertTrue(head.startswith("amend-spec: spec_hash"), head)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertEqual(payload["stage"], "BUILD")
        self.assertEqual(payload["role"], "builder")
        # the dispatched builder is told the contract moved
        self.assertIn("DISPATCH_WORKER [BUILD]", payload["prompt"])
        # ... and the chained directive was observed, so the next mutation is legal
        self.amend_bolt1_files("src/helpers2.py")
        self.must("amend-spec", "--reason", "one more helper", "--approved-by", "Ana")

    def test_amend_clears_stale_human_feedback(self):
        self.goto_frozen_build()
        fb = self.target / ".prumo" / "artifacts" / "human_feedback.md"
        fb.write_text("build it the old way\n", encoding="utf-8")
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "contract moved", "--approved-by", "Ana")
        self.assertFalse(fb.exists(), "a delivered feedback note must not leak into the new contract")

    def test_amend_preserves_retries(self):
        state = self.goto_frozen_build()
        state["retries"] = 1
        write_state_polled(self.target, state)
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "contract moved", "--approved-by", "Ana")
        self.assertEqual(load_state(self.target)["retries"], 1,
                         "an amendment is not a success; the failure budget persists")

    def test_amending_from_check_binds_the_next_bolt(self):
        state = self.goto_frozen_build()
        state["stage"] = "CHECK"
        state["bolt"] = 1
        write_state_polled(self.target, state)
        self.amend_bolt1_files()
        r = self.must("amend-spec", "--reason", "bolt 02 needs the helper too",
                      "--approved-by", "Ana")
        self.assertIn("back to the builder", r.stdout)
        after = load_state(self.target)
        self.assertEqual(after["stage"], "BUILD")
        self.assertEqual(after["bolt"], 1, "the amendment does not advance the bolt")
        amended = [ln for ln in self.audit_lines() if "| SPEC_AMENDED |" in ln]
        self.assertIn("from_stage=CHECK", amended[0])

    def test_amending_from_gate_recovers_a_tamper_blocked_gate(self):
        """GATE is a lawful amendment stage: the human can correct the contract."""
        self.goto_build()  # observed GATE, with the frozen spec in place
        before = load_state(self.target)
        self.assertEqual(before["stage"], "GATE")
        self.amend_bolt1_files()
        # The unaudited edit is a tamper as far as the digest is concerned;
        # amend-spec is the explicit recovery path, not a freeze bypass.
        r = self.must("amend-spec", "--reason", "bolt 01 needs a helper", "--approved-by", "Ana")
        self.assertIn("back to the builder", r.stdout)
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertNotEqual(state["spec_hash"], before["spec_hash"])
        amended = [ln for ln in self.audit_lines() if "| SPEC_AMENDED |" in ln]
        self.assertIn("from_stage=GATE", amended[0])
        # Rebuild honestly and the new frozen digest passes the gate.
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.assertEqual(load_state(self.target)["stage"], "REVIEW")


class TestAmendSpecRefusals(AmendSpecTestCase):
    """Every refusal exits non-zero, says why, and writes nothing."""

    def test_wrong_stage_is_refused(self):
        # SEED (fresh workspace, observed)
        self.must("next")
        r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid in stage SEED", r.stderr)

        # SPEC_APPROVAL: the spec is not frozen yet — use approve-spec
        self.goto_build()
        state = load_state(self.target)
        state["stage"] = "SPEC_APPROVAL"
        write_state_polled(self.target, state)
        r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid in stage SPEC_APPROVAL", r.stderr)

        # Other machine stages cannot amend; GATE remains legal in v2.
        self.amend_bolt1_files()
        for stage in ("SPEC", "REVIEW", "DONE"):
            state = load_state(self.target)
            state["stage"] = stage
            write_state_polled(self.target, state)
            r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana")
            self.assertEqual(r.returncode, 1, stage)
            self.assertIn(f"invalid in stage {stage}", r.stderr)
            self.assertIn("BUILD, CHECK, GATE", r.stderr, "the message must name the legal stages")

    def test_empty_reason_is_refused(self):
        state = self.goto_frozen_build()
        old_hash, old_text = state["spec_hash"], self.spec_text()
        for reason in ("", "   ", "\n\t "):
            r = self.run_cmd("amend-spec", "--reason", reason, "--approved-by", "Ana")
            self.assertEqual(r.returncode, 1, repr(reason))
            self.assertIn("--reason is required", r.stderr)
        r = self.run_cmd("amend-spec", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--reason is required", r.stderr)
        self.assert_nothing_written(old_hash, old_text, "empty reason")

    def test_missing_approver_is_refused(self):
        state = self.goto_frozen_build()
        old_hash, old_text = state["spec_hash"], self.spec_text()
        self.amend_bolt1_files()
        edited = self.spec_text()
        env = dict(os.environ)
        env.pop("PRUMO_MODE", None)
        env.pop("PRUMO_APPROVER", None)
        r = subprocess.run(
            [sys.executable, str(self.prumo_py), "amend-spec", "--reason", "x"],
            cwd=self.target, capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn("approver name is empty", r.stderr)
        self.assert_nothing_written(old_hash, edited, "missing approver")

    def test_ai_approver_is_refused(self):
        state = self.goto_frozen_build()
        old_hash = state["spec_hash"]
        self.amend_bolt1_files()
        edited = self.spec_text()
        for name in ("Claude", "Devin", "gpt-4", "the orchestrator", "An AI agent"):
            r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", name)
            self.assertEqual(r.returncode, 5, f"{name}: {r.stderr}")
            self.assertIn("approval rejected", r.stderr)
        self.assert_nothing_written(old_hash, edited, "AI approver")

    def test_no_frozen_hash_points_at_approve_spec(self):
        self.goto_frozen_build()
        state = load_state(self.target)
        state["spec_hash"] = ""
        write_state_polled(self.target, state)
        self.amend_bolt1_files()
        r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not frozen", r.stderr)
        self.assertIn("approve-spec", r.stderr)
        self.assertNotIn("SPEC_AMENDED", "\n".join(self.audit_lines()))

    def test_lint_failure_blocks_the_amendment(self):
        state = self.goto_frozen_build()
        old_hash = state["spec_hash"]
        # a subjective acceptance criterion: exactly what the lint exists for
        self.edit_spec(
            "| `AC-01` | Core module initializes and exits with code `0`. |",
            "| `AC-01` | Core module is fast and clean. |",
        )
        edited = self.spec_text()
        r = self.run_cmd("amend-spec", "--reason", "make it nicer", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not pass spec lint", r.stderr)
        self.assertIn("AC-01", r.stderr)
        self.assertIn("subjective word", r.stderr)
        self.assert_nothing_written(old_hash, edited, "lint failure")
        # a broken bolt plan is caught too
        self.edit_spec("  - `src/app.py`", "  - `path/to/app.py`")
        r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not pass spec lint", r.stderr)

    def test_worker_mode_is_refused(self):
        state = self.goto_frozen_build()
        old_hash, old_text = state["spec_hash"], self.spec_text()
        self.amend_bolt1_files()
        edited = self.spec_text()
        r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana",
                         env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 3)
        self.assertIn("PRUMO_MODE=worker", r.stderr)
        self.assert_nothing_written(old_hash, edited, "worker mode")

    def test_noop_amendment_is_refused(self):
        """A reason alone is not a contract change."""
        state = self.goto_frozen_build()
        old_hash, old_text = state["spec_hash"], self.spec_text()
        r = self.run_cmd("amend-spec", "--reason", "just logging", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("01_spec.md is unchanged", r.stderr)
        self.assertEqual(load_state(self.target)["spec_hash"], old_hash)
        self.assertEqual(self.spec_text(), old_text)
        # it is recorded as a no-op, never as an amendment
        log = "\n".join(self.audit_lines())
        self.assertIn("SPEC_AMEND_NOOP", log)
        self.assertNotIn("SPEC_AMENDED", log)

    def test_amendment_arms_the_next_command(self):
        """A text-mode amendment prints the next step, so the next command runs."""
        self.goto_frozen_build()
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "first amendment", "--approved-by", "Ana")
        new_hash = load_state(self.target)["spec_hash"]
        before = self.spec_text()
        self.amend_bolt1_files("src/second.py")
        # no `next` in between: the printed directive armed the next command
        self.must("amend-spec", "--reason", "second amendment", "--approved-by", "Ana")
        self.assertNotEqual(load_state(self.target)["spec_hash"], new_hash)
        self.assertNotEqual(self.spec_text(), before)
        self.assertEqual(len([l for l in self.audit_lines() if "SPEC_AMENDED" in l]), 2)

    def test_unpolled_state_is_refused(self):
        """The stale guard still refuses a state the orchestrator never saw."""
        self.goto_frozen_build()
        self.amend_bolt1_files()
        old_hash, old_text = load_state(self.target)["spec_hash"], self.spec_text()
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        r = self.run_cmd("amend-spec", "--reason", "x", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("STALE_STATE", r.stderr)
        self.assertEqual(load_state(self.target)["spec_hash"], old_hash)
        self.assertEqual(self.spec_text(), old_text)


class TestAmendSpecKeepsTheFreezeHonest(AmendSpecTestCase):
    """The escape hatch must not become a hole in the freeze."""

    def test_unaudited_edit_still_fails_the_gate_with_exit_2(self):
        state = self.goto_frozen_build()
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "helper file", "--approved-by", "Ana")
        self.fill_bolt(1)
        state = load_state(self.target)
        state["stage"] = "GATE"
        write_state_polled(self.target, state)
        # now edit the contract WITHOUT amending it
        self.edit_spec("  - `src/helpers.py`", "  - `src/helpers.py`\n  - `src/sneaky.py`")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 2, "an unaudited spec edit must still trip the digest check")
        self.assertIn("SPEC_TAMPER", r.stderr)
        last_error = (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8")
        self.assertIn("SPEC_TAMPER", last_error)

    def test_gate_accepts_the_amended_hash(self):
        self.goto_frozen_build()
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "helper file", "--approved-by", "Ana")
        state = load_state(self.target)
        state["stage"] = "GATE"
        write_state_polled(self.target, state)
        self.fill_bolt(1)
        r = self.must("gate")
        self.assertIn("Gate -> Review (PASS", r.stdout)

    def test_gate_never_accepts_the_old_hash(self):
        """Rolling the file back to the pre-amendment bytes fails the gate."""
        state = self.goto_frozen_build()
        old_text = self.spec_text()
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "helper file", "--approved-by", "Ana")
        state = load_state(self.target)
        state["stage"] = "GATE"
        write_state_polled(self.target, state)
        self.fill_bolt(1)
        self.spec_path().write_text(old_text, encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("SPEC_TAMPER", r.stderr)

    def test_amendment_trail_does_not_feed_the_digest(self):
        """The audit trail lives inside the contract without defining it.

        Recording an amendment rewrites the masked trail; a second amendment
        that changes nothing else is a no-op, proving the trail itself is not
        part of the digested text.
        """
        self.goto_frozen_build()
        self.amend_bolt1_files()
        self.must("amend-spec", "--reason", "first", "--approved-by", "Ana")
        first_hash = load_state(self.target)["spec_hash"]
        # a second attempt with a different reason only — the contract is the
        # same, so the digest must be too, whatever the trail would say
        self.must("next")
        r = self.run_cmd("amend-spec", "--reason", "a second, different reason",
                         "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("01_spec.md is unchanged", r.stderr)
        self.assertIn(first_hash[:12], r.stderr)
        self.assertEqual(load_state(self.target)["spec_hash"], first_hash)


class TestAmendSpecIsOffered(AmendSpecTestCase):
    """`next --json` surfaces the escape hatch where it is legal, never first."""

    def amend_option(self, payload):
        """The single amend option, read from wherever the directive carries it.

        WAIT_HUMAN carries options inside `question`; a DISPATCH_WORKER payload
        carries them at the top level as `options` ("what you may do instead of
        dispatching") and never carries a `question` at all (Session 13 A2).
        """
        if payload["directive"] == "DISPATCH_WORKER":
            self.assertNotIn("question", payload,
                             "a dispatch must not carry a question")
            opts = payload.get("options") or []
        else:
            q = payload.get("question") or {}
            opts = q.get("options") or []
        amend = [o for o in opts if " amend-spec " in f" {o.get('command', '')} "]
        self.assertEqual(len(amend), 1, f"expected exactly one amend option in {opts}")
        return opts, amend[0]

    def test_build_next_json_offers_amend(self):
        self.goto_frozen_build()
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertEqual(payload["stage"], "BUILD")
        opts, opt = self.amend_option(payload)
        self.assertFalse(opt["recommended"], "the amend option is never the recommendation")
        self.assertFalse(any(o["recommended"] for o in opts),
                         "at BUILD nothing is recommended over dispatching the builder")
        # a usable template: both placeholders, and the required flags
        self.assertIn("--approved-by {approver}", opt["command"])
        self.assertIn("--reason \"{feedback}\"", opt["command"])
        self.assertIn("Amend the spec", opt["label"])
        self.assertIn(".prumo/artifacts/01_spec.md", payload["artifacts"])

    def test_check_next_json_offers_amend(self):
        self.goto_frozen_build()
        state = load_state(self.target)
        state["stage"] = "CHECK"
        write_state_polled(self.target, state)
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        opts, opt = self.amend_option(payload)
        self.assertFalse(opt["recommended"])
        self.assertIn("--approved-by {approver}", opt["command"])
        self.assertIn("--reason \"{feedback}\"", opt["command"])
        self.assertEqual(opts[0]["label"], "Next build pass", "the recommendation is unchanged")
        # the template actually runs: substitute the placeholders and execute it
        command = opt["command"].replace("{approver}", "Ana")
        command = command.replace("{feedback}", "bolt 02 needs the helper module")
        argv = shlex.split(command)
        self.assertEqual(argv[:3], ["python", ".prumo/prumo.py", "amend-spec"], argv)
        self.amend_bolt1_files()
        self.must(*argv[2:])

    def test_other_stages_do_not_offer_amend(self):
        self.goto_frozen_build()
        for stage in ("SPEC_APPROVAL", "REVIEW", "DONE", "SEED"):
            state = load_state(self.target)
            state["stage"] = stage
            write_state_polled(self.target, state)
            payload = json.loads(self.must("next", "--json").stdout)
            opts = self.all_options(payload)
            commands = " ".join(o.get("command") or "" for o in opts)
            self.assertNotIn("amend-spec", commands, f"stage {stage} must not offer amend-spec")

    def test_worker_stages_other_than_build_offer_no_options(self):
        """A dispatch offers `options` only where an escape hatch exists."""
        self.goto_frozen_build()
        for stage in ("SPEC", "REVIEW"):
            state = load_state(self.target)
            state["stage"] = stage
            write_state_polled(self.target, state)
            payload = json.loads(self.must("next", "--json").stdout)
            self.assertEqual(payload["directive"], "DISPATCH_WORKER", stage)
            self.assertNotIn("question", payload, stage)
            self.assertNotIn("options", payload, f"{stage}: nothing to offer instead")

    def all_options(self, payload):
        if "question" in payload:
            return (payload.get("question") or {}).get("options") or []
        return payload.get("options") or []


class TestAmendSpecGuard(unittest.TestCase):
    """The devin_guard hook treats amend-spec as a human decision command."""

    def test_amend_spec_is_a_human_command(self):
        import importlib.util
        from pathlib import Path
        guard_path = (Path(__file__).resolve().parent.parent
                      / "prumo" / "payload" / "core" / "hooks" / "devin_guard.py")
        spec = importlib.util.spec_from_file_location("guard_for_amend_tests", guard_path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        self.assertIn("amend-spec", guard.HUMAN_COMMANDS)

    def test_amend_spec_blocked_without_approval_and_allowed_with_it(self):
        """Reuse the guard's own harness so the token flow is the real one."""
        from tests.test_devin_guard import GuardCase

        class Probe(GuardCase, unittest.TestCase):
            def runTest(self):
                pass

        probe = Probe()
        probe.setUp()
        try:
            cmd = ('python .prumo/prumo.py amend-spec --reason "needs a helper" '
                   '--approved-by Ana')
            blocked = probe.run_guard("exec-guard", probe.payload(command=cmd))
            probe.assertBlocked(blocked, "amend-spec")
            probe.run_guard("record", probe.payload())
            allowed = probe.run_guard("exec-guard", probe.payload(command=cmd))
            probe.assertAllowed(allowed)
            # single use: the next human command in the same turn is blocked again
            again = probe.run_guard("exec-guard", probe.payload(command=cmd))
            probe.assertBlocked(again)
        finally:
            probe.tearDown()


if __name__ == "__main__":
    unittest.main()
