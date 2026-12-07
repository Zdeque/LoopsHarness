"""Guard tests: one test per safeguard, asserting exact exit codes."""

import json
import os
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

from tests.test_loops_flow import LoopsTestCase, load_state, write_state, write_state_polled


class TestGuards(LoopsTestCase):

    # --- artifact validation ---------------------------------------------

    def test_unchanged_from_template_blocks_advance(self):
        # SCAN advance without filling 01_sinais.md
        self.fill_seed()
        self.must_mutate("seed")
        self.must("next")  # observe SCAN so the artifact check is what refuses
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unchanged from template", r.stderr)

    def test_stale_baseline_blocks_advance(self):
        # re-advance without changing the artifact since the stage was entered
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")  # SCAN -> CHOOSE_SCOPE
        self.must_mutate("choose", "--option", "A")
        # rewrite 02_prototype_log once and advance; then try advancing again
        # from a manually reset PROTOTYPE stage without new changes
        self.fill_prototype_log()
        self.must_mutate("advance")  # -> PROTO_CHECK
        # force back to PROTOTYPE with the same file contents as baseline
        st = load_state(self.target)
        st["stage"] = "PROTO_CHECK"
        write_state_polled(self.target, st)
        # proto refine re-enters PROTOTYPE, recording current file as baseline
        self.must_mutate("proto", "--action", "refine", "--notes", "x")
        self.must("next")  # observe the transition before asserting the baseline check
        r = self.run_cmd("advance")  # nothing changed since re-entry
        self.assertEqual(r.returncode, 1)
        self.assertIn("unchanged since", r.stderr + r.stdout, r.stderr + r.stdout)

    # --- wrong-stage commands ---------------------------------------------

    def test_wrong_stage_commands(self):
        # fresh install is at SEED. Poll first: the stale-state guard runs
        # before the stage guard, and this test is about the stage guard.
        self.must("next")
        cases = [
            (("choose", "--option", "A"), "invalid in stage"),
            (("proto", "--action", "lock"), "invalid in stage"),
            (("approve-spec",), "invalid in stage"),
            (("next-bolt",), "invalid in stage"),
            (("steer", "--feedback", "x"), "invalid in stage"),
            (("finish-build",), "invalid in stage"),
            (("confirm-deploy",), "invalid in stage"),
            (("close-loop",), "invalid in stage"),
            (("rework", "--feedback", "x"), "invalid in stage"),
        ]
        for args, needle in cases:
            r = self.run_cmd(*args)
            self.assertEqual(r.returncode, 1, f"{args}: expected 1, got {r.returncode}")
            self.assertIn(needle, r.stderr, f"{args}: {r.stderr!r}")

    def test_advance_wrong_stage(self):
        self.must("next")  # observe SEED so the stage guard is what refuses
        r = self.run_cmd("advance")  # SEED is not an advance stage
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid in stage", r.stderr)

    # --- choose validation --------------------------------------------------

    def test_bad_choose_option(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must("next")  # observe the transition before asserting the option error
        r = self.run_cmd("choose", "--option", "Z")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)
        r = self.run_cmd("choose", "--option", "!!")
        self.assertEqual(r.returncode, 1)

    # --- prototype file requirement ------------------------------------------

    def test_prototype_requires_files(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must_mutate("choose", "--option", "A")
        # fill the log but write NO files in the prototype sandbox
        text = self._seeded_template("02_prototype_log.md") + "\n" + self._marker() + "\n"
        self.write_artifact("02_prototype_log.md", text)
        sandbox = self.target / ".loops" / "prototypes" / "loop_01"
        if sandbox.exists():
            for p in list(sandbox.iterdir()):
                p.unlink()
        self.must("next")  # observe the transition before asserting the file requirement
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("prototype", r.stderr.lower())

    # --- review must be decided --------------------------------------------

    def test_review_pending_blocks_advance(self):
        self.goto_build()
        self.must_mutate("gate")
        # leave 06_review.md at STATUS: PENDING (template default)
        text = self._seeded_template("06_review.md") + "\n" + self._marker() + "\n"
        self.write_artifact("06_review.md", text)
        self.must("next")  # observe the transition before asserting the review gate
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("PENDING", r.stderr)

    # --- close-loop when history exists -------------------------------------

    def test_close_loop_refuses_existing_history(self):
        hist = self.target / ".loops" / "history" / "loop_01"
        hist.mkdir(parents=True)
        st = load_state(self.target)
        st["stage"] = "CLOSE_LOOP"
        write_state_polled(self.target, st)
        r = self.run_cmd("close-loop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already exists", r.stderr)

    # --- reset-breaker when not tripped -------------------------------------

    def test_reset_breaker_not_tripped(self):
        self.must("next")  # observe the state before asserting the breaker check
        r = self.run_cmd("reset-breaker")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not tripped", r.stderr)

    # --- unconfigured gates ---------------------------------------------------

    def test_unconfigured_gates_exit_4(self):
        # restore the default config (blank gate commands)
        cfg_path = self.target / ".loops" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["gates"] = [
            {"name": "Lint", "cmd": ""},
            {"name": "Tests", "cmd": ""},
        ]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        self.goto_build()
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 4)
        self.assertIn("not configured", (r.stderr + r.stdout).lower())
        # stage unchanged, no retries consumed
        state = load_state(self.target)
        self.assertEqual(state["stage"], "GATE")
        self.assertEqual(state["retries"], 0)

    def test_next_json_unconfigured_gate_arrays(self):
        # at an unconfigured GATE, `next --json` carries machine-readable
        # unconfigured_gates / unconfigured_plugins arrays alongside WAIT_HUMAN
        self.goto_build()  # ends in GATE with configured gates
        cfg_path = self.target / ".loops" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["gates"] = [
            {"name": "Lint", "cmd": ""},
            {"name": "Tests", "cmd": "echo configured"},
        ]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        r = self.run_cmd("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        self.assertEqual(payload["unconfigured_gates"], ["Lint"])
        self.assertEqual(payload["unconfigured_plugins"], [])
        # an enabled plugin with a blank cmd shows up in unconfigured_plugins
        cfg["plugins"] = [{"name": "visual_proof", "enabled": True, "cmd": "  "}]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        payload = json.loads(self.run_cmd("next", "--json").stdout)
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        self.assertEqual(payload["unconfigured_plugins"], ["visual_proof"])
        # a disabled blank plugin is not a defect and is not listed
        cfg["plugins"] = [{"name": "visual_proof", "enabled": False, "cmd": ""}]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        payload = json.loads(self.run_cmd("next", "--json").stdout)
        self.assertEqual(payload["unconfigured_plugins"], [])
        # fully configured: RUN_LOCAL, no WAIT_HUMAN arrays
        cfg["gates"] = [{"name": "Lint", "cmd": "echo ok"}]
        cfg["plugins"] = []
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        payload = json.loads(self.run_cmd("next", "--json").stdout)
        self.assertEqual(payload["directive"], "RUN_LOCAL")
        self.assertNotIn("unconfigured_gates", payload)
        self.assertNotIn("unconfigured_plugins", payload)

    # --- out-of-scope files ----------------------------------------------------

    def test_out_of_scope_file_fails_gate(self):
        self.goto_build()
        # builder also touched a file outside the allowed list
        (self.target / "src" / "evil.py").write_text("# out of scope\n", encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1)
        le = self.target / ".loops" / "artifacts" / "last_error.txt"
        self.assertIn("src/evil.py", le.read_text(encoding="utf-8"))

    def test_in_scope_dir_entry_passes(self):
        # bolt 2 allows src/feature/ as a dir entry
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.commit_all("bolt1")
        self.must_mutate("next-bolt")
        self.fill_bolt(2)  # writes only src/feature/__init__.py
        self.must_mutate("advance")
        self.must("next")  # observe GATE before running the gate
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 0, f"in-scope dir entry should pass: {r.stderr}")

    # --- git requirements ------------------------------------------------------

    def test_approve_spec_without_git_fails(self):
        # remove the .git dir: scope_check needs a repo with commits
        import shutil as sh
        sh.rmtree(self.target / ".git")
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")
        self.must("next")  # observe SPEC_APPROVAL before asserting the git check
        r = self.run_cmd("approve-spec")
        self.assertEqual(r.returncode, 1)
        self.assertIn("git", r.stderr.lower())

    def test_gate_with_vanished_git_exit_4(self):
        self.goto_build()
        import shutil as sh
        sh.rmtree(self.target / ".git")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 4)
        state = load_state(self.target)
        self.assertEqual(state["stage"], "GATE")
        self.assertEqual(state["retries"], 0)

    # --- timeouts ----------------------------------------------------------------

    def test_gate_timeout_fails(self):
        cfg_path = self.target / ".loops" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["gates"] = [
            {"name": "Slow", "cmd": f"{py} -c \"import time;time.sleep(5)\"", "timeout_sec": 1},
        ]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        self.goto_build()
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1)
        ev = self.target / ".loops" / "artifacts" / "05_evidence.md"
        self.assertIn("TIMEOUT", ev.read_text(encoding="utf-8"))

    def test_gate_logs_written_per_attempt(self):
        self.goto_build()
        self.must_mutate("gate")
        evdir = self.target / ".loops" / "artifacts" / "evidence" / "bolt_01"
        self.assertTrue(evdir.exists(), "evidence attempt dir should exist")
        attempt = evdir / "attempt_01"
        self.assertTrue(attempt.exists(), f"attempt_01 missing; found {list(evdir.iterdir()) if evdir.exists() else 'nothing'}")
        logs = list(attempt.iterdir())
        self.assertTrue(logs, "at least one gate log file expected")
        # A passing gate moved to REVIEW, which seals 05_evidence.md into
        # .loops/.sealed/ (Session 10 physical blind review): read it there.
        ev = (self.target / ".loops" / ".sealed" / "05_evidence.md").read_text(encoding="utf-8")
        self.assertIn("Full log:", ev)

    # --- failing plugin -------------------------------------------------------------

    def test_failing_enabled_plugin_fails(self):
        cfg_path = self.target / ".loops" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["plugins"] = [
            {"name": "web_visual", "enabled": True, "cmd": f"{py} -c \"raise SystemExit(1)\""},
        ]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        self.goto_build()
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1)
        self.assertIn("web_visual", (self.target / ".loops" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))

    def test_disabled_plugin_skipped(self):
        cfg_path = self.target / ".loops" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["plugins"] = [
            {"name": "web_visual", "enabled": False, "cmd": f"{py} -c \"raise SystemExit(1)\""},
        ]
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        self.goto_build()
        self.must_mutate("gate")  # must pass; plugin is disabled

    # --- spec digest lines -------------------------------------------------------------

    def test_digest_line_edit_allowed_other_edit_tamper(self):
        self.goto_build()
        spec = self.target / ".loops" / "artifacts" / "04_spec.md"
        text = spec.read_text(encoding="utf-8")
        # editing the digest line value: allowed (masked)
        import re
        edited = re.sub(r"(Frozen SHA-256:\*\* `)[0-9a-f]+`", r"\g<1>deadbeef`", text, count=1)
        if edited == text:
            self.skipTest("digest line not found in spec")
        spec.write_text(edited, encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertNotEqual(r.returncode, 2, f"digest-line edit must not trigger tamper: {r.stderr}")
        # the passing gate moved the stage on; reset it to GATE for the tamper check
        st = load_state(self.target)
        st["stage"] = "GATE"
        write_state_polled(self.target, st)
        # now a real edit
        spec.write_text(edited + "\nsneaky change\n", encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 2)

    # --- approval validation -------------------------------------------------------------

    def test_missing_approver_exit_5(self):
        self.fill_seed()
        r = self.run_cmd("seed", env_extra={"LOOPS_APPROVER": ""})
        self.assertEqual(r.returncode, 5)
        self.assertIn("approver", (r.stderr + r.stdout).lower())

    def test_ai_approver_exit_5(self):
        self.fill_seed()
        r = self.run_cmd("seed", "--approved-by", "Devin")
        self.assertEqual(r.returncode, 5)
        r = self.run_cmd("seed", "--approved-by", "the AI assistant")
        self.assertEqual(r.returncode, 5)

    def test_human_approver_accepted_and_recorded(self):
        self.fill_seed()
        r = self.run_cmd("seed", "--approved-by", "Ana Silva")
        self.assertEqual(r.returncode, 0, r.stderr)
        seed = (self.target / ".loops" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        self.assertIn("`Ana Silva`", seed)
        audit = (self.target / ".loops" / "audit.log").read_text(encoding="utf-8")
        self.assertIn("Ana Silva", audit)

    def test_no_artifact_written_on_rejected_approval(self):
        self.fill_seed()
        before = (self.target / ".loops" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        r = self.run_cmd("seed", "--approved-by", "Devin")
        self.assertEqual(r.returncode, 5)
        after = (self.target / ".loops" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        self.assertEqual(before, after, "artifact must not change when approval is rejected")

    # --- worker mode --------------------------------------------------------------

    def test_worker_mode_refuses_state_changing_commands(self):
        env = {"LOOPS_MODE": "worker"}
        for args in [
            ("next",), ("advance",), ("gate",), ("seed",), ("choose", "--option", "A"),
            ("proto", "--action", "lock"), ("approve-spec",), ("next-bolt",),
            ("steer",), ("finish-build",), ("confirm-deploy",), ("reset-breaker",),
            ("close-loop",), ("rework", "--feedback", "x"), ("init",),
        ]:
            r = self.run_cmd(*args, env_extra=env)
            self.assertEqual(r.returncode, 3, f"{args}: expected 3, got {r.returncode}")
        # status and doctor are allowed
        for args in [("status",), ("doctor",)]:
            r = self.run_cmd(*args, env_extra=env)
            self.assertNotEqual(r.returncode, 3, f"{args} should be allowed in worker mode")

    # --- spec lint guards ---------------------------------------------------------------

    def test_subjective_ac_word_blocks_advance(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        spec = self.target / ".loops" / "artifacts" / "04_spec.md"
        text = spec.read_text(encoding="utf-8")
        text = text.replace("Core module initializes and exits with code `0`.",
                            "Core module is fast and initializes.")
        spec.write_text(text, encoding="utf-8")
        self.must("next")  # observe SPEC so the spec lint is what refuses
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fast", r.stderr)

    def test_too_many_open_questions_blocks_scan(self):
        self.fill_seed()
        self.must_mutate("seed")
        text = self._seeded_template("01_sinais.md")
        text = text.replace("### Option A: `<Short Candidate Title>`", "### Option A: `First`")
        text = text.replace("### Option B: `<Short Candidate Title>`", "### Option B: `Second`")
        text = text.replace("### Option C: `<Short Candidate Title>`", "### Option C: `Third`")
        text = text.replace(
            "- **Recommended Option:** `PENDING`",
            "- **Recommended Option:** `Option A`",
            1,
        )
        # add 6 open questions under section 6
        import re
        six_qs = "\n".join(f"{i}. question {i}?" for i in range(1, 7))
        text = re.sub(r"(### Open Questions for Human\n)",
                      r"\g<1>" + six_qs + "\n", text, count=1)
        text += "\n" + self._marker() + "\n"
        self.write_artifact("01_sinais.md", text)
        self.must("next")  # observe SCAN so the open-questions check is what refuses
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Open Questions", r.stderr)

    def test_undated_metric_blocks_measure(self):
        # drive to MEASURE
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.commit_all("bolt1")
        self.must_mutate("finish-build")
        self.fill_release()
        self.must_mutate("advance")
        self.must_mutate("confirm-deploy", "--tag", "v1")
        # fill 08 with an undated metric: replace NOT MEASURED with a bare figure
        text = self._seeded_template("08_medicoes.md")
        text = text.replace("`NOT MEASURED` *(or exact figure)*", "`42`", 1)
        text += "\n" + self._marker() + "\n"
        self.write_artifact("08_medicoes.md", text)
        self.fill_next_loop()
        self.must("next")  # observe MEASURE so the metric lint is what refuses
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("date", r.stderr.lower())

    # --- seed required fields ------------------------------------------------------------

    def test_seed_core_gate_precedes_seed_field_validation(self):
        # Even a completely filled seed cannot start a loop while the project
        # core is absent: the core interview is phase A and comes first.
        self.fill_seed()
        (self.target / ".loops" / "core.json").unlink()
        (self.target / ".loops" / "core.md").unlink()
        r = self.run_cmd("seed")
        self.assertEqual(r.returncode, 1)
        self.assertIn("seed: the project core is missing or invalid", r.stderr)
        self.assertIn("core.json: missing", r.stderr)
        self.assertIn("core.md: missing", r.stderr)
        self.assertNotIn("required fields are empty or missing", r.stderr)

    def test_seed_missing_fields_refused(self):
        # artifact differs from template (so the template guard passes) but the
        # required fields are still empty. The core itself is valid so the seed
        # field validation (not the core gate) is what refuses the transition.
        self.write_valid_core()
        text = self._seeded_template("00_seed.md") + "\n" + self._marker() + "\n"
        self.write_artifact("00_seed.md", text)
        r = self.run_cmd("seed")
        self.assertEqual(r.returncode, 1)
        self.assertIn("required fields", r.stderr.lower())
        # the error cites the CURRENT section numbers of the redesigned seed
        # template (core link §1, problem §2, audience §3, references §4,
        # success §7 — not the pre-renumbering ones)
        self.assertIn("How this loop serves the core (§1)", r.stderr)
        self.assertIn("Core Problem / Goal (§2)", r.stderr)
        self.assertIn("Primary User (§3)", r.stderr)
        self.assertIn("References (§4): no references with their why", r.stderr)
        self.assertIn("Observable Outcome (§7)", r.stderr)
        self.assertNotIn("Core Problem / Goal (§1)", r.stderr)
        self.assertNotIn("Primary User (§2)", r.stderr)
        self.assertNotIn("Observable Outcome (§6)", r.stderr)

    # --- rework routing --------------------------------------------------------------------

    def test_rework_routes_and_feedback_in_prompt(self):
        # SPEC_APPROVAL -> SPEC
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")  # SPEC -> SPEC_APPROVAL
        self.must_mutate("rework", "--feedback", "ACs too weak")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "SPEC")
        r = self.run_cmd("next")
        self.assertIn("ACs too weak", r.stdout)
        # feedback cleared after approve-spec path: rewrite spec, advance, approve
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        fb = self.target / ".loops" / "artifacts" / "human_feedback.md"
        self.assertFalse(fb.exists(), "feedback must be cleared on approve-spec")

    def test_rework_deploy_confirm_routes_to_publish(self):
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.commit_all("b1")
        self.must_mutate("finish-build")
        self.fill_release()
        self.must_mutate("advance")  # -> DEPLOY_CONFIRM
        self.must_mutate("rework", "--feedback", "runbook misses rollback")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "PUBLISH")
        r = self.run_cmd("next")
        self.assertIn("runbook misses rollback", r.stdout)

    def test_rework_invalid_stage(self):
        self.must("next")  # observe SEED so the stage guard is what refuses
        r = self.run_cmd("rework", "--feedback", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid in stage", r.stderr)

    def test_rework_requires_feedback(self):
        st = load_state(self.target)
        st["stage"] = "SPEC_APPROVAL"
        write_state_polled(self.target, st)
        r = self.run_cmd("rework", "--feedback", "   ")
        self.assertEqual(r.returncode, 1)
        self.assertIn("feedback", r.stderr.lower())


class TestDoctor(LoopsTestCase):
    """`doctor` health-report behavior — including the fixed AGENTS.md check
    (PASS exactly when both managed-block markers exist) and plugin validation
    (an enabled plugin with a blank command is a FAIL, mirroring gates)."""

    def _doctor(self):
        return self.run_cmd("doctor")

    @staticmethod
    def _status_of(output, check):
        """Extract the status word of doctor's line for a check, e.g. 'agents'."""
        for ln in output.splitlines():
            m = re.match(r"^(PASS|WARN|FAIL)\s\s" + re.escape(check) + r":", ln)
            if m:
                return m.group(1)
        return None

    def _write_config(self, cfg):
        cfg_path = self.target / ".loops" / "config.json"
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    def _read_config(self):
        cfg_path = self.target / ".loops" / "config.json"
        return json.loads(cfg_path.read_text(encoding="utf-8"))

    def test_healthy_workspace_passes(self):
        # the LoopsTestCase workspace is fully configured: every check PASSes,
        # doctor exits 0
        r = self._doctor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for check in ("python", "state", "config", "gates", "plugins",
                      "scope_check", "templates", "agents"):
            self.assertEqual(self._status_of(r.stdout, check), "PASS",
                             f"{check}: {r.stdout}")

    def test_agents_pass_requires_both_markers(self):
        # regression pin: the check was inverted — it WARNed precisely when the
        # markers existed. Both LOOPS:BEGIN and LOOPS:END must be present for PASS.
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "agents"), "PASS", r.stdout)
        detail = [ln for ln in r.stdout.splitlines() if "agents:" in ln][0]
        self.assertIn("LOOPS markers", detail)

    def test_agents_warn_when_file_missing(self):
        (self.target / "AGENTS.md").unlink()
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "agents"), "WARN", r.stdout)
        # a WARN is not a failure: doctor still exits 0 on an otherwise healthy workspace
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_agents_warn_when_end_marker_missing(self):
        agents = self.target / "AGENTS.md"
        text = agents.read_text(encoding="utf-8")
        self.assertIn("<!-- LOOPS:END -->", text)
        agents.write_text(text.replace("<!-- LOOPS:END -->", ""), encoding="utf-8")
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "agents"), "WARN", r.stdout)

    def test_enabled_blank_plugin_fails(self):
        cfg = self._read_config()
        cfg["plugins"] = [{"name": "visual_proof", "enabled": True, "cmd": ""}]
        self._write_config(cfg)
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "plugins"), "FAIL", r.stdout)
        self.assertIn("visual_proof", r.stdout)
        self.assertEqual(r.returncode, 1, "a FAIL check must exit 1")

    def test_no_enabled_plugins_passes(self):
        # setUp config has an empty plugins list
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "plugins"), "PASS", r.stdout)
        # a disabled plugin with a blank cmd is not a defect either
        cfg = self._read_config()
        cfg["plugins"] = [{"name": "visual_proof", "enabled": False, "cmd": ""}]
        self._write_config(cfg)
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "plugins"), "PASS", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_enabled_configured_plugin_passes(self):
        cfg = self._read_config()
        py = shlex.quote(sys.executable)
        cfg["plugins"] = [{"name": "visual_proof", "enabled": True,
                           "cmd": f"{py} .loops/plugins/web_visual.py"}]
        self._write_config(cfg)
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "plugins"), "PASS", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_blank_gate_fails(self):
        cfg = self._read_config()
        cfg["gates"][0]["cmd"] = ""
        self._write_config(cfg)
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "gates"), "FAIL", r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_doctor_allowed_in_worker_mode(self):
        r = self.run_cmd("doctor", env_extra={"LOOPS_MODE": "worker"})
        self.assertNotEqual(r.returncode, 3, "doctor is read-only and must run in worker mode")

    # --- project core health -------------------------------------------------------------

    def test_core_warns_when_not_defined(self):
        # A fresh install has no core: that is a WARN (the interview is next),
        # not a failure.
        self.assertFalse((self.target / ".loops" / "core.md").exists())
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "core"), "WARN", r.stdout)
        self.assertIn("not defined yet", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_core_passes_when_valid(self):
        self.write_valid_core()
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "core"), "PASS", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_core_fails_when_md_hand_edited(self):
        self.write_valid_core()
        core_md = self.target / ".loops" / "core.md"
        core_md.write_text(core_md.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "core"), "FAIL", r.stdout)
        self.assertIn("problem(s):", r.stdout)
        self.assertIn("differs from the deterministic render", r.stdout)
        self.assertEqual(r.returncode, 1, "a FAIL core check must exit 1")

    def test_core_fails_when_json_malformed(self):
        (self.target / ".loops" / "core.json").write_text("{ not json\n", encoding="utf-8")
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "core"), "FAIL", r.stdout)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
