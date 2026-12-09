"""Focused CHECK-stage lifecycle questions and close-loop contract tests."""

import json
import unittest

from tests.test_prumo_flow import PrumoTestCase, load_state


class TestCheckQuestion(PrumoTestCase):
    def payload(self):
        return json.loads(self.must("next", "--json").stdout)

    def test_nonfinal_check_offers_next_bolt_but_no_close(self):
        self.goto_check(planned=2)
        payload = self.payload()
        self.assertEqual(payload["stage"], "CHECK")
        q = payload["question"]
        self.assertIn("1 planned build pass(es) remain", q["text"])
        self.assertEqual(
            [o["label"] for o in q["options"]],
            ["Next build pass", "Steer with feedback", "Amend the spec", "Drop and start the next run"],
        )
        self.assertTrue(q["options"][0]["recommended"])
        commands = [o["command"] for o in q["options"]]
        self.assertTrue(any("next-bolt" in c for c in commands))
        self.assertFalse(any("close-loop" in c for c in commands))

    def test_final_check_recommends_close_next(self):
        self.goto_check(planned=1)
        q = self.payload()["question"]
        self.assertIn("planned build contract is complete", q["text"])
        self.assertEqual(
            [o["label"] for o in q["options"]],
            ["Close and start the next run", "Close and stop", "Steer with feedback", "Drop and start the next run"],
        )
        self.assertIn("close-loop --next", q["options"][0]["command"])

    def test_broken_frozen_contract_reduces_check_to_repair(self):
        self.goto_check(planned=1)
        spec = self.target / ".prumo" / "artifacts" / "01_spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\nbody tamper\n", encoding="utf-8")
        q = self.payload()["question"]
        self.assertIn("digest mismatch", q["defect"])
        self.assertEqual(len(q["options"]), 1)
        self.assertEqual(q["options"][0]["label"], "Repair the frozen contract")
        r = self.run_cmd("close-loop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("digest mismatch", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "CHECK")


class TestCloseLoopLifecycle(PrumoTestCase):
    def test_close_loop_refuses_before_the_final_planned_bolt_and_writes_nothing(self):
        state = self.goto_check(planned=2)
        before_hash = state["spec_hash"]
        before_bolt = (self.target / ".prumo" / "artifacts" / "bolts" / "bolt_01.md").read_text(encoding="utf-8")
        r = self.run_cmd("close-loop")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("1 planned build pass(es) remain", r.stderr)
        self.assertIn("use next-bolt, steer, or amend-spec", r.stderr)
        after = load_state(self.target)
        self.assertEqual((after["stage"], after["spec_hash"]), ("CHECK", before_hash))
        self.assertFalse((self.target / ".prumo" / "history" / "loop_01").exists())
        self.assertEqual(
            (self.target / ".prumo" / "artifacts" / "bolts" / "bolt_01.md").read_text(encoding="utf-8"),
            before_bolt,
        )

    def test_close_loop_default_archives_contract_and_records_human_decision(self):
        self.goto_check(planned=1)
        self.must_mutate("close-loop", "--notes", "accepted as the foundation slice", "--approved-by", "Ana")
        self.assertEqual(load_state(self.target)["stage"], "DONE")
        hist = self.target / ".prumo" / "history" / "loop_01"
        self.assertTrue(hist.exists())
        for rel in ("00_seed.md", "01_spec.md", "02_evidence.md", "03_review.md", "core.md", "core.json", "state.json"):
            self.assertTrue((hist / rel).exists(), rel)
        bolt = (hist / "bolts" / "bolt_01.md").read_text(encoding="utf-8")
        self.assertIn("`CLOSE_LOOP`", bolt)
        self.assertIn("accepted as the foundation slice", bolt)
        self.assertIn("`Ana`", bolt)
        archived = json.loads((hist / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(archived["status"], "CLOSED")
        self.assertEqual(archived["archive_event"], "close-loop")
        self.assertEqual(archived["planned_bolts"], 1)
        self.assertEqual(archived["archived_by"], "Ana")

    def test_close_loop_next_reseeds_without_carrying_loop_state(self):
        self.goto_check(planned=1)
        self.must_mutate("close-loop", "--next")
        state = load_state(self.target)
        self.assertEqual((state["loop"], state["stage"], state["bolt"]), (2, "SEED", 1))
        for key in ("spec_hash", "bolt_base", "baseline", "sealed_files"):
            self.assertFalse(state.get(key), key)
        artifacts = self.target / ".prumo" / "artifacts"
        self.assertIn("loop_02", (artifacts / "00_seed.md").read_text(encoding="utf-8"))
        self.assertNotIn("`CLOSE_LOOP`", (artifacts / "00_seed.md").read_text(encoding="utf-8"))
        self.assertTrue((self.target / ".prumo" / "history" / "loop_01" / "state.json").exists())

    def test_existing_history_refuses_before_mutating_the_loop(self):
        self.goto_check(planned=1)
        hist = self.target / ".prumo" / "history" / "loop_01"
        hist.mkdir(parents=True)
        before = (self.target / ".prumo" / "artifacts" / "bolts" / "bolt_01.md").read_bytes()
        r = self.run_cmd("close-loop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already exists", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "CHECK")
        self.assertEqual((self.target / ".prumo" / "artifacts" / "bolts" / "bolt_01.md").read_bytes(), before)
        self.assertFalse((hist / "state.json").exists())


if __name__ == "__main__":
    unittest.main()
