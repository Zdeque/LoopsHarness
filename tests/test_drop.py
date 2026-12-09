"""Focused tests for the Prumo 2.0 `drop` command.

These tests fabricate a CHECK workspace directly: S5 owns the lifecycle
transition and archive/revert contract, not the long path that brought the
workspace to CHECK. Every test runs in a disposable git repository copied from
the cached installed workspace.
"""

import json
import subprocess
import unittest

from tests.test_prumo_flow import (
    PrumoTestCase,
    load_state,
    prumo_core,
    write_state_polled,
)


class TestDrop(PrumoTestCase):
    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", *args],
            cwd=self.target,
            capture_output=True,
            text=True,
            check=True,
        )

    def split_chained(self, r):
        idx = r.stdout.find("\n{")
        self.assertGreater(idx, 0, f"no chained JSON payload in stdout:\n{r.stdout}")
        return r.stdout[:idx].rstrip("\n"), json.loads(r.stdout[idx + 1:])

    def make_spec_text(self, planned=1):
        bolts = []
        for n in range(1, planned + 1):
            bolts.append(
                f"### `Bolt {n:02d}`: `Build pass {n:02d}`\n"
                "- **Objective:** Build the scoped product slice.\n"
                "- **Files Allowed to Create/Modify:**\n"
                "  - `src/base.py`\n"
                "  - `src/new.py`\n"
                "- **Required Tests:** Unit tests.\n"
                "- **Acceptance Criteria Satisfied:** `AC-01`\n"
            )
        return (
            "# Technical Specification — Frozen Build Contract\n\n"
            "## 4. Bolt Execution Plan (Incremental Production Slices)\n\n"
            + "\n".join(bolts)
        )

    def setup_check(self, planned=1, valid_core=False, scope_check=True):
        if not scope_check:
            cfg_path = self.target / ".prumo" / "config.json"
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["scope_check"] = False
            cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        if valid_core:
            self.write_valid_core()

        (self.target / "src").mkdir(exist_ok=True)
        (self.target / "src" / "base.py").write_text("original\n", encoding="utf-8")
        self.git("add", "src/base.py")
        self.git("commit", "-qm", "product baseline")
        head = self.git("rev-parse", "HEAD").stdout.strip()

        spec_text = self.make_spec_text(planned)
        digest = prumo_core.spec_digest_text(spec_text)
        self.write_artifact("01_spec.md", spec_text)
        bolt = (self.target / ".prumo" / "templates" / "bolt_template.md").read_text(encoding="utf-8")
        bolt_path = self.target / ".prumo" / "artifacts" / "bolts" / "bolt_01.md"
        bolt_path.parent.mkdir(parents=True, exist_ok=True)
        bolt_path.write_text(bolt, encoding="utf-8")
        evidence = self.target / ".prumo" / "artifacts" / "evidence" / "bolt_01" / "attempt_01"
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / "gate.log").write_text("gate passed\n", encoding="utf-8")
        self.write_artifact("03_review.md", "STATUS: APPROVED\n\n# Blind Code Review\n")

        state = load_state(self.target)
        state.update({
            "loop": 1,
            "stage": "CHECK",
            "bolt": 1,
            "retries": 0,
            "awaiting_human": True,
            "circuit_broken": False,
            "spec_hash": digest,
            "bolt_base": head,
            "baseline": {"bolts/bolt_01.md": "sentinel"},
            "sealed_files": [],
        })
        write_state_polled(self.target, state)
        return head

    def hist(self):
        return self.target / ".prumo" / "history" / "loop_01"

    def manifest(self):
        return json.loads((self.hist() / "dropped_manifest.json").read_text(encoding="utf-8"))

    def archived_state(self):
        return json.loads((self.hist() / "state.json").read_text(encoding="utf-8"))

    def assert_still_check_without_archive(self, before_version):
        state = load_state(self.target)
        self.assertEqual(state["stage"], "CHECK")
        self.assertEqual(state["state_version"], before_version)
        self.assertFalse(self.hist().exists())

    def test_check_question_mid_plan_offers_drop_as_fourth_option(self):
        self.setup_check(planned=2)
        payload = json.loads(self.must("next", "--json").stdout)
        opts = payload["question"]["options"]
        self.assertEqual(len(opts), 4)
        self.assertEqual(sum(1 for o in opts if o["recommended"]), 1)
        self.assertIn("next-bolt", opts[0]["command"])
        self.assertIn("steer", opts[1]["command"])
        self.assertIn("amend-spec", opts[2]["command"])
        self.assertIn("drop --next --reason", opts[3]["command"])

    def test_check_question_final_bolt_offers_drop_as_fourth_option(self):
        self.setup_check(planned=1)
        payload = json.loads(self.must("next", "--json").stdout)
        opts = payload["question"]["options"]
        self.assertEqual(len(opts), 4)
        self.assertEqual(sum(1 for o in opts if o["recommended"]), 1)
        self.assertIn("close-loop --next", opts[0]["command"])
        self.assertIn("close-loop --approved-by", opts[1]["command"])
        self.assertIn("steer", opts[2]["command"])
        self.assertIn("drop --next --reason", opts[3]["command"])

    def test_missing_reason_refuses_before_archive_or_transition(self):
        self.setup_check()
        before = load_state(self.target)["state_version"]
        r = self.run_cmd("drop", "--approved-by", "Ana")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--reason is required", r.stderr)
        self.assert_still_check_without_archive(before)

    def test_missing_or_ai_approver_refuses_before_archive_or_transition(self):
        self.setup_check()
        before = load_state(self.target)["state_version"]
        r = self.run_cmd("drop", "--reason", "bad direction", env_extra={"PRUMO_APPROVER": ""})
        self.assertEqual(r.returncode, 5)
        self.assertIn("approver name is empty", r.stderr)
        r = self.run_cmd("drop", "--reason", "bad direction", "--approved-by", "Devin")
        self.assertEqual(r.returncode, 5)
        self.assertIn("looks like an AI", r.stderr)
        self.assert_still_check_without_archive(before)

    def test_default_archives_without_touching_product_files_and_enters_done(self):
        self.setup_check(valid_core=True)
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")
        (self.target / "src" / "new.py").write_text("new file\n", encoding="utf-8")
        base_stat_before = (self.target / "src" / "base.py").stat()
        new_stat_before = (self.target / "src" / "new.py").stat()

        r = self.must("drop", "--reason", "bad direction", "--approved-by", "Ana")
        self.assertIn("Check -> Done", r.stdout)

        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "changed\n")
        self.assertTrue((self.target / "src" / "new.py").exists())
        base_stat_after = (self.target / "src" / "base.py").stat()
        new_stat_after = (self.target / "src" / "new.py").stat()
        self.assertEqual(
            (base_stat_after.st_ino, base_stat_after.st_mtime_ns),
            (base_stat_before.st_ino, base_stat_before.st_mtime_ns),
        )
        self.assertEqual(
            (new_stat_after.st_ino, new_stat_after.st_mtime_ns),
            (new_stat_before.st_ino, new_stat_before.st_mtime_ns),
        )
        state = load_state(self.target)
        self.assertEqual(state["stage"], "DONE")
        self.assertEqual(state["spec_hash"], "")
        self.assertEqual(state["bolt_base"], "")
        self.assertEqual(state["baseline"], {})
        self.assertFalse(state["awaiting_human"])

        hist = self.hist()
        for name in ("00_seed.md", "01_spec.md", "02_evidence.md", "03_review.md"):
            self.assertTrue((hist / name).exists(), name)
        self.assertTrue((hist / "bolts" / "bolt_01.md").exists())
        self.assertTrue((hist / "evidence" / "bolt_01" / "attempt_01" / "gate.log").exists())
        self.assertTrue((hist / "core.md").exists())
        self.assertTrue((hist / "core.json").exists())
        self.assertIn("`DROP`", (hist / "bolts" / "bolt_01.md").read_text(encoding="utf-8"))
        self.assertIn("bad direction", (hist / "bolts" / "bolt_01.md").read_text(encoding="utf-8"))

        patch = (hist / "dropped.patch").read_text(encoding="utf-8")
        self.assertIn("src/base.py", patch)
        self.assertIn("+changed", patch)
        self.assertEqual((hist / "dropped_files" / "src" / "new.py").read_text(encoding="utf-8"), "new file\n")

        manifest = self.manifest()
        self.assertEqual(manifest["reason"], "bad direction")
        self.assertEqual(manifest["approved_by"], "Ana")
        self.assertEqual(manifest["diff_base_source"], "bolt_base")
        self.assertEqual(manifest["untracked_paths"], ["src/new.py"])
        self.assertEqual(manifest["untracked_files"][0]["path"], "src/new.py")
        self.assertFalse(manifest["revert"]["requested"])

        archived = self.archived_state()
        self.assertEqual(archived["status"], "DROPPED")
        self.assertEqual(archived["archive_event"], "drop")
        self.assertEqual(archived["drop_reason"], "bad direction")
        self.assertFalse(archived["revert_requested"])
        self.assertFalse(archived["revert_used"])

        doctor = self.must("doctor")
        self.assertIn("PASS  spec_hash: cleared for terminal DONE", doctor.stdout)

    def test_drop_next_archives_reseeds_and_chains_json(self):
        self.setup_check()
        r = self.must(
            "drop", "--next", "--reason", "wrong direction", "--approved-by", "Ana", "--json",
        )
        head, payload = self.split_chained(r)
        self.assertIn("Check -> Seed", head)
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        self.assertEqual(payload["stage"], "SEED")
        self.assertEqual(payload["loop"], 2)

        state = load_state(self.target)
        self.assertEqual(state["stage"], "SEED")
        self.assertEqual(state["loop"], 2)
        self.assertEqual(state["bolt"], 1)
        self.assertEqual(state["spec_hash"], "")
        self.assertEqual(state["bolt_base"], "")
        self.assertEqual(state["baseline"], {})
        self.assertEqual(state["state_version"], state["last_polled_version"])
        self.assertTrue((self.target / ".prumo" / "artifacts" / "00_seed.md").exists())
        self.assertTrue((self.target / ".prumo" / "artifacts" / "01_spec.md").exists())
        self.assertEqual(self.archived_state()["archive_event"], "drop-next")

    def test_terminal_drop_chains_done_json(self):
        self.setup_check()
        r = self.must("drop", "--reason", "wrong direction", "--approved-by", "Ana", "--json")
        _, payload = self.split_chained(r)
        self.assertEqual(payload["directive"], "DONE")
        self.assertEqual(payload["stage"], "DONE")

    def test_scoped_revert_restores_tracked_files_and_deletes_archived_untracked_files(self):
        self.setup_check()
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")
        (self.target / "src" / "new.py").write_text("new file\n", encoding="utf-8")

        self.must("drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert")

        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "original\n")
        self.assertFalse((self.target / "src" / "new.py").exists())
        self.assertEqual(
            (self.hist() / "dropped_files" / "src" / "new.py").read_text(encoding="utf-8"),
            "new file\n",
        )
        self.assertGreater((self.hist() / "dropped.patch").stat().st_size, 0)
        manifest = self.manifest()
        self.assertTrue(manifest["revert"]["requested"])
        self.assertTrue(manifest["revert"]["used"])
        archived = self.archived_state()
        self.assertTrue(archived["revert_requested"])
        self.assertTrue(archived["revert_used"])

        audit = (self.target / ".prumo" / "audit.log").read_text(encoding="utf-8")
        self.assertIn("event=drop", audit)
        self.assertIn("to=DONE", audit)
        self.assertIn("loop=1", audit)
        self.assertIn("bolt=1", audit)
        self.assertIn('reason="bad implementation"', audit)
        self.assertIn("approved_by=Ana", audit)
        self.assertIn("revert=True", audit)

    def test_revert_restores_committed_bolt_work_as_inverse_worktree_changes(self):
        self.setup_check()
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")
        (self.target / "src" / "new.py").write_text("new file\n", encoding="utf-8")
        self.git("add", "src/base.py", "src/new.py")
        self.git("commit", "-qm", "bolt work")

        self.must("drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert")

        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "original\n")
        self.assertFalse((self.target / "src" / "new.py").exists())
        status = self.git("status", "--porcelain").stdout
        self.assertIn(" M src/base.py", status)
        self.assertIn(" D src/new.py", status)

    def test_revert_refuses_out_of_scope_changes_before_any_mutation(self):
        self.setup_check()
        before = load_state(self.target)["state_version"]
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")
        (self.target / "outside.txt").write_text("not bolt work\n", encoding="utf-8")

        r = self.run_cmd("drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert")

        self.assertEqual(r.returncode, 1)
        self.assertIn("outside.txt", r.stderr)
        self.assertIn("--force", r.stderr)
        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "changed\n")
        self.assertTrue((self.target / "outside.txt").exists())
        self.assert_still_check_without_archive(before)

    def test_forced_out_of_scope_revert_archives_then_removes_the_overridden_paths(self):
        self.setup_check()
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")
        (self.target / "outside.txt").write_text("not bolt work\n", encoding="utf-8")

        r = self.must(
            "drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert", "--force",
        )

        self.assertIn("--force overriding ambiguous ownership", r.stderr)
        self.assertIn("outside.txt", r.stderr)
        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "original\n")
        self.assertFalse((self.target / "outside.txt").exists())
        self.assertEqual(
            (self.hist() / "dropped_files" / "outside.txt").read_text(encoding="utf-8"),
            "not bolt work\n",
        )
        self.assertIn("outside.txt", self.manifest()["out_of_scope_paths"])

    def test_scope_check_disabled_requires_force_for_revert(self):
        self.setup_check(scope_check=False)
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")

        r = self.run_cmd("drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert")
        self.assertEqual(r.returncode, 1)
        self.assertIn("scope_check is disabled", r.stderr)
        self.assertFalse(self.hist().exists())
        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "changed\n")

        r = self.must(
            "drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert", "--force",
        )
        self.assertIn("--force overriding ambiguous ownership: scope_check is disabled", r.stderr)
        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "original\n")
        self.assertIn("scope_check is disabled", self.manifest()["revert"]["ambiguity_overrides"])

    def test_missing_bolt_base_requires_force_and_uses_head_fallback(self):
        self.setup_check()
        state = load_state(self.target)
        state["bolt_base"] = ""
        write_state_polled(self.target, state)
        (self.target / "src" / "base.py").write_text("changed\n", encoding="utf-8")

        r = self.run_cmd("drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no bolt_base", r.stderr)
        self.assertFalse(self.hist().exists())
        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "changed\n")

        r = self.must(
            "drop", "--reason", "bad implementation", "--approved-by", "Ana", "--revert", "--force",
        )
        self.assertIn("current HEAD", r.stderr)
        self.assertEqual((self.target / "src" / "base.py").read_text(encoding="utf-8"), "original\n")
        self.assertEqual(self.manifest()["diff_base_source"], "head_fallback")

    def test_digest_mismatch_refuses_drop_before_archive(self):
        self.setup_check()
        before = load_state(self.target)["state_version"]
        spec = self.target / ".prumo" / "artifacts" / "01_spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\ntampered\n", encoding="utf-8")

        r = self.run_cmd("drop", "--reason", "bad direction", "--approved-by", "Ana")

        self.assertEqual(r.returncode, 1)
        self.assertIn("digest mismatch", r.stderr)
        self.assert_still_check_without_archive(before)

    def test_existing_history_refuses_before_archive_or_transition(self):
        self.setup_check()
        before = load_state(self.target)["state_version"]
        self.hist().mkdir(parents=True)

        r = self.run_cmd("drop", "--reason", "bad direction", "--approved-by", "Ana")

        self.assertEqual(r.returncode, 1)
        self.assertIn("already exists", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "CHECK")
        self.assertEqual(load_state(self.target)["state_version"], before)


if __name__ == "__main__":
    unittest.main()
