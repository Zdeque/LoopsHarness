"""Headless worker runner (`run-worker`) tests.

The runner is optional and off by default. These tests pin three things:

1. The default config is inert: `next --json` at every worker stage is the
   same DISPATCH_WORKER payload it was before the feature existed.
2. When `worker_runner` is a command template, `next` offers `run-worker`,
   and the child really receives the verbatim prompt (North Star included),
   the worker environment, and no shell interpretation.
3. The temp prompt file is deleted on every path — success, child failure,
   timeout, and a malformed template — and a child failure never advances.
"""

import json
import os
import shlex
import subprocess
import sys
import unittest

from tests.test_prumo_flow import (
    PrumoTestCase,
    load_state,
    write_state_polled,
    NORTH_STAR_HEADER,
    CORE_ABOUT,
    ALL_STAGES,
    FIRST_DEFAULT_CONSTRAINT,
)

WORKER_STAGES = ["SCAN", "PROTOTYPE", "SPEC", "BUILD", "REVIEW", "PUBLISH", "MEASURE"]

# A fake worker: copies the prompt file to the path given as argv[2], records
# its PRUMO_* environment beside it, then exits with argv[3] (default 0).
FAKE_WORKER = (
    "import os, pathlib, shutil, sys\n"
    "shutil.copyfile(sys.argv[1], sys.argv[2])\n"
    "pathlib.Path(sys.argv[2] + '.env').write_text(\n"
    "    'PRUMO_MODE=%s\\nPRUMO_WORKER_STAGE=%s\\n'\n"
    "    % (os.environ.get('PRUMO_MODE'), os.environ.get('PRUMO_WORKER_STAGE')))\n"
    "sys.exit(int(sys.argv[3]) if len(sys.argv) > 3 else 0)\n"
)


class RunWorkerCase(PrumoTestCase):
    """Shared helpers: configure a runner, fabricate a worker stage."""

    def set_runner(self, template):
        """Write worker_runner into the workspace config.json."""
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        if template is None:
            cfg.pop("worker_runner", None)
        else:
            cfg["worker_runner"] = template
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")

    def set_stage(self, stage):
        state = load_state(self.target)
        state["stage"] = stage
        write_state_polled(self.target, state)

    def fake_runner(self, capture_path, exit_code=None):
        """A worker_runner template running FAKE_WORKER, writing to capture_path."""
        argv = [sys.executable, "-c", FAKE_WORKER, "{prompt_file}", str(capture_path)]
        if exit_code is not None:
            argv.append(str(exit_code))
        return " ".join(shlex.quote(a) for a in argv)

    def tmp_prompts(self):
        tmp = self.target / ".prumo" / ".tmp"
        return sorted(tmp.glob("worker_prompt_*")) if tmp.exists() else []

    def assert_no_prompt_left(self):
        self.assertEqual(
            self.tmp_prompts(), [],
            f"run-worker left temp prompt files behind: {self.tmp_prompts()}",
        )

    def audit_text(self):
        return (self.target / ".prumo" / "audit.log").read_text(encoding="utf-8")

    def goto_valid_scan(self):
        """Reach a worker stage whose output an advance accepts (SCAN)."""
        self.fill_seed()
        self.must_mutate("seed")  # SEED -> SCAN


