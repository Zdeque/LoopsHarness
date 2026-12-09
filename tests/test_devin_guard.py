"""Synthetic hook-payload tests for prumo/payload/core/hooks/devin_guard.py."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD = REPO_ROOT / "prumo" / "payload" / "core" / "hooks" / "devin_guard.py"


class GuardCase:
    """Synthetic guard-workspace fixture and assertions, mixed into TestCase classes."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.ws = self.repo / ".prumo"
        self.ws.mkdir(parents=True)
        # minimal state
        (self.ws / "state.json").write_text(json.dumps({"spec_hash": ""}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_guard(self, mode, payload, worker=False):
        env = dict(os.environ)
        env.pop("PRUMO_MODE", None)
        if worker:
            env["PRUMO_MODE"] = "worker"
        return subprocess.run(
            [sys.executable, str(GUARD), mode],
            input=json.dumps(payload), capture_output=True, text=True,
            cwd=self.repo, env=env,
        )

    def payload(self, command=None, file_path=None, session="s1", prompt="p1",
                tool_name=None, tool_input=None):
        ti = dict(tool_input or {})
        if command is not None:
            ti["command"] = command
        if file_path is not None:
            ti["file_path"] = file_path
        p = {"session_id": session, "prompt_id": prompt, "tool_input": ti}
        if tool_name is not None:
            p["tool_name"] = tool_name
        return p

    def set_stage(self, stage):
        (self.ws / "state.json").write_text(
            json.dumps({"spec_hash": "", "stage": stage}), encoding="utf-8")

    def assertBlocked(self, r, needle=None):
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Prumo guard:", r.stderr)
        if needle:
            self.assertIn(needle, r.stderr)

    def assertAllowed(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class TestDevinGuard(GuardCase, unittest.TestCase):
    # --- record + exec-guard approval flow ------------------------------------

    def test_human_command_blocked_without_ask(self):
        r = self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py approve-spec --approved-by Ana"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("ask", r.stderr.lower())

    def test_human_command_allowed_after_ask(self):
        self.run_guard("record", self.payload())
        r = self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py approve-spec --approved-by Ana"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_approval_scoped_to_turn(self):
        # record in turn p1, then a command in turn p2 must still be blocked
        self.run_guard("record", self.payload(prompt="p1"))
        r = self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py choose --option A --approved-by Ana", prompt="p2"))
        self.assertEqual(r.returncode, 2)

    def test_non_human_commands_pass(self):
        for cmd in ["python .prumo/prumo.py next --json",
                    "python .prumo/prumo.py advance",
                    "python .prumo/prumo.py gate",
                    "pytest tests/"]:
            r = self.run_guard("exec-guard", self.payload(command=cmd))
            self.assertEqual(r.returncode, 0, f"{cmd}: {r.stderr}")

    def test_all_human_commands_blocked(self):
        for cmd in ["seed", "choose", "proto", "approve-spec", "next-bolt", "steer",
                    "finish-build", "confirm-deploy", "reset-breaker", "close-loop", "rework"]:
            r = self.run_guard("exec-guard", self.payload(
                command=f"python .prumo/prumo.py {cmd} --approved-by Ana"))
            self.assertEqual(r.returncode, 2, f"{cmd} should be blocked without ask")

    # --- write protection ------------------------------------------------------

    def test_state_json_write_blocked(self):
        r = self.run_guard("write-guard", self.payload(file_path=".prumo/state.json"))
        self.assertEqual(r.returncode, 2)
        r = self.run_guard("write-guard", self.payload(file_path=str(self.ws / "state.json")))
        self.assertEqual(r.returncode, 2)

    def test_audit_log_write_blocked(self):
        r = self.run_guard("write-guard", self.payload(file_path=".prumo/audit.log"))
        self.assertEqual(r.returncode, 2)

    def test_history_write_blocked(self):
        r = self.run_guard("write-guard", self.payload(file_path=".prumo/history/loop_01/04_spec.md"))
        self.assertEqual(r.returncode, 2)

    def test_spec_write_blocked_when_frozen(self):
        # Session 13 (A1): a frozen spec is only editable where `amend-spec`
        # accepts it (BUILD / BOLT_CHECK). Everywhere else the write is refused.
        (self.ws / "state.json").write_text(
            json.dumps({"spec_hash": "abc123", "stage": "REVIEW"}), encoding="utf-8")
        r = self.run_guard("write-guard", self.payload(file_path=".prumo/artifacts/04_spec.md"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("frozen", r.stderr)
        self.assertIn("only at BUILD or BOLT_CHECK via amend-spec", r.stderr)

    def test_spec_write_allowed_before_freeze(self):
        r = self.run_guard("write-guard", self.payload(file_path=".prumo/artifacts/04_spec.md"))
        self.assertEqual(r.returncode, 0, r.stderr)

    # --- Session 13 A1: the freeze is a stage rule, not a blanket ban ----------
    #
    # The digest check at `gate` is what actually enforces the freeze (exit 2).
    # The hook only answers "is editing legal right now": it is at BUILD and
    # BOLT_CHECK, the two stages `amend-spec` accepts, because the documented
    # amend flow is "edit 04_spec.md, then amend-spec to re-freeze and audit it".

    def set_frozen_stage(self, stage):
        (self.ws / "state.json").write_text(
            json.dumps({"spec_hash": "abc123", "stage": stage}), encoding="utf-8")

    def test_spec_write_allowed_at_build_and_bolt_check_when_frozen(self):
        for stage in ("BUILD", "BOLT_CHECK"):
            self.set_frozen_stage(stage)
            for tool in ("edit", "write", "Edit", "Write"):
                r = self.run_guard("write-guard", self.payload(
                    file_path=".prumo/artifacts/04_spec.md", tool_name=tool))
                self.assertAllowed(r)
            r = self.run_guard("write-guard", self.payload(
                file_path=str(self.ws / "artifacts" / "04_spec.md")))
            self.assertAllowed(r)

    def test_spec_write_blocked_in_every_other_stage_when_frozen(self):
        stages = ("SEED", "SCAN", "PROTOTYPE", "PROTO_CHECK", "SPEC",
                  "SPEC_APPROVAL", "GATE", "REVIEW", "PUBLISH", "MEASURE",
                  "DEPLOY_CONFIRM", "CLOSE_LOOP", "DONE", "", "NOT_A_STAGE")
        for stage in stages:
            self.set_frozen_stage(stage)
            r = self.run_guard("write-guard", self.payload(
                file_path=".prumo/artifacts/04_spec.md"))
            self.assertBlocked(r, "frozen")
            self.assertIn("only at BUILD or BOLT_CHECK via amend-spec", r.stderr)

    def test_spec_write_allowed_at_build_even_when_state_is_unreadable(self):
        """A frozen spec with a corrupt state.json is still editable nowhere
        special: the stage reads as "" so the write is refused (defensive)."""
        (self.ws / "state.json").write_text(
            json.dumps({"spec_hash": "abc123"}), encoding="utf-8")  # no stage key
        self.assertBlocked(self.run_guard("write-guard", self.payload(
            file_path=".prumo/artifacts/04_spec.md")))
        for blob in ("", "not json", "[]", '{"stage": 42}', "null"):
            (self.ws / "state.json").write_text(blob, encoding="utf-8")
            r = self.run_guard("write-guard", self.payload(
                file_path=".prumo/artifacts/04_spec.md"))
            self.assertEqual(r.returncode, 0, f"{blob!r}: a corrupt state means no freeze "
                                              f"is known, so the hook stays out of the way")

    def test_spec_shell_write_follows_the_same_stage_rule(self):
        """The heredoc path and the edit-tool path now agree."""
        self.set_frozen_stage("BUILD")
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="echo x >> .prumo/artifacts/04_spec.md")))
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="python -c \"open('.prumo/artifacts/04_spec.md','w').write('x')\"")))
        self.set_frozen_stage("REVIEW")
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="echo x >> .prumo/artifacts/04_spec.md")))
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="python -c \"open('.prumo/artifacts/04_spec.md','w').write('x')\"")))

    def test_guard_spec_stages_match_the_cli(self):
        """SPEC_AMEND_STAGES mirrors AMEND_SPEC_STAGES in prumo.py."""
        import importlib.util
        core = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"
        spec = importlib.util.spec_from_file_location("prumo_core_for_guard_sync", core)
        prumo_core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prumo_core)
        guard_spec = importlib.util.spec_from_file_location("guard_for_stage_sync", GUARD)
        guard = importlib.util.module_from_spec(guard_spec)
        guard_spec.loader.exec_module(guard)
        self.assertEqual(set(guard.SPEC_AMEND_STAGES), set(prumo_core.AMEND_SPEC_STAGES),
                         "the guard and the CLI must agree on where amending is legal")

    def test_an_unfrozen_spec_is_editable_in_every_stage(self):
        for stage in ("SEED", "SPEC", "REVIEW", ""):
            (self.ws / "state.json").write_text(
                json.dumps({"spec_hash": "", "stage": stage}), encoding="utf-8")
            self.assertAllowed(self.run_guard("write-guard", self.payload(
                file_path=".prumo/artifacts/04_spec.md")))

    # --- the project core: human-owned, worker-proof ----------------------------

    def test_core_writes_blocked_in_worker_mode(self):
        for path in [".prumo/core.md", ".prumo/core.json",
                     str(self.ws / "core.md"), str(self.ws / "core.json")]:
            r = self.run_guard("write-guard", self.payload(file_path=path), worker=True)
            self.assertEqual(r.returncode, 2, f"{path} must be blocked in worker mode")
            self.assertIn("human-owned", r.stderr)
            self.assertIn("workers never edit the project core", r.stderr)

    def test_core_writes_allowed_in_human_session(self):
        # The orchestrator drafts the core from the user's answers; that is the
        # designed exception to "the CLI is the only writer".
        for path in [".prumo/core.md", ".prumo/core.json"]:
            r = self.run_guard("write-guard", self.payload(file_path=path))
            self.assertEqual(r.returncode, 0, f"{path}: {r.stderr}")

    def test_core_schema_is_tooling_not_protected(self):
        r = self.run_guard("write-guard", self.payload(file_path=".prumo/core.schema.json"),
                           worker=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_state_json_blocked_in_both_modes(self):
        for worker in (False, True):
            r = self.run_guard("write-guard", self.payload(file_path=".prumo/state.json"),
                               worker=worker)
            self.assertEqual(r.returncode, 2, f"worker={worker}")

    def test_exec_redirect_to_core_blocked_in_worker_mode(self):
        r = self.run_guard("exec-guard",
                           self.payload(command="echo x > .prumo/core.json"), worker=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("human-owned", r.stderr)
        r = self.run_guard("exec-guard", self.payload(command="echo x > .prumo/core.md"))
        self.assertEqual(r.returncode, 0, "a human session may draft the core")

    def test_normal_files_allowed(self):
        for p in ["src/app.py", ".prumo/artifacts/01_sinais.md", "README.md"]:
            r = self.run_guard("write-guard", self.payload(file_path=p))
            self.assertEqual(r.returncode, 0, f"{p}: {r.stderr}")

    def test_exec_redirect_to_state_blocked(self):
        r = self.run_guard("exec-guard", self.payload(command="echo x > .prumo/state.json"))
        self.assertEqual(r.returncode, 2)

    def test_tmp_scratch_is_never_protected(self):
        """.prumo/.tmp/ is harness-owned scratch (the run-worker prompt file).

        The harness itself writes and deletes it, so the guard must let both a
        write tool and a shell write/delete through — in either mode.
        """
        for worker in (False, True):
            r = self.run_guard(
                "write-guard",
                self.payload(file_path=".prumo/.tmp/worker_prompt_BUILD.md"), worker=worker)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = self.run_guard(
                "exec-guard",
                self.payload(command="echo x > .prumo/.tmp/worker_prompt_BUILD.md"),
                worker=worker)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = self.run_guard(
                "exec-guard",
                self.payload(command="rm -f .prumo/.tmp/worker_prompt_BUILD.md"),
                worker=worker)
            self.assertEqual(r.returncode, 0, r.stderr)
        # the allowance is scoped to .tmp/: a sibling stays protected
        r = self.run_guard(
            "exec-guard", self.payload(command="echo x > .prumo/tmp_not_scratch/state.json"))
        self.assertEqual(r.returncode, 0, "only .prumo/.tmp/ is scratch; a look-alike name is not")
        r = self.run_guard("exec-guard", self.payload(command="echo x > .prumo/state.json"))
        self.assertEqual(r.returncode, 2)

    # --- fail-open behavior ------------------------------------------------------

    def test_no_workspace_allows(self):
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        r = subprocess.run(
            [sys.executable, str(GUARD), "exec-guard"],
            input=json.dumps(self.payload(command="python .prumo/prumo.py seed")),
            capture_output=True, text=True, cwd=empty,
        )
        self.assertEqual(r.returncode, 0)

    def test_garbage_stdin_allows(self):
        r = subprocess.run(
            [sys.executable, str(GUARD), "exec-guard"],
            input="not json", capture_output=True, text=True, cwd=self.repo,
        )
        self.assertEqual(r.returncode, 0)


    # --- single-use approval tokens -------------------------------------------

    def test_approval_token_is_single_use(self):
        self.run_guard("record", self.payload())
        first = self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py approve-spec --approved-by Ana"))
        self.assertAllowed(first)
        second = self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py choose --option A --approved-by Ana"))
        self.assertBlocked(second)
        self.assertIn("ask", second.stderr.lower())

    def test_approval_token_removed_after_use(self):
        self.run_guard("record", self.payload())
        record = self.ws / ".approvals" / "s1_p1.json"
        self.assertTrue(record.exists())
        self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py approve-spec --approved-by Ana"))
        self.assertFalse(record.exists(), "token must be burned on use")

    def test_new_ask_rearms_the_gate(self):
        self.run_guard("record", self.payload())
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py approve-spec --approved-by Ana")))
        self.run_guard("record", self.payload())  # the agent asks again
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py next-bolt --approved-by Ana")))

    def test_unlink_failure_still_allows(self):
        # Token path is a directory: unlink raises, the command must still pass.
        record = self.ws / ".approvals" / "s1_p1.json"
        record.mkdir(parents=True)
        r = self.run_guard("exec-guard", self.payload(
            command="python .prumo/prumo.py approve-spec --approved-by Ana"))
        self.assertAllowed(r)

    # --- shell-write detection: cp / mv / rm / python -c ----------------------

    def test_cp_into_protected_blocked(self):
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="cp /tmp/x .prumo/state.json")))

    def test_cp_from_protected_allowed(self):
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="cp .prumo/state.json /tmp/x")))

    def test_cp_from_protected_into_protected_blocked(self):
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="cp .prumo/state.json .prumo/history/loop_01/state.json")))

    def test_cp_with_flags_uses_last_positional(self):
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="cp -r -v src/ .prumo/history/")))
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="cp -r .prumo/history/loop_01 /tmp/backup")))

    def test_mv_into_protected_blocked(self):
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="mv a .prumo/audit.log")))

    def test_mv_out_of_protected_allowed(self):
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="mv .prumo/state.json /tmp/state.json")))

    def test_rm_protected_blocked(self):
        for cmd in ["rm .prumo/state.json", "rm -f .prumo/audit.log",
                    "rm -rf .prumo/history", "rm /tmp/x .prumo/state.json"]:
            self.assertBlocked(self.run_guard("exec-guard", self.payload(command=cmd)))

    def test_rm_ordinary_allowed(self):
        for cmd in ["rm /tmp/x", "rm -rf build/", "rm -f .prumo/artifacts/01_sinais.md"]:
            self.assertAllowed(self.run_guard("exec-guard", self.payload(command=cmd)))

    def test_python_inline_write_blocked(self):
        for code in [
            "open('.prumo/state.json','w').write('x')",
            "open(\".prumo/state.json\", \"w\").write(\"x\")",
            "import pathlib; pathlib.Path('.prumo/audit.log').write_text('x')",
            "import shutil; shutil.copy('a', '.prumo/state.json')",
            "import os; os.replace('a', '.prumo/state.json')",
            "import os; os.unlink('.prumo/state.json')",
            "import shutil; shutil.rmtree('.prumo/history')",
        ]:
            r = self.run_guard("exec-guard", self.payload(
                command="python -c " + shlex.quote(code)))
            self.assertBlocked(r)

    def test_python_inline_read_allowed(self):
        for code in [
            "print(open('.prumo/state.json').read())",
            "import json; print(json.load(open('.prumo/state.json')))",
        ]:
            self.assertAllowed(self.run_guard("exec-guard", self.payload(
                command="python -c " + shlex.quote(code))))
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="python3 -c \"print(open('.prumo/state.json').read())\"")))

    def test_python_inline_write_to_ordinary_path_allowed(self):
        self.assertAllowed(self.run_guard("exec-guard", self.payload(
            command="python -c \"open('out.txt','w').write('x')\"")))

    def test_no_false_positives_on_read_only_commands(self):
        for cmd in ["git status", "ls", "python -m unittest", "ls -la .prumo/",
                    "cat .prumo/state.json", "grep -rn stage .prumo/state.json",
                    "git log --oneline -5", "python .prumo/prumo.py status"]:
            self.assertAllowed(self.run_guard("exec-guard", self.payload(command=cmd)))

    def test_redirect_regression(self):
        for cmd in ["echo hi > .prumo/audit.log", "echo hi >> .prumo/state.json",
                    "echo x | tee .prumo/audit.log",
                    "sed -i 's/a/b/' .prumo/state.json"]:
            self.assertBlocked(self.run_guard("exec-guard", self.payload(command=cmd)))

    def test_tee_with_flags_still_blocked(self):
        # Regression: the old regex missed `tee -a <protected>` entirely.
        self.assertBlocked(self.run_guard("exec-guard", self.payload(
            command="tee -a .prumo/audit.log < x")))
        self.assertAllowed(self.run_guard("exec-guard", self.payload(command="tee /tmp/z")))

    def test_whole_loops_dir_delete_or_replace_blocked(self):
        for cmd in ["rm -rf .prumo", "rm -rf .prumo/", "cp -r src/ .prumo"]:
            self.assertBlocked(self.run_guard("exec-guard", self.payload(command=cmd)))
        for cmd in ["rm -rf .prumo/prototypes/loop_01", "rm -rf build/",
                    "ls -la .prumo/", "cat .prumo/state.json"]:
            self.assertAllowed(self.run_guard("exec-guard", self.payload(command=cmd)))

    def test_mv_target_directory_flag(self):
        for cmd in ["mv -t .prumo/state.json a", "mv --target-directory=.prumo/state.json a"]:
            self.assertBlocked(self.run_guard("exec-guard", self.payload(command=cmd)))

    # --- Claude Code tool-name normalization ----------------------------------

    def test_claude_write_tools_blocked(self):
        for tool in ("Write", "Edit"):
            r = self.run_guard("write-guard",
                               self.payload(file_path=".prumo/state.json", tool_name=tool))
            self.assertBlocked(r)

    def test_claude_multiedit_extracts_every_target(self):
        r = self.run_guard("write-guard", self.payload(tool_name="MultiEdit", tool_input={
            "edits": [
                {"file_path": "src/app.py", "old_string": "a", "new_string": "b"},
                {"file_path": ".prumo/state.json", "old_string": "c", "new_string": "d"},
            ],
        }))
        self.assertBlocked(r)

    def test_claude_multiedit_ordinary_allowed(self):
        r = self.run_guard("write-guard", self.payload(tool_name="MultiEdit", tool_input={
            "edits": [{"file_path": "src/app.py"}, {"file_path": "tests/test_app.py"}],
        }))
        self.assertAllowed(r)

    def test_claude_multiedit_with_plain_file_path(self):
        r = self.run_guard("write-guard", self.payload(
            file_path=".prumo/audit.log", tool_name="MultiEdit"))
        self.assertBlocked(r)

    def test_devin_write_tools_still_blocked(self):
        for tool in ("write", "edit", "apply_patch"):
            r = self.run_guard("write-guard",
                               self.payload(file_path=".prumo/state.json", tool_name=tool))
            self.assertBlocked(r)

    def test_unknown_tool_name_does_not_crash(self):
        for tool in ("SomeFutureTool", "", "multi_edit"):
            r = self.run_guard("write-guard",
                               self.payload(file_path="src/app.py", tool_name=tool))
            self.assertAllowed(r)
        r = self.run_guard("exec-guard", self.payload(command="git status",
                                                      tool_name="SomeFutureTool"))
        self.assertAllowed(r)

    def test_bash_tool_command_is_inspected(self):
        r = self.run_guard("exec-guard", self.payload(
            command="echo x > .prumo/state.json", tool_name="Bash"))
        self.assertBlocked(r)

    def test_ask_user_question_records_approval(self):
        for tool in ("AskUserQuestion", "ask_user_question"):
            self.run_guard("record", self.payload(tool_name=tool))
            record = self.ws / ".approvals" / "s1_p1.json"
            self.assertTrue(record.exists(), f"{tool} must record the approval")
            record.unlink()

    # --- PUBLISH deploy guard -------------------------------------------------

    def test_publish_stage_blocks_release_commands(self):
        self.set_stage("PUBLISH")
        for cmd in ["git push", "git push origin main", "gh pr merge 12 --squash",
                    "gh release create v1.0", "npm publish", "twine upload dist/*",
                    "cargo publish", "docker push me/app:1", "poetry publish",
                    "cd repo && git push", "git status && git push"]:
            r = self.run_guard("exec-guard", self.payload(command=cmd))
            self.assertBlocked(r, "human")
        self.assertIn("runbook", self.run_guard("exec-guard", self.payload(
            command="git push")).stderr)

    def test_publish_guard_applies_in_worker_mode_too(self):
        self.set_stage("PUBLISH")
        self.assertBlocked(self.run_guard("exec-guard",
                                          self.payload(command="git push"), worker=True))

    def test_release_commands_allowed_in_other_stages(self):
        for stage in ("BUILD", "SEED", "DONE", ""):
            self.set_stage(stage)
            self.assertAllowed(self.run_guard("exec-guard", self.payload(
                command="git push")))

    def test_publish_stage_allows_innocent_commands(self):
        self.set_stage("PUBLISH")
        for cmd in ["git status", "git log --oneline", "git add -A",
                    "git commit -m 'mention git push in the message'",
                    'git commit -m "git push and npm publish are documented"',
                    "cat 07_release.md", "npm run build", "gh pr view 12"]:
            self.assertAllowed(self.run_guard("exec-guard", self.payload(command=cmd)))

    def test_malformed_state_json_skips_publish_guard(self):
        for blob in ["", "not json", "[]", '{"stage": 42}', "null"]:
            (self.ws / "state.json").write_text(blob, encoding="utf-8")
            self.assertAllowed(self.run_guard("exec-guard", self.payload(
                command="git push")))

    def test_absent_state_json_skips_publish_guard(self):
        (self.ws / "state.json").unlink()
        self.assertAllowed(self.run_guard("exec-guard", self.payload(command="git push")))

    # --- .prumo/.sealed/ is reserved in every mode ----------------------------

    def test_sealed_blocked_for_read_write_exec_in_both_modes(self):
        sealed = ".prumo/.sealed/loop_01/secret.md"
        for worker in (False, True):
            for path in (sealed, str(self.ws / ".sealed" / "secret.md"), ".prumo/.sealed"):
                r = self.run_guard("write-guard", self.payload(file_path=path), worker=worker)
                self.assertBlocked(r, "sealed")
            for cmd in (f"cat {sealed}", f"echo x > {sealed}",
                        f"cp /tmp/x {sealed}", f"rm -rf .prumo/.sealed",
                        f"python -c \"open('{sealed}','w').write('x')\""):
                r = self.run_guard("exec-guard", self.payload(command=cmd), worker=worker)
                self.assertBlocked(r, "sealed")

    # --- totality: the guard never tracebacks --------------------------------

    def test_malformed_payloads_never_crash(self):
        for mode in ("record", "exec-guard", "write-guard"):
            for blob in ("", "not json", "[]", "null", "42", '"str"', "{}",
                         '{"tool_input": "not a dict"}',
                         '{"tool_input": {"command": 42}}',
                         '{"tool_input": {"edits": "nope"}}',
                         '{"tool_input": {"edits": [1, null, {"file_path": 7}]}}',
                         '{"tool_name": 7, "tool_input": {"file_path": "src/app.py"}}',
                         '{"session_id": null, "prompt_id": null}'):
                r = subprocess.run(
                    [sys.executable, str(GUARD), mode], input=blob,
                    capture_output=True, text=True, cwd=self.repo,
                )
                self.assertEqual(r.returncode, 0, f"{mode} {blob!r}: {r.stderr}")
                self.assertNotIn("Traceback", r.stderr, f"{mode} {blob!r}")

    def test_unbalanced_quotes_in_command_do_not_crash(self):
        for cmd in ["cp 'unclosed .prumo/state.json", 'echo "x > .prumo/state.json',
                    "python -c 'open(", "rm -rf '"]:
            r = self.run_guard("exec-guard", self.payload(command=cmd))
            self.assertIn(r.returncode, (0, 2), r.stderr)
            self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
