"""`doctor` coverage gaps (Sessions 6-12).

`tests/test_guards.py::TestDoctor` already covers the healthy workspace, the
agents markers (both/one/absent), plugins (blank/enabled/disabled/configured),
blank gates, worker-mode tolerance and the core WARN/PASS/FAIL paths.

What it did not cover: the remaining checks' non-PASS paths (audit chain,
templates, style_guide, spec_hash, approvers, scope_check) and the seal check's
three verdicts. Those live here.
"""

import json
import re
import unittest

from tests.test_prumo_flow import PrumoTestCase, load_state, write_state


class DoctorCase(PrumoTestCase):

    @staticmethod
    def status_of(output, check):
        for ln in output.splitlines():
            m = re.match(r"^(PASS|WARN|FAIL)\s\s" + re.escape(check) + r":", ln)
            if m:
                return m.group(1)
        return None

    @staticmethod
    def line_of(output, check):
        for ln in output.splitlines():
            if re.match(r"^(PASS|WARN|FAIL)\s\s" + re.escape(check) + r":", ln):
                return ln
        return ""

    def doctor(self):
        return self.run_cmd("doctor")

    def config_path(self):
        return self.target / ".prumo" / "config.json"

    def read_config(self):
        return json.loads(self.config_path().read_text(encoding="utf-8"))

    def write_config(self, cfg):
        self.config_path().write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


class TestDoctorAuditChain(DoctorCase):

    def test_no_audit_log_passes(self):
        # `install` itself audits, so a fresh workspace has a chain already;
        # removing the file is the "nothing recorded yet" state.
        (self.target / ".prumo" / "audit.log").unlink()
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "audit"), "PASS", r.stdout)
        self.assertIn("no audit log yet", r.stdout)

    def test_empty_audit_log_passes(self):
        (self.target / ".prumo" / "audit.log").write_text("", encoding="utf-8")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "audit"), "PASS", r.stdout)
        self.assertIn("empty audit log", r.stdout)

    def test_legacy_unhashed_line_warns(self):
        (self.target / ".prumo" / "audit.log").write_text(
            "2026-01-01T00:00:00Z | TRANSITION | to=SCAN\n", encoding="utf-8")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "audit"), "WARN", r.stdout)
        self.assertIn("legacy entry", r.stdout)
        self.assertEqual(r.returncode, 0, "a legacy chain is a WARN, not a failure")

    def test_valid_chain_passes(self):
        self.fill_seed()
        self.must("next")
        self.must("seed")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "audit"), "PASS", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_tampered_chain_fails(self):
        self.fill_seed()
        self.must("next")
        self.must("seed")
        log = self.target / ".prumo" / "audit.log"
        text = log.read_text(encoding="utf-8")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        self.assertTrue(lines, "the seed transition must have written an audit line")
        # rewrite one line's content without re-chaining: the hash no longer matches
        self.assertRegex(lines[0], r"\| h=[0-9a-f]+$")
        lines[0] = lines[0].replace(" | INIT | ", " | INIT_FORGED | ", 1)
        self.assertIn("INIT_FORGED", lines[0], "test setup: the audit line shape changed")
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "audit"), "FAIL", r.stdout)
        self.assertEqual(r.returncode, 1, "an audit FAIL must exit 1")


class TestDoctorTemplates(DoctorCase):

    def test_missing_artifact_template_fails(self):
        tpl = self.target / ".prumo" / "templates" / "artifacts" / "03_intent.md"
        tpl.unlink()
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "templates"), "FAIL", r.stdout)
        self.assertIn("03_intent.md", r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_missing_bolt_template_fails(self):
        # two `templates:` lines are printed; the first is the artifact list,
        # so look for the FAIL specifically rather than the first match
        (self.target / ".prumo" / "templates" / "bolt_template.md").unlink()
        r = self.doctor()
        fails = [ln for ln in r.stdout.splitlines()
                 if ln.startswith("FAIL  templates:") and "bolt_template.md" in ln]
        self.assertTrue(fails, r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_missing_style_guide_warns_only(self):
        (self.target / ".prumo" / "templates" / "style_guide.md").unlink()
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "style_guide"), "WARN", r.stdout)
        self.assertEqual(r.returncode, 0,
                         "a WARN is not a failure: the harness still works")


class TestDoctorSpecHash(DoctorCase):

    def test_matching_digest_passes(self):
        self.goto_build()
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "spec_hash"), "PASS", r.stdout)

    def test_tampered_spec_fails(self):
        self.goto_build()
        spec = self.target / ".prumo" / "artifacts" / "04_spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\nsilent edit\n",
                        encoding="utf-8")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "spec_hash"), "FAIL", r.stdout)
        self.assertIn("digest mismatch", r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_missing_spec_file_fails(self):
        self.goto_build()
        (self.target / ".prumo" / "artifacts" / "04_spec.md").unlink()
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "spec_hash"), "FAIL", r.stdout)
        self.assertIn("not found", r.stdout)

    def test_no_frozen_spec_means_no_spec_hash_line(self):
        r = self.doctor()
        self.assertIsNone(self.status_of(r.stdout, "spec_hash"), r.stdout)


