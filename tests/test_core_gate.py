"""The core gates the loop, end to end (Sessions 11-13).

`tests/test_core.py` covers `validate_core` and `build_north_star_block` as
functions. This file covers the CLI contract around them:

- `seed` refuses while the core is missing or invalid, and the message lists
  the *core* errors, not the seed's own fields (the interview is the gate);
- `next --json` at SEED walks CORE_INTERVIEW -> SEED_INTERVIEW -> ready, and
  the `ready` option is only recommended once the seed really is complete;
- `core --check` / `core --render-md` are the only writers of the pair.
"""

import json
import unittest

from tests.test_prumo_flow import PrumoTestCase, load_state


class CoreGateCase(PrumoTestCase):
    def next_json(self):
        r = self.run_cmd("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def seed_r(self):
        return self.run_cmd("seed")

    def core_json_path(self):
        return self.target / ".prumo" / "core.json"

    def core_md_path(self):
        return self.target / ".prumo" / "core.md"

    def read_core(self):
        return json.loads(self.core_json_path().read_text(encoding="utf-8"))

    def write_core(self, data):
        self.core_json_path().write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def valid_core(self):
        """The core payload `write_valid_core` writes, read back from the file."""
        self.write_valid_core()
        return self.read_core()


class TestSeedIsGatedOnTheCore(CoreGateCase):

    def test_seed_refuses_without_any_core(self):
        self.fill_seed_without_core()
        r = self.seed_r()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("the project core is missing or invalid", r.stderr)
        # the message is the *core's* diagnosis, never the seed's field list
        self.assertIn("core.json: missing", r.stderr)
        self.assertIn("core.md: missing", r.stderr)
        self.assertNotIn("required fields are empty or missing", r.stderr)
        # and nothing moved
        self.assertEqual(load_state(self.target)["stage"], "SEED")

    def fill_seed_without_core(self):
        """A complete seed artifact, written without the core precondition."""
        self.fill_seed()          # writes the core and a valid seed
        self.core_json_path().unlink()
        self.core_md_path().unlink()

    def test_seed_refuses_with_a_malformed_core(self):
        self.fill_seed()
        self.core_json_path().write_text("{ not json\n", encoding="utf-8")
        r = self.seed_r()
        self.assertEqual(r.returncode, 1)
        self.assertIn("invalid JSON", r.stderr)
        self.assertIn("core.json", r.stderr)
        self.assertNotIn("required fields are empty or missing", r.stderr)

    def test_seed_refuses_when_the_core_is_incomplete(self):
        self.fill_seed()
        data = self.read_core()
        data["innermost_core"] = ""
        self.write_core(data)
        r = self.seed_r()
        self.assertEqual(r.returncode, 1)
        self.assertIn("innermost_core is empty", r.stderr)

    def test_seed_refuses_when_core_md_was_hand_edited(self):
        self.fill_seed()
        self.core_md_path().write_text(
            self.core_md_path().read_text(encoding="utf-8") + "\nhand edit\n",
            encoding="utf-8")
        r = self.seed_r()
        self.assertEqual(r.returncode, 1)
        self.assertIn("differs from the deterministic render", r.stderr)

    def test_seed_refuses_when_an_inspiration_lost_its_why(self):
        self.fill_seed()
        data = self.read_core()
        data["inspirations"][0]["why"] = ""
        self.write_core(data)
        r = self.seed_r()
        self.assertEqual(r.returncode, 1)
        self.assertIn("inspirations[0].why is empty", r.stderr)

    def test_core_gate_precedes_the_seed_field_check(self):
        """Both invalid: the core error is the one reported (Phase A first)."""
        self.fill_seed()
        self.core_json_path().unlink()
        text = (self.target / ".prumo" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        text = text.replace("- **Primary User:** A developer.", "- **Primary User:** ", 1)
        (self.target / ".prumo" / "artifacts" / "00_seed.md").write_text(text, encoding="utf-8")
        r = self.seed_r()
        self.assertEqual(r.returncode, 1)
        self.assertIn("core.json: missing", r.stderr)
        self.assertNotIn("Primary User (§3)", r.stderr)


class TestSeedPhaseTransitions(CoreGateCase):
    """CORE_INTERVIEW -> SEED_INTERVIEW -> ready, read from the machine."""

    def test_fresh_install_asks_for_the_core_interview(self):
        payload = self.next_json()
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        q = payload["question"]
        self.assertEqual(q["phase"], "CORE_INTERVIEW")
        self.assertEqual(payload["artifacts"], [".prumo/core.md", ".prumo/core.json"])
        # every core error is reported, and the recommended option asks the human
        self.assertTrue(any(e.startswith("core.json: missing") for e in q["missing_core_fields"]),
                        q["missing_core_fields"])
        self.assertTrue(any(e.startswith("core.md: missing") for e in q["missing_core_fields"]),
                        q["missing_core_fields"])
        self.assertTrue(q["options"][0]["recommended"])
        self.assertIsNone(q["options"][0]["command"],
                          "the interview is the orchestrator's own work, not a CLI command")
        self.assertNotIn("missing_fields", q,
                         "Phase A must not also report seed fields")

    def test_phase_a_then_phase_b_once_the_core_is_valid(self):
        self.assertEqual(self.next_json()["question"]["phase"], "CORE_INTERVIEW")
        self.write_valid_core()
        q = self.next_json()["question"]
        self.assertEqual(q["phase"], "SEED_INTERVIEW")
        self.assertEqual(self.next_json()["artifacts"], [".prumo/artifacts/00_seed.md"])
        self.assertNotIn("missing_core_fields", q)
        # the pristine seed template lists every requirement
        self.assertEqual(
            q["missing_fields"],
            ["How this loop serves the core (§1)", "Core Problem / Goal (§2)",
             "Primary User (§3)",
             "References (§4): no references with their why — add one, or write "
             "'None — greenfield loop' if this loop truly stands alone",
             "Observable Outcome (§7)"],
        )

    def test_ready_is_only_recommended_once_the_seed_is_complete(self):
        self.write_valid_core()
        q = self.next_json()["question"]
        ready = [o for o in q["options"] if o["label"] == "00_seed.md is ready"][0]
        self.assertFalse(ready["recommended"],
                         "an incomplete seed must not recommend starting SPEC")
        self.assertTrue(q["options"][0]["recommended"],
                        "the recommendation is always first, and it is 'Not yet'")
        self.assertEqual(q["options"][0]["label"], "Not yet")
        # fill the seed: the recommendation flips to the seed command
        self.fill_seed()
        q = self.next_json()["question"]
        self.assertEqual(q["missing_fields"], [])
        self.assertEqual(q["options"][0]["label"], "00_seed.md is ready")
        self.assertTrue(q["options"][0]["recommended"])
        self.assertIn("seed --approved-by {approver}", q["options"][0]["command"])

    def test_phase_a_returns_after_the_core_degrades(self):
        """The phase is derived from the core's validity, not from a flag."""
        self.write_valid_core()
        self.assertEqual(self.next_json()["question"]["phase"], "SEED_INTERVIEW")
        data = self.read_core()
        data["anti_inspirations"] = []
        self.write_core(data)
        q = self.next_json()["question"]
        self.assertEqual(q["phase"], "CORE_INTERVIEW")
        self.assertTrue(any("anti_inspirations is empty" in e for e in q["missing_core_fields"]),
                        q["missing_core_fields"])


class TestCoreRenderAndCheck(CoreGateCase):

    def test_render_stamps_the_approver_and_writes_both_files(self):
        self.write_valid_core()  # writes core.json and renders core.md
        data = self.read_core()
        self.assertEqual(data["approved_by"], "Test Human")
        self.assertTrue(data["last_revised"])
        self.assertTrue(self.core_md_path().exists())
        r = self.run_cmd("core", "--check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("core: valid", r.stdout)

    def test_render_preserves_an_existing_written_at(self):
        self.write_valid_core()
        self.must("next")
        data = self.read_core()
        data["written_at"] = "2020-01-02"
        self.write_core(data)
        self.must("next")
        self.must("core", "--render-md", "--approved-by", "Test Human")
        self.assertEqual(self.read_core()["written_at"], "2020-01-02",
                         "written_at is a fact about the first write, never overwritten")

    def test_check_fails_on_drift(self):
        self.write_valid_core()
        self.core_md_path().write_text(
            self.core_md_path().read_text(encoding="utf-8") + "\nhand edit\n",
            encoding="utf-8")
        r = self.run_cmd("core", "--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("differs from the deterministic render", r.stdout + r.stderr)

    def test_render_refuses_in_worker_mode(self):
        self.write_valid_core()
        r = self.run_cmd("core", "--render-md", "--approved-by", "Test Human",
                         env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 3, r.stderr)

    def test_check_is_allowed_in_worker_mode(self):
        self.write_valid_core()
        r = self.run_cmd("core", "--check", env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_render_refuses_an_ai_approver(self):
        self.write_valid_core()
        self.must("next")
        r = self.run_cmd("core", "--render-md", "--approved-by", "Claude")
        self.assertEqual(r.returncode, 5, r.stderr)


if __name__ == "__main__":
    unittest.main()
