"""Guidance <-> machine consistency for Session 13's payload contract.

The docs suite (`tests/test_docs.py`) already pins the README's command and
exit-code tables, the template cross-references, the frontmatter, and the
core-ring guidance (phase keys, the render command, `seed` gating).

This file pins the *directive payload* contract that AGENTS.md and SKILL.md
describe against what `next --json` actually emits:

- `question` accompanies WAIT_HUMAN and nothing else;
- a dispatch carries its escape hatch as `options`, never as `question`;
- the guard's spec-amend stages are the CLI's AMEND_SPEC_STAGES.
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

    def payload(self, stage, **state_over):
        state = dict(prumo_core.DEFAULT_STATE)
        state["stage"] = stage
        state.update(state_over)
        return prumo_core.build_next_json(self.ws, state, self.cfg, "")

    def test_worker_stages_never_carry_a_question(self):
        for stage in sorted(prumo_core.WORKER_STAGES):
            with self.subTest(stage=stage):
                payload = self.payload(stage)
                self.assertEqual(payload["directive"], "DISPATCH_WORKER")
                self.assertNotIn("question", payload)

    def test_wait_human_stages_carry_a_question(self):
        for stage in ("SEED", "CHOOSE_SCOPE", "PROTO_CHECK", "SPEC_APPROVAL",
                      "BOLT_CHECK", "DEPLOY_CONFIRM", "CLOSE_LOOP"):
            with self.subTest(stage=stage):
                payload = self.payload(stage)
                self.assertEqual(payload["directive"], "WAIT_HUMAN")
                self.assertIn("question", payload)

    def test_build_dispatch_options_use_the_wait_human_option_shape(self):
        payload = self.payload("BUILD")
        self.assertIn("options", payload)
        self.assertTrue(payload["options"], "BUILD offers the amend escape hatch")
        for opt in payload["options"]:
            self.assertEqual(set(opt), {"label", "recommended", "description", "command"})

    def test_options_are_absent_when_there_is_nothing_to_offer(self):
        for stage in ("SCAN", "PROTOTYPE", "SPEC", "REVIEW", "PUBLISH", "MEASURE"):
            with self.subTest(stage=stage):
                self.assertNotIn("options", self.payload(stage))

    def test_circuit_breaker_still_carries_its_question(self):
        payload = self.payload("BUILD", circuit_broken=True)
        self.assertEqual(payload["directive"], "CIRCUIT_BREAKER")
        self.assertIn("question", payload)
        self.assertNotIn("options", payload)


class TestGuidanceAgreesOnTheDispatchContract(unittest.TestCase):
    """AGENTS.md and SKILL.md must not tell an orchestrator to read a dispatch's
    `question` — a compliant one never sees it."""

    def guidance(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        return (agents, "AGENTS.md"), (skill, "SKILL.md")

    def test_dispatch_sections_do_not_reference_a_question(self):
        for text, name in self.guidance():
            # isolate the DISPATCH_WORKER prose: from its heading to the next
            # `###`/`- **` bullet that starts the following directive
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

    def test_machine_has_exactly_one_question_carrier(self):
        src = CORE_PY.read_text(encoding="utf-8")
        # every `out["question"]` assignment sits in a WAIT_HUMAN/CIRCUIT_BREAKER branch
        self.assertNotIn('out["question"] = q\n        return out\n\n    out["directive"] = "UNKNOWN"',
                         src)
        self.assertIn('out["directive"] = "DISPATCH_WORKER"', src)
        self.assertIn('out["options"] = opts', src)


class TestGuidanceAgreesOnTheSpecAmendStages(unittest.TestCase):
    """The guard and the CLI must agree on where amending a frozen spec is legal."""

    def test_guard_stages_equal_cli_stages(self):
        guard_path = (REPO_ROOT / "prumo" / "payload" / "core" / "hooks"
                      / "devin_guard.py")
        gspec = importlib.util.spec_from_file_location("guard_for_docs_contract", guard_path)
        guard = importlib.util.module_from_spec(gspec)
        gspec.loader.exec_module(guard)
        self.assertEqual(set(guard.SPEC_AMEND_STAGES), set(prumo_core.AMEND_SPEC_STAGES))

    def test_agents_template_states_the_freeze_rule_as_the_digest_check(self):
        """The mechanism table says the freeze is enforced by the digest check at
        gate time — the reason the hook does not need a blanket ban."""
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        line = next((ln for ln in agents.splitlines()
                     if ln.startswith("| Spec frozen after approval |")), "")
        self.assertTrue(line, "the mechanisms table lost the spec-freeze row")
        self.assertIn("SHA-256", line)
        self.assertIn("exit 2", line)


if __name__ == "__main__":
    unittest.main()