class TestDoctorApprovers(DoctorCase):

    def test_empty_allowlist_passes(self):
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "approvers"), "PASS", r.stdout)
        self.assertIn("no allowlist", r.stdout)

    def test_human_allowlist_passes(self):
        cfg = self.read_config()
        cfg["approvers"] = ["Ana", "Bruno"]
        self.write_config(cfg)
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "approvers"), "PASS", r.stdout)
        self.assertIn("2 approver(s)", r.stdout)

    def test_ai_looking_allowlist_fails(self):
        cfg = self.read_config()
        cfg["approvers"] = ["Ana", "Claude"]
        self.write_config(cfg)
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "approvers"), "FAIL", r.stdout)
        self.assertIn("Claude", r.stdout)
        self.assertEqual(r.returncode, 1)


class TestDoctorScopeCheck(DoctorCase):

    def test_no_git_fails_when_scope_check_is_on(self):
        cfg = self.read_config()
        self.assertTrue(cfg.get("scope_check"), "the default config enables scope_check")
        import shutil
        shutil.rmtree(self.target / ".git")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "scope_check"), "FAIL", r.stdout)
        self.assertIn("no git repo", r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_scope_check_off_skips_the_check(self):
        cfg = self.read_config()
        cfg["scope_check"] = False
        self.write_config(cfg)
        import shutil
        shutil.rmtree(self.target / ".git")
        r = self.doctor()
        self.assertIsNone(self.status_of(r.stdout, "scope_check"), r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class TestDoctorSeal(DoctorCase):

    def test_no_seal_passes(self):
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "seal"), "PASS", r.stdout)
        self.assertIn("no files sealed", r.stdout)

    def test_sealed_during_review_passes(self):
        self.goto_build()
        self.must_mutate("gate")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "REVIEW")
        self.assertTrue(state["sealed_files"])
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "seal"), "PASS", r.stdout)
        self.assertIn("sealed for blind review", r.stdout)

    def test_sealed_copy_missing_warns(self):
        self.goto_build()
        self.must_mutate("gate")
        sealed_dir = self.target / ".prumo" / ".sealed"
        (sealed_dir / "05_evidence.md").unlink()
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "seal"), "WARN", r.stdout)
        self.assertIn("sealed copy missing", r.stdout)

    def test_seal_that_outlived_its_review_warns(self):
        from tests.test_prumo_flow import write_state_polled
        self.goto_build()
        self.must_mutate("gate")
        state = load_state(self.target)
        state["stage"] = "BOLT_CHECK"
        write_state_polled(self.target, state)
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "seal"), "WARN", r.stdout)
        self.assertIn("still sealed in stage BOLT_CHECK", r.stdout)


class TestDoctorCoreDetail(DoctorCase):

    def test_core_fail_names_the_first_problem(self):
        self.write_valid_core()
        data = json.loads((self.target / ".prumo" / "core.json").read_text(encoding="utf-8"))
        data["about"] = ""
        (self.target / ".prumo" / "core.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8")
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "core"), "FAIL", r.stdout)
        self.assertIn("problem(s):", r.stdout)
        self.assertIn("about is empty", r.stdout)
        self.assertEqual(r.returncode, 1)

    def test_core_warn_does_not_fail_the_run(self):
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "core"), "WARN", r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class TestDoctorTotality(DoctorCase):

    def test_doctor_never_tracebacks_on_hostile_state(self):
        for blob in ("", "not json", "[]", "null", '{"stage": 42}',
                     '{"sealed_files": "nope"}', '{"sealed_files": [1, null]}'):
            with self.subTest(blob=blob):
                (self.target / ".prumo" / "state.json").write_text(blob, encoding="utf-8")
                r = self.run_cmd("doctor")
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn(r.returncode, (0, 1), r.stderr)

    def test_doctor_never_tracebacks_on_hostile_config(self):
        for blob in ("", "not json", "[]", '{"gates": "nope"}', '{"plugins": 7}'):
            with self.subTest(blob=blob):
                self.config_path().write_text(blob, encoding="utf-8")
                r = self.run_cmd("doctor")
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn(r.returncode, (0, 1), r.stderr)


class TestDoctorQuestionGate(DoctorCase):
    """doctor verifies the checkpoint question is a real gate: a question
    with only one answer is already responded, so a question that is not
    a real fork is a state-machine bug, not user error."""

    def test_fresh_workspace_question_is_a_real_gate(self):
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "question"), "PASS", r.stdout)
        self.assertIn("a real fork (2 options) at SEED", r.stdout)

    def test_defect_report_at_choose_scope_is_still_a_clean_gate(self):
        # A scan without parseable options is a defect report: one remedy,
        # honestly presented — not a fabricated choice.
        (self.target / ".prumo" / "artifacts" / "01_sinais.md").write_text(
            "# Signals\n\n## 4. Scope Candidates\n", encoding="utf-8")
        state = load_state(self.target)
        state["stage"] = "CHOOSE_SCOPE"
        write_state(self.target, state)
        r = self.doctor()
        self.assertEqual(self.status_of(r.stdout, "question"), "PASS", r.stdout)
        self.assertIn("a defect report with one remedy at CHOOSE_SCOPE", r.stdout)


if __name__ == "__main__":
    unittest.main()
