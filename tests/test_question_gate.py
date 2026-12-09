"""The real-gate invariant for the Prumo 2.0 checkpoint questions.

A question with only one answer is already responded, so the machine never
asks it as a choice. The v2 checkpoints are SEED, SPEC_APPROVAL and CHECK;
GATE can also ask a configuration question when a command is blank. BUILD's
single amend escape hatch is dispatch metadata, not a question, and is tested
here precisely so the two channels cannot drift back together.
"""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"

spec = importlib.util.spec_from_file_location("prumo_core_for_question_gate", CORE_PY)
prumo_core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prumo_core)

SEED = """# Loop Seed

## 1. The Core — and How This Loop Serves It

- **How this loop serves the core:** it proves the core idea with the smallest possible tool

## 2. This Loop's Problem or Opportunity

- **Core Problem / Goal:** print a greeting from a CLI

## 3. Target Audience & Usage Context

- **Primary User:** a command-line user

## 4. References — With the Why

- **Reference 1:** docs/example.md — *why:* tells the specifier which constraints matter

## 7. Loop Success Signal

- **Observable Outcome:** `hello` prints and its test passes
"""

CORE_JSON = {
    "project": "Demo",
    "written_at": "2026-01-01",
    "approved_by": "Ana Silva",
    "last_revised": "2026-01-01",
    "about": "a command-line tool that prints a greeting",
    "solves": "a need to prove the loop",
    "innermost_core": "one command and a test that proves it",
    "inspirations": [
        {"name": "Unix cat", "what": "a tiny tool", "why": "small tools can be complete",
         "take": "one job", "leave": "the man page"},
    ],
    "anti_inspirations": [
        {"refuses": "a framework", "because": "the core is one command"},
    ],
}

SPEC = """# Technical Specification — Frozen Build Contract

## 1. Objective, Repo Baseline & Success Signal

- **Objective:** A single command prints a greeting and exits zero.

## 4. Bolt Execution Plan

### `Bolt 01`: `Foundation`
- **Objective:** Build the command.

### `Bolt 02`: `Polish`
- **Objective:** Cover edge cases.
"""

WAIT_HUMAN_STAGES = ("SEED", "SPEC_APPROVAL", "CHECK")


