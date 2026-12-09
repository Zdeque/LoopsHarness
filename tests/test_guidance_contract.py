"""Guidance ↔ machine consistency for the Prumo 2.0 directive contract.

The docs suite pins prose and templates. This suite pins the machine-readable
contract an orchestrator actually consumes: which stages carry `question`,
why BUILD carries `options` instead, what a blank GATE emits, and whether the
guidance still speaks the v2 vocabulary.
"""

import importlib.util
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"
TEMPLATES = REPO_ROOT / "prumo" / "payload" / "templates"

spec = importlib.util.spec_from_file_location("prumo_core_for_docs_contract", CORE_PY)
prumo_core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prumo_core)


def flat(text):
    return re.sub(r"\s+", " ", text)


class TestDirectivePayloadContract(unittest.TestCase):
    """`build_next_json` is the single source of the orchestrator's contract."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = prumo_core.Workspace(str(Path(self.tmp.name) / "repo" / ".prumo"))
        self.ws.workspace.mkdir(parents=True, exist_ok=True)
        self.ws.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.cfg = json.loads(json.dumps(prumo_core.DEFAULT_CONFIG))

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, stage, cfg=None, **state_over):
        state = dict(prumo_core.DEFAULT_STATE)
        state["stage"] = stage
        state.update(state_over)
        return prumo_core.build_next_json(self.ws, state, cfg or self.cfg, "")

    def configured_cfg(self):
        cfg = json.loads(json.dumps(self.cfg))
        cfg["gates"] = [{"name": "Lint", "cmd": "true"}]
        cfg["plugins"] = []
        return cfg

    def test_worker_stages_never_carry_a_question(self):
        for stage in sorted(prumo_core.WORKER_STAGES):
            with self.subTest(stage=stage):
                payload = self.payload(stage)
                self.assertEqual(payload["directive"], "DISPATCH_WORKER")
                self.assertNotIn("question", payload)

    def test_exactly_the_v2_wait_human_stages_carry_a_question(self):
        self.assertEqual(prumo_core.WAIT_HUMAN_STAGES, {"SEED", "SPEC_APPROVAL", "CHECK"})
        for stage in sorted(prumo_core.WAIT_HUMAN_STAGES):
            with self.subTest(stage=stage):
                payload = self.payload(stage)
                self.assertEqual(payload["directive"], "WAIT_HUMAN")
                self.assertIn("question", payload)

    def test_removed_v1_stages_are_not_question_carriers(self):
        for stage in sorted(prumo_core.REMOVED_STAGES):
            with self.subTest(stage=stage):
                payload = self.payload(stage)
                self.assertEqual(payload["directive"], "UNKNOWN")
                self.assertNotIn("question", payload)

    def test_build_dispatch_options_use_the_wait_human_option_shape(self):
        payload = self.payload("BUILD")
        self.assertIn("options", payload)
        self.assertNotIn("question", payload)
        self.assertEqual(len(payload["options"]), 1)
        for opt in payload["options"]:
            self.assertEqual(set(opt), {"label", "recommended", "description", "command"})
        self.assertEqual(payload["options"][0]["label"], "Amend the spec")
        self.assertIn("amend-spec --reason", payload["options"][0]["command"])

    def test_options_are_absent_when_there_is_nothing_to_offer(self):
        for stage in ("SPEC", "REVIEW"):
            with self.subTest(stage=stage):
                self.assertNotIn("options", self.payload(stage))
        self.assertNotIn("options", self.payload("DONE"))
        self.assertNotIn("options", self.payload("GATE", cfg=self.configured_cfg()))

    def test_configured_gate_is_run_local_and_blank_gate_is_wait_human(self):
        configured = self.payload("GATE", cfg=self.configured_cfg())
        self.assertEqual(configured["directive"], "RUN_LOCAL")
        self.assertIn("gate", configured["command"])
        self.assertNotIn("question", configured)

        blank = self.payload("GATE")
        self.assertEqual(blank["directive"], "WAIT_HUMAN")
        self.assertIn("question", blank)
        self.assertIn("unconfigured_gates", blank)
        self.assertEqual(
            prumo_core._check_question_gate(blank["question"], purpose_required=True), [],
        )

    def test_every_payload_carries_the_dashboard_hint(self):
        for stage in ("SEED", "SPEC", "SPEC_APPROVAL", "BUILD", "REVIEW", "CHECK", "DONE"):
            with self.subTest(stage=stage):
                payload = self.payload(stage)
                self.assertIn("dashboard", payload)
                self.assertTrue(payload["dashboard"].endswith("prumo.py dashboard"))
        breaker = self.payload("CHECK", circuit_broken=True)
        self.assertIn("dashboard", breaker)
        gate = self.payload("GATE", cfg=self.configured_cfg())
        self.assertIn("dashboard", gate)

    def test_circuit_breaker_still_carries_its_question(self):
        payload = self.payload("BUILD", circuit_broken=True)
        self.assertEqual(payload["directive"], "CIRCUIT_BREAKER")
        self.assertIn("question", payload)
        self.assertNotIn("options", payload)


class TestGuidanceAgreesOnTheDispatchContract(unittest.TestCase):
    """AGENTS.md and SKILL.md must preserve the question/options separation."""

    def guidance(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        return (agents, "AGENTS.md"), (skill, "SKILL.md")

    def test_dispatch_sections_do_not_reference_a_question(self):
        for text, name in self.guidance():
            m = re.search(r"DISPATCH_WORKER(.{0,1200}?)(?:RUN_LOCAL|CIRCUIT_BREAKER)",
                          text, re.S)
            self.assertIsNotNone(m, f"{name} has no DISPATCH_WORKER section")
            body = m.group(1)
            self.assertNotIn("question", body.lower(),
                             f"{name}'s DISPATCH_WORKER prose mentions a question")

    def test_wait_human_sections_describe_the_question(self):
        for text, name in self.guidance():
            self.assertIn("question", flat(text),
                          f"{name} never tells the orchestrator to read `question`")

    def test_guidance_names_exactly_the_v2_worker_profiles(self):
        for text, name in self.guidance():
            if name == "SKILL.md":
                for profile in ("prumo-specifier", "prumo-builder", "prumo-reviewer"):
                    self.assertIn(profile, text, f"{name} does not name {profile}")
            else:
                self.assertIn("prumo-<role>", text)
                for role in ("specifier", "builder", "reviewer"):
                    self.assertIn(role, text, f"{name} does not name the {role} role")
            for removed in ("prumo-scanner", "prumo-prototyper", "prumo-publisher", "prumo-analyst"):
                self.assertNotIn(removed, text, f"{name} still names removed profile {removed}")

    def test_guidance_contains_no_v1_machine_vocabulary(self):
        removed = (
            "01_sinais.md", "02_prototype_log.md", "03_intent.md", "04_spec.md",
            "05_evidence.md", "06_review.md", "07_release.md", "08_medicoes.md",
            "09_next_loop.md", "CHOOSE_SCOPE", "PROTO_CHECK", "BOLT_CHECK",
            "DEPLOY_CONFIRM", "CLOSE_LOOP`", "stage 3/16", "choose --option",
            "proto --action", "finish-build", "confirm-deploy",
        )
        for text, name in self.guidance():
            for token in removed:
                with self.subTest(document=name, token=token):
                    self.assertNotIn(token, text, f"{name} still references {token}")

    def test_guidance_teaches_the_eight_stage_shape_and_check_vocabulary(self):
        for text, name in self.guidance():
            compact = flat(text)
            self.assertIn("SEED", compact)
            self.assertIn("SPEC_APPROVAL", compact)
            self.assertIn("CHECK", compact)
            self.assertIn("stage 7/8", compact)
            for command in ("next-bolt", "close-loop", "drop", "amend-spec"):
                self.assertIn(command, text, f"{name} does not teach `{command}`")


class TestGuidanceAgreesOnTheSpecAmendStages(unittest.TestCase):
    """The guard and the CLI must agree on where amending a frozen spec is legal."""

    def test_guard_stages_equal_cli_stages(self):
        guard_path = (REPO_ROOT / "prumo" / "payload" / "core" / "hooks"
                      / "devin_guard.py")
        gspec = importlib.util.spec_from_file_location("guard_for_docs_contract", guard_path)
        guard = importlib.util.module_from_spec(gspec)
        gspec.loader.exec_module(guard)
        self.assertEqual(set(guard.SPEC_AMEND_STAGES), set(prumo_core.AMEND_SPEC_STAGES))
        self.assertEqual(prumo_core.AMEND_SPEC_STAGES, {"BUILD", "CHECK", "GATE"})

    def test_agents_template_states_the_freeze_rule_as_the_digest_check(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        line = next((ln for ln in agents.splitlines()
                     if ln.startswith("| Spec frozen after approval |")), "")
        self.assertTrue(line, "the mechanisms table lost the spec-freeze row")
        self.assertIn("SHA-256", line)
        self.assertIn("exit 2", line)
        self.assertIn("01_spec.md", agents)


if __name__ == "__main__":
    unittest.main()
