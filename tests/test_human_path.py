"""Text-only human walkthrough of a complete Prumo 2.0 loop.

The important regression here is not just that each stage works: a human who
follows the printed `Next:` line must never hit STALE_STATE and must always be
told a valid next command.
"""

import json
import unittest

from tests.test_prumo_flow import PrumoTestCase, load_state


class TestHumanTextPath(PrumoTestCase):
    def follow(self, *args, expected_stage):
        """Run one human command and return the single printed Next line."""
        r = self.must_mutate(*args)
        self.assertNotIn("STALE_STATE", r.stderr)
        next_lines = [ln for ln in r.stdout.splitlines() if ln.startswith("Next: ")]
        self.assertEqual(len(next_lines), 1, r.stdout)
        self.assertEqual(load_state(self.target)["stage"], expected_stage)
        return next_lines[0], r.stdout

    def test_complete_text_path_never_requires_a_hidden_poll(self):
        # A fresh install starts by asking for the core interview.
        r = self.must("next")
        self.assertIn("core --init", r.stdout)
        self.fill_seed()  # the human completes core.json and fills 00_seed.md
        line, out = self.follow("seed", expected_stage="SPEC")
        self.assertEqual(out.splitlines()[0], "Seed -> Spec")
        self.assertIn("role specifier", line)

        self.fill_spec(planned=1)
        line, out = self.follow("advance", expected_stage="SPEC_APPROVAL")
        self.assertEqual(out.splitlines()[0], "Spec -> Spec approval")
        self.assertIn("approve-spec", line)

        line, out = self.follow("approve-spec", expected_stage="BUILD")
        self.assertTrue(out.splitlines()[0].startswith("Spec approval -> Build"), out)
        self.assertIn("role builder", line)

        self.fill_bolt(1)
        line, out = self.follow("advance", expected_stage="GATE")
        self.assertEqual(out.splitlines()[0], "Build -> Gate")
        self.assertIn("gate", line)

        line, out = self.follow("gate", expected_stage="REVIEW")
        self.assertIn("PASS", out.splitlines()[0])
        self.assertIn("role reviewer", line)

        self.fill_review("APPROVED")
        line, out = self.follow("advance", expected_stage="CHECK")
        self.assertEqual(out.splitlines()[0], "Review -> Check (APPROVED)")
        self.assertIn("close-loop", line)

        line, out = self.follow("close-loop", "--next", expected_stage="SEED")
        self.assertEqual(out.splitlines()[0], "Check -> Seed (run 02)")
        state = load_state(self.target)
        self.assertEqual(state["loop"], 2)
        self.assertEqual(state["last_polled_version"], state["state_version"])

    def test_second_loop_resets_human_artifacts_but_preserves_core(self):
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
        core_before = (self.target / ".prumo" / "core.md").read_bytes()
        self.must_mutate("close-loop", "--next")
        self.assertEqual((self.target / ".prumo" / "core.md").read_bytes(), core_before)
        seed = (self.target / ".prumo" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        self.assertIn("loop_02", seed)
        self.assertNotIn("Build a demo app.", seed)
        r = self.must("next")
        self.assertIn("Is 00_seed.md filled in", r.stdout)
        self.assertIn("Still missing:", r.stdout)

    def test_drop_is_a_valid_terminal_human_decision(self):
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
        line, out = self.follow(
            "drop", "--reason", "the slice no longer serves the core", expected_stage="DONE")
        self.assertIn("Next: Done", line)
        hist = self.target / ".prumo" / "history" / "loop_01"
        self.assertTrue((hist / "state.json").exists())
        archived = json.loads((hist / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(archived["status"], "DROPPED")

    def test_failed_review_text_path_points_back_to_build(self):
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_spec(planned=1)
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("BLOCKED")
        r = self.must_mutate("advance")
        self.assertEqual(load_state(self.target)["stage"], "BUILD")
        self.assertTrue(r.stdout.splitlines()[0].startswith("Routed back to the builder"), r.stdout)
        self.assertNotIn("Next:", r.stdout)  # a BLOCKED review is a failure path; observe it with next
        r = self.must("next")
        self.assertIn("Role: builder", r.stdout)
        self.assertIn("STATUS: BLOCKED", (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