class QuestionGateCase(unittest.TestCase):
    """One minimal v2 workspace with a valid core, seed and frozen contract."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "repo"
        self.ws = prumo_core.Workspace(str(root / ".prumo"))
        self.ws.workspace.mkdir(parents=True)
        self.ws.artifacts_dir.mkdir(parents=True)
        self.write_core()
        self.write("00_seed.md", SEED)
        self.write("01_spec.md", SPEC)
        self.cfg = json.loads(json.dumps(prumo_core.DEFAULT_CONFIG))
        self.state = dict(prumo_core.DEFAULT_STATE)
        self.state["loop"] = 1
        self.freeze_spec()

    def tearDown(self):
        self.tmp.cleanup()

    def write_core(self):
        self.ws.core_json_path.write_text(
            json.dumps(CORE_JSON, indent=2) + "\n", encoding="utf-8")
        self.ws.core_md_path.write_text(
            prumo_core.render_core_md(CORE_JSON), encoding="utf-8")

    def write(self, rel, text):
        p = self.ws.artifacts_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def freeze_spec(self):
        text = (self.ws.artifacts_dir / "01_spec.md").read_text(encoding="utf-8")
        self.state["spec_hash"] = prumo_core.spec_digest_text(text)

    def question_at(self, stage, **state_over):
        self.state["stage"] = stage
        self.state.update(state_over)
        q, _artifacts = prumo_core.compute_question(self.ws, self.state, self.cfg)
        return q

    def assert_real_gate(self, q, msg):
        self.assertEqual(
            prumo_core._check_question_gate(q, purpose_required=True), [],
            f"{msg}: not a real gate: {q}",
        )


class TestEveryQuestionIsARealGate(QuestionGateCase):

    def test_every_wait_human_stage_passes_the_gate(self):
        for stage in WAIT_HUMAN_STAGES:
            with self.subTest(stage=stage):
                self.assert_real_gate(self.question_at(stage), stage)

    def test_every_question_names_its_purpose(self):
        for stage in WAIT_HUMAN_STAGES:
            with self.subTest(stage=stage):
                q = self.question_at(stage)
                self.assertTrue(
                    (q.get("purpose") or "").strip(),
                    f"{stage}: the question does not say what it serves",
                )

    def test_breaker_question_is_a_real_gate(self):
        self.state["circuit_broken"] = True
        q = prumo_core._breaker_question(self.ws, self.state)
        self.assert_real_gate(q, "circuit breaker")

    def test_core_interview_question_is_a_real_gate(self):
        self.ws.core_json_path.unlink()
        self.ws.core_md_path.unlink()
        q = self.question_at("SEED")
        self.assertEqual(q["phase"], "CORE_INTERVIEW")
        self.assertTrue(q["missing_core_fields"])
        self.assert_real_gate(q, "CORE_INTERVIEW")

    def test_unconfigured_gate_question_is_a_real_gate(self):
        self.state["stage"] = "GATE"
        payload = prumo_core.build_next_json(self.ws, self.state, self.cfg, "msg")
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        self.assertIn("unconfigured_gates", payload["question"])
        self.assert_real_gate(payload["question"], "unconfigured GATE")


class TestQuestionsCarrySubstance(QuestionGateCase):
    """Stake-first texts: the question names what the answer decides."""

    def test_seed_interview_names_the_goal_and_core_link(self):
        q = self.question_at("SEED")
        self.assertEqual(q["phase"], "SEED_INTERVIEW")
        self.assertIn("print a greeting from a CLI", q["text"])
        self.assertIn("run 01 cuts toward: print a greeting from a CLI", q["purpose"])
        self.assertIn("it serves the core: it proves the core idea", q["purpose"])
        ready = next(o for o in q["options"] if "00_seed.md is ready" in o["label"])
        self.assertTrue(ready["recommended"])
        self.assertIn("seed --approved-by", ready["command"])

    def test_spec_approval_names_the_frozen_stake(self):
        q = self.question_at("SPEC_APPROVAL")
        self.assertIn("freezes the build contract for: A single command prints", q["text"])
        approve = next(o for o in q["options"] if o["recommended"])
        self.assertIn("approve-spec --approved-by", approve["command"])
        rework = next(o for o in q["options"] if "Send back" in o["label"])
        self.assertIn("rework --feedback", rework["command"])

    def test_check_mid_plan_names_what_remains(self):
        q = self.question_at("CHECK", bolt=1)
        self.assertIn("Build pass 01 passed gate and review", q["text"])
        self.assertIn("1 planned build pass(es) remain", q["text"])
        self.assertEqual(len(q["options"]), 4)
        rec = next(o for o in q["options"] if o["recommended"])
        self.assertEqual(rec["label"], "Next build pass")
        self.assertIn("next-bolt --approved-by", rec["command"])
        self.assertIn("Move to planned build pass 02", rec["description"])
        commands = [o["command"] for o in q["options"]]
        self.assertTrue(any("steer --feedback" in c for c in commands))
        self.assertTrue(any("amend-spec --reason" in c for c in commands))
        self.assertTrue(any("drop --next --reason" in c for c in commands))

    def test_check_final_bolt_names_completion(self):
        q = self.question_at("CHECK", bolt=2)
        self.assertIn("the planned build contract is complete", q["text"])
        self.assertEqual(len(q["options"]), 4)
        rec = next(o for o in q["options"] if o["recommended"])
        self.assertEqual(rec["label"], "Close and start the next run")
        self.assertIn("close-loop --next --approved-by", rec["command"])
        labels = [o["label"] for o in q["options"]]
        self.assertIn("Close and stop", labels)
        self.assertIn("Steer with feedback", labels)
        self.assertIn("Drop and start the next run", labels)
        self.assertNotIn("Amend the spec", labels)

    def test_broken_frozen_contract_is_a_defect_report_not_a_fake_choice(self):
        spec_path = self.ws.artifacts_dir / "01_spec.md"
        spec_path.write_text(SPEC + "\nsilent edit\n", encoding="utf-8")
        q = self.question_at("CHECK", bolt=1)
        self.assertIn("defect", q)
        self.assertIn("digest mismatch", q["defect"])
        self.assertEqual(len(q["options"]), 1)
        remedy = q["options"][0]
        self.assertTrue(remedy["recommended"])
        self.assertIn("amend-spec --reason", remedy["command"])
        self.assert_real_gate(q, "CHECK defect")


class TestNoFakeQuestions(QuestionGateCase):
    """The invariant itself rejects one-answer or incoherent checkpoints."""

    def test_the_invariant_catches_fake_questions(self):
        one_answer = {"text": "Proceed?", "options": [
            {"label": "Yes", "recommended": True, "description": "go", "command": "x"}]}
        self.assertTrue(prumo_core._check_question_gate(one_answer))
        no_rec = {"text": "Proceed?", "options": [
            {"label": "A", "recommended": False, "description": "a", "command": "x"},
            {"label": "B", "recommended": False, "description": "b", "command": "y"}]}
        self.assertTrue(prumo_core._check_question_gate(no_rec))
        two_rec = {"text": "Proceed?", "options": [
            {"label": "A", "recommended": True, "description": "a", "command": "x"},
            {"label": "B", "recommended": True, "description": "b", "command": "y"}]}
        self.assertTrue(prumo_core._check_question_gate(two_rec))
        no_desc = {"text": "Proceed?", "options": [
            {"label": "A", "recommended": True, "description": "", "command": "x"},
            {"label": "B", "recommended": False, "description": "b", "command": "y"}]}
        self.assertTrue(prumo_core._check_question_gate(no_desc))
        dup = {"text": "Proceed?", "options": [
            {"label": "A", "recommended": True, "description": "same", "command": "x"},
            {"label": "B", "recommended": False, "description": "same", "command": "x"}]}
        self.assertTrue(prumo_core._check_question_gate(dup))
        empty_text = {"text": "", "options": [
            {"label": "A", "recommended": True, "description": "a", "command": "x"},
            {"label": "B", "recommended": False, "description": "b", "command": "y"}]}
        self.assertTrue(prumo_core._check_question_gate(empty_text))

    def test_more_than_four_options_is_rejected(self):
        q = {"text": "Pick", "options": [
            {"label": chr(65 + i), "recommended": i == 0,
             "description": f"option {i}", "command": f"cmd{i}"}
            for i in range(5)
        ]}
        violations = prumo_core._check_question_gate(q)
        self.assertTrue(any("at most 4" in v for v in violations), violations)

    def test_a_defect_with_two_options_is_rejected(self):
        bad = {"text": "t", "defect": "d", "options": [
            {"label": "A", "recommended": True, "description": "a", "command": "x"},
            {"label": "B", "recommended": False, "description": "b", "command": "y"}]}
        self.assertTrue(prumo_core._check_question_gate(bad))

    def test_a_purposeless_question_is_rejected_when_the_core_is_valid(self):
        q = {"text": "Proceed?", "options": [
            {"label": "A", "recommended": True, "description": "a", "command": "x"},
            {"label": "B", "recommended": False, "description": "b", "command": "y"}]}
        self.assertEqual(prumo_core._check_question_gate(q), [])
        self.assertEqual(
            prumo_core._check_question_gate(q, purpose_required=True),
            ["no purpose: the question does not say what it serves"],
        )


class TestPayloadCarriesContext(QuestionGateCase):

    def test_next_json_carries_v2_context(self):
        self.state["stage"] = "CHECK"
        payload = prumo_core.build_next_json(self.ws, self.state, self.cfg, "msg")
        ctx = payload["context"]
        self.assertEqual(ctx["stage"], "CHECK")
        self.assertEqual(ctx["stage_index"], 7)
        self.assertEqual(ctx["stage_total"], 8)
        self.assertEqual(ctx["loop"], 1)
        self.assertEqual(ctx["bolt"], 1)
        self.assertEqual(ctx["planned_bolts"], 2)
        self.assertFalse(ctx["circuit_broken"])
        self.assertIn("max_retries", ctx)
        self.assertIsInstance(ctx["recent_events"], list)
        self.assertIn("Check (stage 7/8)", ctx["context_line"])

    def test_the_payload_question_is_the_same_real_gate(self):
        for stage in WAIT_HUMAN_STAGES:
            with self.subTest(stage=stage):
                self.state["stage"] = stage
                payload = prumo_core.build_next_json(self.ws, self.state, self.cfg, "m")
                self.assertEqual(payload["directive"], "WAIT_HUMAN")
                self.assert_real_gate(payload["question"], f"{stage} payload")

    def test_build_dispatch_options_are_not_a_question(self):
        self.state["stage"] = "BUILD"
        payload = prumo_core.build_next_json(self.ws, self.state, self.cfg, "m")
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertNotIn("question", payload)
        self.assertIn("options", payload)
        self.assertEqual(len(payload["options"]), 1)
        self.assertEqual(payload["options"][0]["label"], "Amend the spec")
        self.assertFalse(payload["options"][0]["recommended"])

    def test_configured_gate_is_run_local_without_a_question(self):
        self.cfg["gates"] = [{"name": "Lint", "cmd": "true"}]
        self.cfg["plugins"] = []
        self.state["stage"] = "GATE"
        payload = prumo_core.build_next_json(self.ws, self.state, self.cfg, "m")
        self.assertEqual(payload["directive"], "RUN_LOCAL")
        self.assertNotIn("question", payload)
        self.assertNotIn("options", payload)


if __name__ == "__main__":
    unittest.main()