class TestDefaultIsInert(RunWorkerCase):
    """With no runner configured, nothing about the payload changes."""

    def test_default_config_has_subagent_runner(self):
        cfg = json.loads((self.target / ".prumo" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg.get("worker_runner"), "subagent")

    def test_next_json_dispatch_payload_at_every_worker_stage(self):
        """DISPATCH_WORKER payload shape, plus the bearings `context` block."""
        for stage in WORKER_STAGES:
            self.set_stage(stage)
            r = self.must("next", "--json")
            payload = json.loads(r.stdout)
            self.assertEqual(payload["directive"], "DISPATCH_WORKER", stage)
            self.assertNotIn("command", payload, f"{stage}: no local command may be offered")
            self.assertIn("prompt", payload, stage)
            self.assertEqual(payload["subagent_profile"], "prumo-" + payload["role"], stage)
            # `question` belongs to WAIT_HUMAN only: a dispatch never carries one
            self.assertNotIn("question", payload, stage)
            # exact key set of the dispatch payload (BUILD also carries the
            # escape-hatch options and artifacts; `options` is omitted when there
            # is nothing to offer — see build_next_json). `context` is the
            # read-only bearings block carried by every directive.
            expected = {"directive", "stage", "loop", "bolt", "message", "approver_hint",
                        "context", "role", "subagent_profile", "prompt"}
            if stage == "BUILD":
                expected |= {"artifacts", "options"}
            self.assertEqual(set(payload), expected, stage)

    def test_next_text_is_the_prompt_at_build(self):
        self.set_stage("BUILD")
        r = self.must("next")
        self.assertTrue(r.stdout.startswith("Worker needed (DISPATCH_WORKER) [Build]"), r.stdout[:120])

    def test_subagent_value_explicitly_is_also_inert(self):
        self.set_runner("subagent")
        self.set_stage("BUILD")
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")

    def test_run_worker_refuses_without_runner(self):
        self.set_stage("BUILD")
        self.must("next")  # fresh poll
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("no headless runner configured", r.stderr)
        self.assert_no_prompt_left()

    def test_run_worker_refuses_when_runner_key_absent(self):
        self.set_runner(None)
        self.set_stage("BUILD")
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("no headless runner configured", r.stderr)


class TestConfiguredDirective(RunWorkerCase):
    """A configured template turns the dispatch into a local command."""

    def test_next_json_offers_run_worker(self):
        self.set_runner(self.fake_runner(self.target / "captured.md"))
        for stage in WORKER_STAGES:
            self.set_stage(stage)
            payload = json.loads(self.must("next", "--json").stdout)
            self.assertEqual(payload["directive"], "RUN_LOCAL", stage)
            self.assertEqual(payload["command"], f"{'python' if __import__('shutil').which('python') else 'python3'} .prumo/prumo.py run-worker", stage)
            # a local command carries no prompt: it is built by run-worker
            self.assertNotIn("prompt", payload, stage)
            self.assertEqual(payload["role"], payload["subagent_profile"][len("prumo-"):], stage)

    def test_next_text_offers_run_worker(self):
        self.set_runner(self.fake_runner(self.target / "captured.md"))
        self.set_stage("BUILD")
        r = self.must("next")
        self.assertTrue(r.stdout.startswith("Run locally (RUN_LOCAL):"), r.stdout)
        self.assertIn("prumo.py run-worker", r.stdout)


class TestRunWorkerSuccess(RunWorkerCase):
    """A worker that exits 0 advances the machine through the real validation."""

    def test_success_advances_and_chains(self):
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()  # SEED -> SCAN, 01_sinais.md is the seeded template
        self.fill_sinais()      # the worker's deliverable, already valid
        self.must("next")       # poll: run-worker requires a fresh poll
        r = self.must("run-worker", "--json")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "CHOOSE_SCOPE", r.stderr)
        self.assert_no_prompt_left()
        # the chained directive came back in the same call (after the run's own
        # confirmation lines)
        payload = json.loads(r.stdout[r.stdout.index("{"):])
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        # audit records both the run and the transition
        audit = self.audit_text()
        self.assertIn("WORKER_RUN", audit)
        self.assertIn("TRANSITION", audit)

    def test_child_receives_the_verbatim_prompt(self):
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()
        self.fill_sinais()
        self.must("next")
        self.must("run-worker")
        self.assertTrue(capture.exists(), "the fake worker must have received the prompt")
        prompt = capture.read_text(encoding="utf-8")
        self.assertIn(NORTH_STAR_HEADER, prompt)
        self.assertIn(CORE_ABOUT, prompt)
        self.assertTrue(prompt.startswith("DISPATCH_WORKER [SCAN]"), prompt[:60])
        self.assertIn("Role: scanner", prompt)
        self.assertIn(FIRST_DEFAULT_CONSTRAINT, prompt)

    def test_child_receives_worker_environment(self):
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()
        self.fill_sinais()
        self.must("next")
        self.must("run-worker")
        env_text = (self.target / "captured.md.env").read_text(encoding="utf-8")
        self.assertIn("PRUMO_MODE=worker", env_text)
        self.assertIn("PRUMO_WORKER_STAGE=SCAN", env_text)

    def test_advance_validation_is_the_real_one(self):
        """A worker that exits 0 but delivers nothing must not advance."""
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()  # 01_sinais.md is still the untouched template
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "SCAN")
        self.assert_no_prompt_left()

    def test_resolved_command_is_printed(self):
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()
        self.fill_sinais()
        self.must("next")
        r = self.must("run-worker")
        self.assertIn("run-worker [SCAN]:", r.stdout)
        # the child's environment is never echoed
        self.assertNotIn("PRUMO_MODE=worker", r.stdout)


