"""Hard guards in the v2 machine: artifacts, scopes, digests, humans, workers."""

import json
import re
import shlex
import sys
import unittest

from tests.test_prumo_flow import PrumoTestCase, load_state, write_state, write_state_polled


class TestGuards(PrumoTestCase):
    def test_advance_refuses_unchanged_or_missing_artifacts(self):
        self.fill_seed()
        self.must_mutate("seed")
        r = self.run_cmd("advance")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("artifact unchanged from template: 01_spec.md", r.stderr)
        p = self.target / ".prumo" / "artifacts" / "01_spec.md"
        p.unlink()
        r = self.run_cmd("advance")
        self.assertIn("artifact", r.stderr)
        self.assertIn("missing", r.stderr)

    def test_enter_stage_baselines_the_template_so_only_real_work_counts(self):
        self.fill_seed()
        self.must_mutate("seed")
        text = (self.target / ".prumo" / "artifacts" / "01_spec.md").read_text(encoding="utf-8")
        r = self.run_cmd("advance")
        self.assertIn("artifact unchanged from template", r.stderr)
        self.write_artifact("01_spec.md", text + "\n<!-- real work -->\n")
        # Substantive filler passes the unchanged-artifact guard but must still
        # fail the v2 contract lint; template placeholder sections are rejected.
        r = self.run_cmd("advance")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("unchanged from template", r.stderr)
        self.assertIn("template placeholder", r.stderr)

    def test_wrong_stage_refusal_is_exact(self):
        self.fill_seed()
        self.must_mutate("seed")
        r = self.run_cmd("approve-spec")
        self.assertEqual(r.returncode, 1)
        self.assertIn("command 'approve-spec' is invalid in stage SPEC. Expected stage(s): SPEC_APPROVAL", r.stderr)

    def test_unconfigured_gate_exits_4_without_mutating_or_consuming_retries(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["gates"] = [{"name": "Lint", "cmd": ""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        before = load_state(self.target)
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("gates not configured", r.stderr)
        self.assertIn("no command", r.stderr)
        after = load_state(self.target)
        self.assertEqual((after["stage"], after["retries"]), ("GATE", 0))
        self.assertEqual(after["state_version"], before["state_version"])

    def test_scope_failure_rejects_out_of_scope_files_and_reports_paths(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["scope_check"] = True
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        (self.target / "README.md").write_text("out of scope\n", encoding="utf-8")
        self.commit_all("out of scope")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("BOLT_SCOPE", (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))
        self.assertIn("README.md", (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))
        state = load_state(self.target)
        self.assertEqual((state["stage"], state["retries"]), ("BUILD", 1))
        self.assertIn("out-of-scope files", (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))

    def test_digest_line_only_edit_is_not_tamper_but_body_edit_is(self):
        self.goto_build()
        spec = self.target / ".prumo" / "artifacts" / "01_spec.md"
        original = spec.read_text(encoding="utf-8")
        masked = re.sub(r"(Spec SHA-256 Digest:\s*)`[0-9a-f]{64}`", r"\1`" + "0" * 64 + "`", original)
        spec.write_text(masked, encoding="utf-8")
        self.must_mutate("gate")
        self.assertEqual(load_state(self.target)["stage"], "REVIEW")
        # rewind to gate and tamper with the body: the digest guard fires first
        state = load_state(self.target)
        state["stage"] = "GATE"
        write_state_polled(self.target, state)
        spec.write_text(original + "\nbody tamper\n", encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 2)
        self.assertIn("SPEC_TAMPER", r.stderr + r.stdout)

    def test_spec_lint_rejects_subjective_acceptance_language(self):
        self.fill_seed()
        self.must_mutate("seed")
        spec = self.spec_text(planned=1).replace(
            "Core module initializes and exits with code `0`.",
            "Core module is robust and user friendly.")
        self.write_artifact("01_spec.md", spec + "\n<!-- edited -->\n")
        r = self.run_cmd("advance")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("subjective", r.stderr.lower())

    def test_missing_or_machine_looking_approver_is_rejected(self):
        self.fill_seed()
        for env in ({"PRUMO_APPROVER": ""}, {"PRUMO_APPROVER": "devin"}):
            r = self.run_cmd("seed", env_extra=env)
            self.assertEqual(r.returncode, 5, env)
            self.assertIn("approval rejected:", r.stderr)

    def test_worker_mode_blocks_mutation_but_not_read_only_commands(self):
        for args in (("seed",), ("advance",), ("next",), ("core", "--render-md")):
            r = self.run_cmd(*args, env_extra={"PRUMO_MODE": "worker"})
            self.assertEqual(r.returncode, 3, args)
        self.write_valid_core()
        for args in (("status",), ("doctor",), ("core", "--check")):
            r = self.run_cmd(*args, env_extra={"PRUMO_MODE": "worker"})
            self.assertEqual(r.returncode, 0, args)

    def test_removed_v1_commands_are_parser_unknown_not_wrong_stage(self):
        for cmd in ("choose", "proto", "finish-build", "confirm-deploy"):
            r = self.run_cmd(cmd)
            self.assertEqual(r.returncode, 2, cmd)
            self.assertIn("invalid choice", r.stderr, cmd)

    def test_removed_stage_in_state_fails_without_migration(self):
        state = load_state(self.target)
        state["stage"] = "SCAN"
        write_state(self.target, state)
        r = self.run_cmd("status")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("removed", r.stderr.lower())
        self.assertIn("no migration path", r.stderr)

    def test_valid_non_object_state_fails_without_traceback(self):
        for blob in ("[]", "null", "\"text\""):
            with self.subTest(blob=blob):
                (self.target / ".prumo" / "state.json").write_text(blob, encoding="utf-8")
                r = self.run_cmd("status")
                self.assertEqual(r.returncode, 1)
                self.assertIn("top-level value must be an object", r.stderr)
                self.assertNotIn("Traceback", r.stderr)

    def test_commands_fail_without_tracebacks(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.write_valid_core()
        (self.target / ".prumo" / "core.json").write_text("{ bad json\n", encoding="utf-8")
        for args in (("advance",), ("approve-spec",), ("amend-spec", "--reason", "x"), ("doctor",)):
            r = self.run_cmd(*args)
            if r.returncode:
                self.assertNotIn("Traceback", r.stderr, args)

    def test_audit_trail_records_human_decisions_and_transitions(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_spec(planned=1)
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.must_mutate("close-loop")
        audit = (self.target / ".prumo" / "audit.log").read_text(encoding="utf-8")
        for event in ("TRANSITION", "SPEC_HASH", "GATE", "SEAL", "event=seed", "event=approve-spec", "event=close-loop"):
            self.assertIn(event, audit)
        self.assertIn("Test Human", audit)


class TestDoctor(PrumoTestCase):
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
        cfg_path = self.target / ".prumo" / "config.json"
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    def _read_config(self):
        cfg_path = self.target / ".prumo" / "config.json"
        return json.loads(cfg_path.read_text(encoding="utf-8"))

    def test_healthy_workspace_passes(self):
        # the PrumoTestCase workspace is fully configured: every check PASSes,
        # doctor exits 0
        r = self._doctor()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for check in ("python", "state", "config", "gates", "plugins",
                      "scope_check", "templates", "agents"):
            self.assertEqual(self._status_of(r.stdout, check), "PASS",
                             f"{check}: {r.stdout}")

    def test_agents_pass_requires_both_markers(self):
        # regression pin: the check was inverted — it WARNed precisely when the
        # markers existed. Both PRUMO:BEGIN and PRUMO:END must be present for PASS.
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "agents"), "PASS", r.stdout)
        detail = [ln for ln in r.stdout.splitlines() if "agents:" in ln][0]
        self.assertIn("Prumo markers", detail)

    def test_agents_warn_when_file_missing(self):
        (self.target / "AGENTS.md").unlink()
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "agents"), "WARN", r.stdout)
        # a WARN is not a failure: doctor still exits 0 on an otherwise healthy workspace
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_agents_warn_when_end_marker_missing(self):
        agents = self.target / "AGENTS.md"
        text = agents.read_text(encoding="utf-8")
        self.assertIn("<!-- PRUMO:END -->", text)
        agents.write_text(text.replace("<!-- PRUMO:END -->", ""), encoding="utf-8")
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
                           "cmd": f"{py} .prumo/plugins/web_visual.py"}]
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
        r = self.run_cmd("doctor", env_extra={"PRUMO_MODE": "worker"})
        self.assertNotEqual(r.returncode, 3, "doctor is read-only and must run in worker mode")

    # --- project core health -------------------------------------------------------------

    def test_core_warns_when_not_defined(self):
        # A fresh install has no core: that is a WARN (the interview is next),
        # not a failure.
        self.assertFalse((self.target / ".prumo" / "core.md").exists())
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
        core_md = self.target / ".prumo" / "core.md"
        core_md.write_text(core_md.read_text(encoding="utf-8") + "\nhand edit\n", encoding="utf-8")
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "core"), "FAIL", r.stdout)
        self.assertIn("problem(s):", r.stdout)
        self.assertIn("differs from the deterministic render", r.stdout)
        self.assertEqual(r.returncode, 1, "a FAIL core check must exit 1")

    def test_core_fails_when_json_malformed(self):
        (self.target / ".prumo" / "core.json").write_text("{ not json\n", encoding="utf-8")
        r = self._doctor()
        self.assertEqual(self._status_of(r.stdout, "core"), "FAIL", r.stdout)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
