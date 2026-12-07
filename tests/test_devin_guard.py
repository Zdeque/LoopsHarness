"""Synthetic hook-payload tests for loops_harness/payload/core/hooks/devin_guard.py."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD = REPO_ROOT / "loops_harness" / "payload" / "core" / "hooks" / "devin_guard.py"


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.ws = self.repo / ".loops"
        self.ws.mkdir(parents=True)
        # minimal state
        (self.ws / "state.json").write_text(json.dumps({"spec_hash": ""}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_guard(self, mode, payload, worker=False):
        env = dict(os.environ)
        env.pop("LOOPS_MODE", None)
        if worker:
            env["LOOPS_MODE"] = "worker"
        return subprocess.run(
            [sys.executable, str(GUARD), mode],
            input=json.dumps(payload), capture_output=True, text=True,
            cwd=self.repo, env=env,
        )

    def payload(self, command=None, file_path=None, session="s1", prompt="p1"):
        ti = {}
        if command is not None:
            ti["command"] = command
        if file_path is not None:
            ti["file_path"] = file_path
        return {"session_id": session, "prompt_id": prompt, "tool_input": ti}

    # --- record + exec-guard approval flow ------------------------------------

    def test_human_command_blocked_without_ask(self):
        r = self.run_guard("exec-guard", self.payload(
            command="python .loops/loops.py approve-spec --approved-by Ana"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("ask", r.stderr.lower())

    def test_human_command_allowed_after_ask(self):
        self.run_guard("record", self.payload())
        r = self.run_guard("exec-guard", self.payload(
            command="python .loops/loops.py approve-spec --approved-by Ana"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_approval_scoped_to_turn(self):
        # record in turn p1, then a command in turn p2 must still be blocked
        self.run_guard("record", self.payload(prompt="p1"))
        r = self.run_guard("exec-guard", self.payload(
            command="python .loops/loops.py choose --option A --approved-by Ana", prompt="p2"))
        self.assertEqual(r.returncode, 2)

    def test_non_human_commands_pass(self):
        for cmd in ["python .loops/loops.py next --json",
                    "python .loops/loops.py advance",
                    "python .loops/loops.py gate",
                    "pytest tests/"]:
            r = self.run_guard("exec-guard", self.payload(command=cmd))
            self.assertEqual(r.returncode, 0, f"{cmd}: {r.stderr}")

    def test_all_human_commands_blocked(self):
        for cmd in ["seed", "choose", "proto", "approve-spec", "next-bolt", "steer",
                    "finish-build", "confirm-deploy", "reset-breaker", "close-loop", "rework"]:
            r = self.run_guard("exec-guard", self.payload(
                command=f"python .loops/loops.py {cmd} --approved-by Ana"))
            self.assertEqual(r.returncode, 2, f"{cmd} should be blocked without ask")

    # --- write protection ------------------------------------------------------

    def test_state_json_write_blocked(self):
        r = self.run_guard("write-guard", self.payload(file_path=".loops/state.json"))
        self.assertEqual(r.returncode, 2)
        r = self.run_guard("write-guard", self.payload(file_path=str(self.ws / "state.json")))
        self.assertEqual(r.returncode, 2)

    def test_audit_log_write_blocked(self):
        r = self.run_guard("write-guard", self.payload(file_path=".loops/audit.log"))
        self.assertEqual(r.returncode, 2)

    def test_history_write_blocked(self):
        r = self.run_guard("write-guard", self.payload(file_path=".loops/history/loop_01/04_spec.md"))
        self.assertEqual(r.returncode, 2)

    def test_spec_write_blocked_when_frozen(self):
        (self.ws / "state.json").write_text(json.dumps({"spec_hash": "abc123"}), encoding="utf-8")
        r = self.run_guard("write-guard", self.payload(file_path=".loops/artifacts/04_spec.md"))
        self.assertEqual(r.returncode, 2)

    def test_spec_write_allowed_before_freeze(self):
        r = self.run_guard("write-guard", self.payload(file_path=".loops/artifacts/04_spec.md"))
        self.assertEqual(r.returncode, 0, r.stderr)

    # --- the project core: human-owned, worker-proof ----------------------------

    def test_core_writes_blocked_in_worker_mode(self):
        for path in [".loops/core.md", ".loops/core.json",
                     str(self.ws / "core.md"), str(self.ws / "core.json")]:
            r = self.run_guard("write-guard", self.payload(file_path=path), worker=True)
            self.assertEqual(r.returncode, 2, f"{path} must be blocked in worker mode")
            self.assertIn("human-owned", r.stderr)
            self.assertIn("workers never edit the project core", r.stderr)

    def test_core_writes_allowed_in_human_session(self):
        # The orchestrator drafts the core from the user's answers; that is the
        # designed exception to "the CLI is the only writer".
        for path in [".loops/core.md", ".loops/core.json"]:
            r = self.run_guard("write-guard", self.payload(file_path=path))
            self.assertEqual(r.returncode, 0, f"{path}: {r.stderr}")

    def test_core_schema_is_tooling_not_protected(self):
        r = self.run_guard("write-guard", self.payload(file_path=".loops/core.schema.json"),
                           worker=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_state_json_blocked_in_both_modes(self):
        for worker in (False, True):
            r = self.run_guard("write-guard", self.payload(file_path=".loops/state.json"),
                               worker=worker)
            self.assertEqual(r.returncode, 2, f"worker={worker}")

    def test_exec_redirect_to_core_blocked_in_worker_mode(self):
        r = self.run_guard("exec-guard",
                           self.payload(command="echo x > .loops/core.json"), worker=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("human-owned", r.stderr)
        r = self.run_guard("exec-guard", self.payload(command="echo x > .loops/core.md"))
        self.assertEqual(r.returncode, 0, "a human session may draft the core")

    def test_normal_files_allowed(self):
        for p in ["src/app.py", ".loops/artifacts/01_sinais.md", "README.md"]:
            r = self.run_guard("write-guard", self.payload(file_path=p))
            self.assertEqual(r.returncode, 0, f"{p}: {r.stderr}")

    def test_exec_redirect_to_state_blocked(self):
        r = self.run_guard("exec-guard", self.payload(command="echo x > .loops/state.json"))
        self.assertEqual(r.returncode, 2)

    # --- fail-open behavior ------------------------------------------------------

    def test_no_workspace_allows(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        r = subprocess.run(
            [sys.executable, str(GUARD), "exec-guard"],
            input=json.dumps(self.payload(command="python .loops/loops.py seed")),
            capture_output=True, text=True, cwd=empty,
        )
        self.assertEqual(r.returncode, 0)

    def test_garbage_stdin_allows(self):
        r = subprocess.run(
            [sys.executable, str(GUARD), "exec-guard"],
            input="not json", capture_output=True, text=True, cwd=self.repo,
        )
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