class TestRunWorkerFailure(RunWorkerCase):
    """Failures are recorded honestly and never advance the machine."""

    def test_child_nonzero_exit_does_not_advance(self):
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture, exit_code=1))
        self.goto_valid_scan()
        self.fill_sinais()  # even a valid deliverable must not advance
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("exited with code 1", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "SCAN")
        self.assert_no_prompt_left()
        # audit + last_error record the failure
        self.assertIn("WORKER_RUN_FAIL", self.audit_text())
        err = (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8")
        self.assertIn("WORKER_RUN_FAIL", err)
        self.assertIn("did not advance", err)

    def test_timeout_is_a_failure(self):
        sleeper = " ".join([
            shlex.quote(sys.executable), "-c",
            shlex.quote("import time, sys, pathlib; "
                        "pathlib.Path(sys.argv[1]).write_text('ran'); "
                        "time.sleep(30)"),
            "{prompt_file}", shlex.quote(str(self.target / "ran.flag")),
        ])
        self.set_runner(sleeper)
        self.goto_valid_scan()
        self.fill_sinais()
        self.must("next")
        r = self.run_cmd("run-worker", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("timed out", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "SCAN")
        self.assert_no_prompt_left()
        self.assertIn("WORKER_RUN_FAIL", self.audit_text())

    def test_malformed_template_fails_cleanly(self):
        # unbalanced quote: shlex.split raises before anything is written
        self.set_runner(f"{shlex.quote(sys.executable)} -c 'unterminated {{prompt_file}}")
        self.goto_valid_scan()
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("not a valid command template", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "SCAN")
        self.assert_no_prompt_left()
        self.assertIn("WORKER_RUN_FAIL", self.audit_text())

    def test_unstartable_command_fails_cleanly(self):
        self.set_runner("/nonexistent/worker-binary {prompt_file}")
        self.goto_valid_scan()
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("could not start", r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "SCAN")
        self.assert_no_prompt_left()

    def test_failure_appends_to_existing_last_error(self):
        """A prior last_error.txt (e.g. a REVIEW BLOCKED) must survive."""
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture, exit_code=1))
        self.goto_valid_scan()
        self.write_artifact("last_error.txt", "STATUS: BLOCKED\nearlier findings\n")
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        err = (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8")
        self.assertIn("earlier findings", err)
        self.assertIn("WORKER_RUN_FAIL", err)

    # --- Session 13 A3: success clears the failure channel --------------------

    def last_error_path(self):
        return self.target / ".prumo" / "artifacts" / "last_error.txt"

    def test_success_clears_a_stale_last_error(self):
        """A stale failure must not ride into the next builder's prompt."""
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()
        self.fill_sinais()
        self.write_artifact("last_error.txt", "Gate/plugin failure: Lint\nstale\n")
        self.must("next")
        self.must("run-worker")
        self.assertFalse(self.last_error_path().exists(),
                         "a successful run-worker must unlink the stale last_error.txt")

    def test_failure_keeps_last_error(self):
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture, exit_code=1))
        self.goto_valid_scan()
        self.fill_sinais()
        self.write_artifact("last_error.txt", "Gate/plugin failure: Lint\nstale\n")
        self.must("next")
        self.run_cmd("run-worker")
        text = self.last_error_path().read_text(encoding="utf-8")
        self.assertIn("stale", text, "a failure must not clear the prior error")
        self.assertIn("WORKER_RUN_FAIL", text)

    def test_advance_failure_keeps_the_error_channel(self):
        """A worker that exits 0 but delivers nothing does not clear last_error:
        the advance validation failure is what the next worker must read."""
        capture = self.target / "captured.md"
        self.set_runner(self.fake_runner(capture))
        self.goto_valid_scan()  # 01_sinais.md left at the template: advance refuses
        self.write_artifact("last_error.txt", "prior failure\n")
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(self.last_error_path().exists(),
                        "a failed advance must not clear the error channel")
        self.assertIn("prior failure", self.last_error_path().read_text(encoding="utf-8"))


