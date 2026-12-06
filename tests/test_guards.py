"""Guard tests: one test per safeguard, asserting exact exit codes."""

import json
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

from tests.test_loops_flow import LoopsTestCase, load_state, write_state


class TestGuards(LoopsTestCase):

    # --- artifact validation ---------------------------------------------

    def test_unchanged_from_template_blocks_advance(self):
        # SCAN advance without filling 01_sinais.md
        self.fill_seed()
        self.must("seed")
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unchanged from template", r.stderr)

    def test_stale_baseline_blocks_advance(self):
        # re-advance without changing the artifact since the stage was entered
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")  # SCAN -> CHOOSE_SCOPE
        self.must("choose", "--option", "A")
        # rewrite 02_prototype_log once and advance; then try advancing again
        # from a manually reset PROTOTYPE stage without new changes
        self.fill_prototype_log()
        self.must("advance")  # -> PROTO_CHECK
        # force back to PROTOTYPE with the same file contents as baseline
        st = load_state(self.target)
        st["stage"] = "PROTO_CHECK"
        write_state(self.target, st)
        # proto refine re-enters PROTOTYPE, recording current file as baseline
        self.must("proto", "--action", "refine", "--notes", "x")
        r = self.run_cmd("advance")  # nothing changed since re-entry
        self.assertEqual(r.returncode, 1)
        self.assertIn("unchanged since", r.stderr + r.stdout, r.stderr + r.stdout)

    # --- wrong-stage commands ---------------------------------------------

    def test_wrong_stage_commands(self):
        # fresh install is at SEED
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
        r = self.run_cmd("advance")  # SEED is not an advance stage
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid in stage", r.stderr)

    # --- choose validation --------------------------------------------------

    def test_bad_choose_option(self):
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        r = self.run_cmd("choose", "--option", "Z")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)
        r = self.run_cmd("choose", "--option", "!!")
        self.assertEqual(r.returncode, 1)

    # --- prototype file requirement ------------------------------------------

    def test_prototype_requires_files(self):
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        self.must("choose", "--option", "A")
        # fill the log but write NO files in the prototype sandbox
        text = self._seeded_template("02_prototype_log.md") + "\n" + self._marker() + "\n"
        self.write_artifact("02_prototype_log.md", text)
        sandbox = self.target / ".loops" / "prototypes" / "loop_01"
        if sandbox.exists():
            for p in list(sandbox.iterdir()):
                p.unlink()
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("prototype", r.stderr.lower())

    # --- review must be decided --------------------------------------------

    def test_review_pending_blocks_advance(self):
        self.goto_build()
        self.must("gate")
        # leave 06_review.md at STATUS: PENDING (template default)
        text = self._seeded_template("06_review.md") + "\n" + self._marker() + "\n"
        self.write_artifact("06_review.md", text)
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("PENDING", r.stderr)

    # --- close-loop when history exists -------------------------------------

    def test_close_loop_refuses_existing_history(self):
        hist = self.target / ".loops" / "history" / "loop_01"
        hist.mkdir(parents=True)
        st = load_state(self.target)
        st["stage"] = "CLOSE_LOOP"
        write_state(self.target, st)
        r = self.run_cmd("close-loop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already exists", r.stderr)

    # --- reset-breaker when not tripped -------------------------------------

    def test_reset_breaker_not_tripped(self):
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
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")
        self.commit_all("bolt1")
        self.must("next-bolt")
        self.fill_bolt(2)  # writes only src/feature/__init__.py
        self.must("advance")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 0, f"in-scope dir entry should pass: {r.stderr}")

    # --- git requirements ------------------------------------------------------

    def test_approve_spec_without_git_fails(self):
        # remove the .git dir: scope_check needs a repo with commits
        import shutil as sh
        sh.rmtree(self.target / ".git")
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must("advance")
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
        self.must("gate")
        evdir = self.target / ".loops" / "artifacts" / "evidence" / "bolt_01"
        self.assertTrue(evdir.exists(), "evidence attempt dir should exist")
        attempt = evdir / "attempt_01"
        self.assertTrue(attempt.exists(), f"attempt_01 missing; found {list(evdir.iterdir()) if evdir.exists() else 'nothing'}")
        logs = list(attempt.iterdir())
        self.assertTrue(logs, "at least one gate log file expected")
        # evidence links the log path
        ev = (self.target / ".loops" / "artifacts" / "05_evidence.md").read_text(encoding="utf-8")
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
        self.must("gate")  # must pass; plugin is disabled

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
        write_state(self.target, st)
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
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        spec = self.target / ".loops" / "artifacts" / "04_spec.md"
        text = spec.read_text(encoding="utf-8")
        text = text.replace("Core module initializes and exits with code `0`.",
                            "Core module is fast and initializes.")
        spec.write_text(text, encoding="utf-8")
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fast", r.stderr)

    def test_too_many_open_questions_blocks_scan(self):
        self.fill_seed()
        self.must("seed")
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
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Open Questions", r.stderr)

    def test_undated_metric_blocks_measure(self):
        # drive to MEASURE
        self.goto_build()
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")
        self.commit_all("bolt1")
        self.must("finish-build")
        self.fill_release()
        self.must("advance")
        self.must("confirm-deploy", "--tag", "v1")
        # fill 08 with an undated metric: replace NOT MEASURED with a bare figure
        text = self._seeded_template("08_medicoes.md")
        text = text.replace("`NOT MEASURED` *(or exact figure)*", "`42`", 1)
        text += "\n" + self._marker() + "\n"
        self.write_artifact("08_medicoes.md", text)
        self.fill_next_loop()
        r = self.run_cmd("advance")
        self.assertEqual(r.returncode, 1)
        self.assertIn("date", r.stderr.lower())

    # --- seed required fields ------------------------------------------------------------

    def test_seed_missing_fields_refused(self):
        # artifact differs from template (so the template guard passes) but the
        # required fields are still empty
        text = self._seeded_template("00_seed.md") + "\n" + self._marker() + "\n"
        self.write_artifact("00_seed.md", text)
        r = self.run_cmd("seed")
        self.assertEqual(r.returncode, 1)
        self.assertIn("required fields", r.stderr.lower())

    # --- rework routing --------------------------------------------------------------------

    def test_rework_routes_and_feedback_in_prompt(self):
        # SPEC_APPROVAL -> SPEC
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must("advance")  # SPEC -> SPEC_APPROVAL
        self.must("rework", "--feedback", "ACs too weak")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "SPEC")
        r = self.run_cmd("next")
        self.assertIn("ACs too weak", r.stdout)
        # feedback cleared after approve-spec path: rewrite spec, advance, approve
        self.fill_intent()
        self.fill_spec()
        self.must("advance")
        self.must("approve-spec")
        fb = self.target / ".loops" / "artifacts" / "human_feedback.md"
        self.assertFalse(fb.exists(), "feedback must be cleared on approve-spec")

    def test_rework_deploy_confirm_routes_to_publish(self):
        self.goto_build()
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")
        self.commit_all("b1")
        self.must("finish-build")
        self.fill_release()
        self.must("advance")  # -> DEPLOY_CONFIRM
        self.must("rework", "--feedback", "runbook misses rollback")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "PUBLISH")
        r = self.run_cmd("next")
        self.assertIn("runbook misses rollback", r.stdout)

    def test_rework_invalid_stage(self):
        r = self.run_cmd("rework", "--feedback", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid in stage", r.stderr)

    def test_rework_requires_feedback(self):
        st = load_state(self.target)
        st["stage"] = "SPEC_APPROVAL"
        write_state(self.target, st)
        r = self.run_cmd("rework", "--feedback", "   ")
        self.assertEqual(r.returncode, 1)
        self.assertIn("feedback", r.stderr.lower())


if __name__ == "__main__":
    unittest.main()