class TestRunWorkerGuards(RunWorkerCase):
    """The anti-recursion, stage and freshness guards."""

    def test_refused_in_worker_mode(self):
        self.set_runner(self.fake_runner(self.target / "captured.md"))
        self.goto_valid_scan()
        r = self.run_cmd("run-worker", env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("anti-recursion", r.stderr)
        self.assert_no_prompt_left()

    def test_refused_outside_a_worker_stage(self):
        self.set_runner(self.fake_runner(self.target / "captured.md"))
        self.must("next")  # SEED
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("invalid in stage SEED", r.stderr)
        self.assertIn("Expected stage(s)", r.stderr)

    def test_requires_a_fresh_poll(self):
        self.set_runner(self.fake_runner(self.target / "captured.md"))
        self.goto_valid_scan()
        self.must("next")
        # the first run mutates nothing visible, so make the state stale by
        # mutating it directly the way a racing process would
        state = load_state(self.target)
        state["state_version"] = state.get("state_version", 1) + 1
        with open(self.target / ".prumo" / "state.json", "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("STALE_STATE", r.stderr)
        self.assert_no_prompt_left()

    def test_breaker_blocks_run_worker(self):
        self.set_runner(self.fake_runner(self.target / "captured.md"))
        self.goto_valid_scan()
        state = load_state(self.target)
        state["circuit_broken"] = True
        write_state_polled(self.target, state)
        self.must("next")
        r = self.run_cmd("run-worker")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("circuit breaker", r.stderr)


class TestNoShell(RunWorkerCase):
    """The template is split, never handed to a shell."""

    def test_shell_metacharacters_are_literal_arguments(self):
        capture = self.target / "captured.md"
        marker = self.target / "shell_ran.txt"
        # If a shell ran this, `;` would end the python command and the touch
        # would execute. Without a shell the `;` is an inert argument.
        inner = (
            "import pathlib, sys; "
            "pathlib.Path(sys.argv[1]).read_text(); "
            "pathlib.Path(sys.argv[2]).write_text('ok')"
        )
        template = " ".join([
            shlex.quote(sys.executable), "-c", shlex.quote(inner),
            "{prompt_file}", shlex.quote(str(capture)),
            shlex.quote(";"), "touch", shlex.quote(str(marker)),
        ])
        self.set_runner(template)
        self.goto_valid_scan()
        self.fill_sinais()
        self.must("next")
        r = self.must("run-worker")
        self.assertTrue(capture.exists(), r.stdout + r.stderr)
        self.assertFalse(
            marker.exists(),
            "a shell interpreted the template: '; touch' ran",
        )
        self.assertEqual(load_state(self.target)["stage"], "CHOOSE_SCOPE")

    def test_rm_rf_in_template_is_not_executed(self):
        """A destructive fragment after the placeholder is a literal argument."""
        sentinel = self.target / "sentinel.txt"
        sentinel.write_text("must survive", encoding="utf-8")
        capture = self.target / "captured.md"
        inner = "import pathlib, sys; pathlib.Path(sys.argv[1]).read_text()"
        template = " ".join([
            shlex.quote(sys.executable), "-c", shlex.quote(inner),
            "{prompt_file}", shlex.quote(str(capture)),
            ";", "rm", "-rf", shlex.quote(str(sentinel)),
        ])
        self.set_runner(template)
        self.goto_valid_scan()
        self.fill_sinais()
        self.must("next")
        self.must("run-worker")
        self.assertTrue(sentinel.exists(), "the template was executed by a shell")


class TestConfigValidation(unittest.TestCase):
    """worker_runner is optional and validated like every other optional key."""

    def setUp(self):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "prumo_core_run_worker",
            Path(__file__).resolve().parent.parent / "prumo" / "payload" / "core" / "prumo.py",
        )
        self.prumo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.prumo)

    def _validate(self, cfg):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            try:
                self.prumo.validate_config(cfg)
                return None
            except SystemExit:
                return buf.getvalue()

    def _cfg(self, **over):
        cfg = json.loads(json.dumps(self.prumo.DEFAULT_CONFIG))
        cfg.update(over)
        return cfg

    def test_default_config_valid(self):
        self.assertIsNone(self._validate(self._cfg()))

    def test_absent_runner_valid(self):
        cfg = self._cfg()
        cfg.pop("worker_runner")
        self.assertIsNone(self._validate(cfg))

    def test_template_valid(self):
        self.assertIsNone(self._validate(self._cfg(worker_runner="claude -p {prompt_file}")))

    def test_template_without_placeholder_rejected(self):
        err = self._validate(self._cfg(worker_runner="claude -p"))
        self.assertIn("{prompt_file}", err)

    def test_non_string_rejected(self):
        err = self._validate(self._cfg(worker_runner=["claude"]))
        self.assertIn("must be a string", err)

    def test_blank_runner_is_absent(self):
        self.assertIsNone(self._validate(self._cfg(worker_runner="  ")))

    def test_runner_helpers(self):
        self.assertFalse(self.prumo.worker_runner_configured(self._cfg()))
        self.assertFalse(self.prumo.worker_runner_configured(self._cfg(worker_runner="subagent")))
        self.assertFalse(self.prumo.worker_runner_configured(self._cfg(worker_runner="")))
        self.assertTrue(
            self.prumo.worker_runner_configured(self._cfg(worker_runner="codex exec {prompt_file}"))
        )
        self.assertEqual(
            self.prumo.worker_runner_template(self._cfg(worker_runner="codex exec {prompt_file}")),
            "codex exec {prompt_file}",
        )

    def test_schema_documents_the_key(self):
        from pathlib import Path
        schema = json.loads(
            (Path(__file__).resolve().parent.parent
             / "prumo" / "payload" / "core" / "config.schema.json").read_text(encoding="utf-8")
        )
        prop = schema["properties"]["worker_runner"]
        self.assertEqual(prop["type"], "string")
        self.assertIn("{prompt_file}", prop["description"])
        self.assertIn("off by default", prop["description"].lower())


if __name__ == "__main__":
    unittest.main()
