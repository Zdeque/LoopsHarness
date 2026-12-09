"""Prumo 2.0 workflow tests.

Subprocesses drive the installed harness in disposable copies of the cached
workspace. The tests in this module own the core machine contract: the happy
path, chained directives, state versioning, and physical blind-review sealing.
"""

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tests.workspace_cache import PRUMO_WORKSPACE, write_cheap_gate_config

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PY = REPO_ROOT / "install.py"
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"

_spec = importlib.util.spec_from_file_location("prumo_core_for_tests", CORE_PY)
prumo_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prumo_core)

ARTIFACT_FILES = ["00_seed.md", "01_spec.md", "02_evidence.md", "03_review.md"]
FIRST_DEFAULT_CONSTRAINT = (
    "Never modify .prumo/artifacts/01_spec.md after human approval."
)
NORTH_STAR_HEADER = "## Project North Star (read this before anything else)"
CORE_ABOUT = "A test project exercising deterministic prumo_core."
CORE_SOLVES = "It keeps test prumo_core small, inspectable, and tied to human approval."
CORE_INNERMOST = "Human-steered prumo_core with deterministic gates and isolated workers."
CORE_INSPIRATION = "Unix pipelines"
CORE_INSPIRATION_WHY = "They show that narrow contracts keep automation inspectable."
CORE_ANTI = "Autonomous agents making human direction decisions"
SEED_GOAL = "Build a demo app."
SEED_SERVES = "Cuts a small deterministic slice toward the test project's core."
SEED_OUTCOME = "App ships and runs."
SEED_REFERENCE_WHY = "shows the specifier which constraints matter."
WORKER_STAGES = ["SPEC", "BUILD", "REVIEW"]
VALID_DIRECTIVES = {"WAIT_HUMAN", "DISPATCH_WORKER", "RUN_LOCAL", "CIRCUIT_BREAKER", "DONE"}


def load_state(target):
    with open(target / ".prumo" / "state.json", "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_state(target, state):
    p = target / ".prumo" / "state.json"
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")


def write_state_polled(target, state):
    """Fabricate a stage in the same shape a real orchestrator could observe."""
    state["last_polled_version"] = state.get("state_version", 1)
    write_state(target, state)


def sha256_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PrumoTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        PRUMO_WORKSPACE.source()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "repo"
        PRUMO_WORKSPACE.copy_to(self.target)
        self.prumo_py = self.target / ".prumo" / "prumo.py"
        self._all_stderr = []
        self._fill_counter = 0

    def tearDown(self):
        self.tmp.cleanup()

    def _override_config(self):
        write_cheap_gate_config(self.target)

    def run_cmd(self, *args, env_extra=None):
        env = dict(os.environ)
        env.pop("PRUMO_MODE", None)
        env.setdefault("PRUMO_APPROVER", "Test Human")
        if env_extra:
            env.update(env_extra)
        r = subprocess.run(
            [sys.executable, str(self.prumo_py), *args],
            cwd=self.target, capture_output=True, text=True, env=env,
        )
        self._all_stderr.append(r.stderr)
        return r

    def must(self, *args, env_extra=None):
        r = self.run_cmd(*args, env_extra=env_extra)
        if r.returncode != 0:
            self.fail(
                f"command {args!r} exited {r.returncode}\n"
                f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
            )
        return r

    def must_mutate(self, *args, env_extra=None):
        """Run a state mutation after observing the current state.

        Successful commands print a chained directive and therefore record the
        poll themselves; this poll is deliberately redundant so a test can also
        start after a failed command, which prints no chain.
        """
        if "--json" not in args:
            self.must("next")
        return self.must(*args, env_extra=env_extra)

    def mutate_sequence(self, *calls):
        for call in calls:
            self.must_mutate(*call)

    # --- artifact helpers --------------------------------------------------

    def _seeded_template(self, name):
        return (self.target / ".prumo" / "artifacts" / name).read_text(encoding="utf-8")

    def _bolt_template(self, bolt):
        loop = load_state(self.target)["loop"]
        ws = prumo_core.Workspace(str(self.target / ".prumo"))
        return prumo_core.pristine_template_text(ws, "bolt_template.md", loop, bolt)

    def write_artifact(self, name, content):
        p = self.target / ".prumo" / "artifacts" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def _marker(self):
        self._fill_counter += 1
        return f"<!-- filled by test worker #{self._fill_counter} -->"

    def write_valid_core(self):
        """Write a complete core.json and render core.md through the real CLI."""
        data = {
            "project": "Prumo test project",
            "written_at": "",
            "approved_by": "",
            "last_revised": "",
            "about": CORE_ABOUT,
            "solves": CORE_SOLVES,
            "innermost_core": CORE_INNERMOST,
            "inspirations": [{
                "name": CORE_INSPIRATION,
                "what": "Small tools composed through explicit inputs and outputs.",
                "why": CORE_INSPIRATION_WHY,
                "take": "Prefer deterministic handoffs and plain-text artifacts.",
                "leave": "Do not copy shell-specific implementation details.",
            }],
            "anti_inspirations": [{
                "refuses": CORE_ANTI,
                "because": "Direction belongs to the human; the machine only enforces the process.",
            }],
        }
        (self.target / ".prumo" / "core.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8")
        self.must("next")
        self.must("core", "--render-md", "--approved-by", "Test Human")
        self.must("core", "--check")

    def fill_seed(self):
        self.write_valid_core()
        text = self._seeded_template("00_seed.md")
        text = text.replace(
            "- **How this loop serves the core:** ",
            f"- **How this loop serves the core:** {SEED_SERVES}", 1)
        text = text.replace(
            "- **Core Problem / Goal:** ",
            f"- **Core Problem / Goal:** {SEED_GOAL}", 1)
        text = text.replace("- **Primary User:** ", "- **Primary User:** End user.", 1)
        text = re.sub(
            r"^- \*\*Reference 1:\*\*.*$",
            f"- **Reference 1:** docs/example.md — *why:* {SEED_REFERENCE_WHY}",
            text, count=1, flags=re.M)
        text = text.replace(
            "- **Observable Outcome:**",
            f"- **Observable Outcome:** {SEED_OUTCOME}", 1)
        problems = prumo_core.seed_missing_fields(text)
        self.assertEqual(problems, [], f"test harness seed fill must be valid: {problems}")
        self.write_artifact("00_seed.md", text + "\n" + self._marker() + "\n")

    def spec_text(self, planned=2):
        """A concrete two-bolt v2 build contract that passes the real lint."""
        bolts = []
        bolt_rows = [
            ("01", "Foundation & Core Logic", "Build the core module.",
             ["src/app.py", "tests/test_app.py"], "`AC-01`, `AC-02`"),
            ("02", "Feature module", "Build the feature module.",
             ["src/feature/"], "`AC-03`, `AC-04`"),
        ][:planned]
        for num, title, objective, files, acs in bolt_rows:
            file_lines = "\n".join(f"  - `{p}`" for p in files)
            bolts.append(
                f"### `Bolt {num}`: `{title}`\n"
                f"- **Objective:** {objective}\n"
                "- **Files Allowed to Create/Modify:**\n"
                f"{file_lines}\n"
                "- **Required Tests:** Unit tests for the module.\n"
                f"- **Acceptance Criteria Satisfied:** {acs}\n")
        bolt_text = "\n".join(bolts)
        ac_rows = [
            "| `AC-01` | Core module initializes and exits with code `0`. | `UNIT_TEST` | `Bolt 01` |",
            "| `AC-02` | Lint command exits with code `0`. | `GATE_CMD` | `Bolt 01` |",
        ]
        if planned >= 2:
            ac_rows.extend([
                "| `AC-03` | Feature module initializes and exits with code `0`. | `UNIT_TEST` | `Bolt 02` |",
                "| `AC-04` | No excluded feature flags appear in git diff. | `DIFF_AUDIT` | `All Bolts` |",
            ])
        else:
            ac_rows.append(
                "| `AC-03` | No excluded feature flags appear in git diff. | `DIFF_AUDIT` | `All Bolts` |")
        return f"""# Technical Specification — Frozen Build Contract

- **Loop:** `loop_01`
- **Generated By:** `specifier` (Worker)
- **Created At:** `2026-01-01T00:00:00Z`
- **Seed Reference:** `.prumo/artifacts/00_seed.md`
- **Contract Status:** `DRAFT`
- **Frozen SHA-256:** `PENDING`

---

## 1. Objective, Repo Baseline & Success Signal

- **Objective:** Build the demo application in small verified slices.
- **Target User & Context:** End user running a local Python application.
- **Repo Baseline:** Fresh repository containing only the installed Prumo harness.
- **Success Signal / Measurement Anchor:** The application runs and its tests pass.

---

## 2. Constraints & Explicit Exclusions

- **Hard Constraints:** Python standard library only; no external service.
- **Forbidden Approaches:** No feature flags, network clients, or database layer.

### Explicit Exclusions (Out of Scope for This Loop)

1. **Exclusion 1:** Feature flags — *Reason:* the loop proves only the core path.
2. **Exclusion 2:** Network integration — *Reason:* no external service is required.

---

## 3. Binary Acceptance Criteria (`AC-*`)

| ID | Requirement Statement | Verification Method | Target Bolt |
| :--- | :--- | :--- | :--- |
{chr(10).join(ac_rows)}

---

## 4. Bolt Execution Plan (Incremental Production Slices)

{bolt_text}
---

## 5. Architecture, Interfaces & Dependency Rules

- **Runtime & Framework:** Python 3 standard library.
- **Target File Tree:**
  ```text
  src/
  ├── app.py
  └── feature/
      └── __init__.py
  tests/
  └── test_app.py
  ```

### Contract A: `app initialization`
```text
Field / Parameter | Type   | Required | Constraint / Default
------------------|--------|----------|---------------------
mode              | string | no       | defaults to normal
```

### Contract B: `Error behavior`
- **Empty / Missing Input:** Return a nonzero exit code with a usage message.
- **Invalid Input:** Return a nonzero exit code without a traceback.

- **Approved New Dependencies:** `None`
- **Forbidden Patterns:**
  - Hardcoded secrets, tokens, or absolute local machine paths.
  - Modifying any file inside `.prumo/artifacts/` except `bolts/bolt_XX.md` during `BUILD`.
- **Mandatory Gate Commands (`.prumo/config.json`):**
  1. Lint / static checks
  2. Automated test suite
  3. Production build and enabled plugins

---

## 6. Human Spec Freeze Sign-Off

- **Decision:** `PENDING`
- **Spec SHA-256 Digest:** `PENDING`
- **Human Notes:**
- **Approved By:** `PENDING`
- **Frozen At:** `PENDING`
- **Amendments:** `PENDING`
- **Last Amendment:** `PENDING`

---

## 7. Assumptions & Open Questions (Max 5 Questions)

### Assumptions Made by `specifier`
- Python 3 is available in the local environment.

### Open Questions for Human
1.
"""

    def fill_spec(self, planned=2):
        text = self.spec_text(planned) + "\n" + self._marker() + "\n"
        errors = prumo_core.lint_spec(text) + prumo_core.lint_spec_open_questions(text)[0]
        self.assertEqual(errors, [], f"test harness spec must be valid: {errors}")
        self.write_artifact("01_spec.md", text)

    def fill_bolt(self, bolt=1):
        text = self._bolt_template(bolt) + "\n" + self._marker() + "\n"
        bp = self.target / ".prumo" / "artifacts" / "bolts" / f"bolt_{bolt:02d}.md"
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(text, encoding="utf-8")
        self.write_builder_files(bolt)

    def write_builder_files(self, bolt=1):
        n = self._fill_counter
        if bolt == 1:
            (self.target / "src").mkdir(parents=True, exist_ok=True)
            (self.target / "tests").mkdir(parents=True, exist_ok=True)
            (self.target / "src" / "app.py").write_text(f"# app module attempt {n}\n", encoding="utf-8")
            (self.target / "tests" / "test_app.py").write_text(f"# app tests attempt {n}\n", encoding="utf-8")
        elif bolt == 2:
            (self.target / "src" / "feature").mkdir(parents=True, exist_ok=True)
            (self.target / "src" / "feature" / "__init__.py").write_text(
                f"# feature attempt {n}\n", encoding="utf-8")

    def commit_all(self, msg="build"):
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", "add", "-A"],
            cwd=self.target, capture_output=True, check=True)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", msg],
            cwd=self.target, capture_output=True, check=True)

    def fill_review(self, status="APPROVED"):
        text = self._seeded_template("03_review.md")
        lines = text.split("\n")
        lines[0] = f"STATUS: {status}"
        self.write_artifact("03_review.md", "\n".join(lines))

    # --- path drivers --------------------------------------------------------

    def goto_build(self, planned=2):
        """Drive SEED through BUILD validation and stop at an observed GATE."""
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_spec(planned=planned)
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must("next")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "GATE")
        return state

    def goto_check(self, planned=2):
        """Drive one passing bolt to CHECK."""
        self.goto_build(planned=planned)
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "CHECK")
        self.must("next")
        return state

    def assert_no_set_field_warnings(self):
        combined = "\n".join(self._all_stderr)
        self.assertNotIn("set_field", combined,
                         f"a set_field warning appeared in stderr:\n{combined}")


class TestLoopsFlow(PrumoTestCase):

    def test_full_happy_path_loop(self):
        self.assertTrue((self.target / ".prumo" / "templates" / "bolt_template.md").exists())
        self.assertFalse((self.target / ".prumo" / "templates" / "artifacts" / "bolt_template.md").exists())

        self.fill_seed()
        self.must_mutate("seed")
        self.assertEqual(load_state(self.target)["stage"], "SPEC")
        self.fill_spec(planned=1)
        self.must_mutate("advance")
        self.assertEqual(load_state(self.target)["stage"], "SPEC_APPROVAL")
        self.must_mutate("approve-spec")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        spec = self._seeded_template("01_spec.md")
        self.assertIn(f"**Frozen SHA-256:** `{state['spec_hash']}`", spec)
        self.assertIn(f"**Spec SHA-256 Digest:** `{state['spec_hash']}`", spec)

        prompt_payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(prompt_payload["directive"], "DISPATCH_WORKER")
        self.assertIn("DISPATCH_WORKER [BUILD]", prompt_payload["prompt"])
        self.assertIn(FIRST_DEFAULT_CONSTRAINT, prompt_payload["prompt"])
        self.assertIn(NORTH_STAR_HEADER, prompt_payload["prompt"])
        self.assertIn(CORE_ABOUT, prompt_payload["prompt"])

        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.assertEqual(load_state(self.target)["stage"], "CHECK")
        self.must_mutate("close-loop", "--next")

        state = load_state(self.target)
        self.assertEqual((state["loop"], state["stage"]), (2, "SEED"))
        hist = self.target / ".prumo" / "history" / "loop_01"
        for name in ARTIFACT_FILES + ["core.md", "core.json", "state.json"]:
            self.assertTrue((hist / name).exists(), name)
        self.assertTrue((hist / "bolts" / "bolt_01.md").exists())
        self.assertTrue((hist / "evidence" / "bolt_01" / "attempt_01").exists())
        archived = json.loads((hist / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(archived["status"], "CLOSED")
        seed_text = self._seeded_template("00_seed.md")
        self.assertIn("loop_02", seed_text)
        self.assert_no_set_field_warnings()

    def test_multi_bolt_next_bolt_and_human_steer(self):
        self.goto_check(planned=2)
        self.commit_all("bolt1")
        self.must_mutate("next-bolt")
        state = load_state(self.target)
        self.assertEqual((state["stage"], state["bolt"]), ("BUILD", 2))

        self.fill_bolt(2)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.assertEqual(load_state(self.target)["stage"], "CHECK")
        self.must_mutate("steer", "--feedback", "tighten error handling")

        state = load_state(self.target)
        self.assertEqual((state["stage"], state["bolt"]), ("BUILD", 2))
        fb = self.target / ".prumo" / "artifacts" / "human_feedback.md"
        self.assertIn("tighten error handling", fb.read_text(encoding="utf-8"))
        bolt2 = (self.target / ".prumo" / "artifacts" / "bolts" / "bolt_02.md").read_text(encoding="utf-8")
        self.assertIn("`STEER`", bolt2)
        self.assert_no_set_field_warnings()

    def test_next_bolt_dirty_tree_warns_but_continues(self):
        self.goto_check(planned=2)
        # Deliberately do not commit bolt 1's product files.
        r = self.must_mutate("next-bolt")
        self.assertIn("dirty non-.prumo", r.stderr)
        self.assertIn("attributed to the next pass", r.stderr)
        self.assertEqual((load_state(self.target)["stage"], load_state(self.target)["bolt"]), ("BUILD", 2))

    def test_spec_tamper_blocks_gate_before_commands_run(self):
        self.goto_build()
        spec = self.target / ".prumo" / "artifacts" / "01_spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\n<!-- tamper -->\n", encoding="utf-8")
        marker = self.target / "marker.txt"
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"open({str(marker)!r},'w').write('x')\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(marker.exists(), "the gate command ran despite SPEC_TAMPER")
        self.assertEqual(load_state(self.target)["stage"], "GATE")
        evidence = self._seeded_template("02_evidence.md")
        self.assertIn("`MISMATCH`", evidence)
        self.assertIn("restore the frozen 01_spec.md bytes", evidence)
        self.assertIn("SPEC_TAMPER", (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))

    def test_circuit_breaker_and_reset(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["max_retries"] = 2
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        for expected_retries in (1, 2):
            self.must("next")
            r = self.run_cmd("gate")
            self.assertEqual(r.returncode, 1, r.stderr)
            state = load_state(self.target)
            self.assertEqual((state["stage"], state["retries"]), ("BUILD", expected_retries))
            self.assertFalse(state["circuit_broken"])
            self.fill_bolt(1)
            self.must_mutate("advance")
        self.must("next")
        self.run_cmd("gate")
        state = load_state(self.target)
        self.assertTrue(state["circuit_broken"])
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("Circuit breaker tripped (CIRCUIT_BREAKER)"), r.stdout)
        self.must("reset-breaker")
        state = load_state(self.target)
        self.assertFalse(state["circuit_broken"])
        self.assertEqual((state["stage"], state["retries"]), ("BUILD", 0))

    def test_plugin_timeout_preserves_byte_output_in_log(self):
        self.goto_build()
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        child = (
            "import sys,time; sys.stdout.write('plugin-timeout-proof'); "
            "sys.stdout.flush(); time.sleep(5)"
        )
        cfg["plugins"] = [{
            "name": "visual_proof",
            "enabled": True,
            "cmd": f"{py} -c {shlex.quote(child)}",
            "timeout_sec": 1,
        }]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "BUILD")
        logs = list((self.target / ".prumo" / "artifacts" / "evidence" / "bolt_01" / "attempt_01").glob("*visual_proof.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("plugin-timeout-proof", logs[0].read_text(encoding="utf-8"))
        self.assertIn("plugin-timeout-proof", (self.target / ".prumo" / "artifacts" / "last_error.txt").read_text(encoding="utf-8"))

    def test_blind_review_blocked_routes_to_build_without_losing_error(self):
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        le = self.target / ".prumo" / "artifacts" / "last_error.txt"
        self.assertIn("STATUS: BLOCKED", le.read_text(encoding="utf-8"))
        # The next builder prompt carries the blocker verbatim.
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertIn("STATUS: BLOCKED", payload["prompt"])

    def test_worker_mode_refuses_next_but_not_read_only_status(self):
        r = self.run_cmd("next", env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 3)
        r = self.run_cmd("status", env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_next_after_install_prints_core_interview(self):
        r = self.run_cmd("next")
        lines = r.stdout.splitlines()
        self.assertEqual(
            lines[0],
            "run 01 · Seed (stage 1/8) · build pass 01 · attempt 1 of 3",
        )
        self.assertEqual(
            lines[1],
            "Decision needed (WAIT_HUMAN): Define the project core first (CORE_INTERVIEW).",
        )
        self.assertIn("core --init", r.stdout)

    def test_next_json_at_wait_human_stages(self):
        def check(r, stage_name):
            self.assertEqual(r.returncode, 0, f"{stage_name}: {r.stderr}")
            payload = json.loads(r.stdout)
            self.assertEqual(payload["directive"], "WAIT_HUMAN", stage_name)
            q = payload["question"]
            opts = q["options"]
            self.assertGreaterEqual(len(opts), 1, stage_name)
            self.assertLessEqual(len(opts), 4, stage_name)
            self.assertEqual(len([o for o in opts if o["recommended"]]), 1, stage_name)
            self.assertTrue(opts[0]["recommended"], stage_name)
            return payload

        payload = check(self.run_cmd("next", "--json"), "SEED/CORE_INTERVIEW")
        self.assertEqual(payload["question"]["phase"], "CORE_INTERVIEW")
        self.assertEqual(payload["artifacts"], [".prumo/core.md", ".prumo/core.json"])

        self.write_valid_core()
        payload = check(self.run_cmd("next", "--json"), "SEED/SEED_INTERVIEW")
        self.assertEqual(payload["question"]["phase"], "SEED_INTERVIEW")
        self.assertEqual(payload["artifacts"], [".prumo/artifacts/00_seed.md"])
        self.assertIn("How this loop serves the core (§1)", payload["question"]["missing_fields"])

        self.fill_seed()
        self.must_mutate("seed")
        self.fill_spec()
        self.must_mutate("advance")
        payload = check(self.run_cmd("next", "--json"), "SPEC_APPROVAL")
        self.assertEqual(payload["artifacts"], [".prumo/artifacts/01_spec.md"])
        commands = " ".join(o["command"] or "" for o in payload["question"]["options"])
        self.assertIn("approve-spec", commands)
        self.assertIn("rework", commands)

        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        payload = check(self.run_cmd("next", "--json"), "CHECK")
        self.assertEqual(
            payload["artifacts"],
            [".prumo/artifacts/01_spec.md", ".prumo/artifacts/02_evidence.md", ".prumo/artifacts/03_review.md"],
        )
        self.assertEqual(len(payload["question"]["options"]), 4)

    def test_next_json_malformed_core_stays_core_interview(self):
        (self.target / ".prumo" / "core.json").write_text("{ not json\n", encoding="utf-8")
        r = self.run_cmd("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["question"]["phase"], "CORE_INTERVIEW")
        self.assertTrue(any("invalid JSON" in e for e in payload["question"]["missing_core_fields"]))

    def test_next_json_dispatch_and_north_star(self):
        self.fill_seed()
        self.must_mutate("seed")
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertEqual(payload["role"], "specifier")
        self.assertEqual(payload["subagent_profile"], "prumo-specifier")
        prompt = payload["prompt"]
        self.assertTrue(prompt.startswith("DISPATCH_WORKER [SPEC]\n\n" + NORTH_STAR_HEADER + "\n"), prompt[:200])
        for needle in (CORE_ABOUT, CORE_SOLVES, CORE_INNERMOST, CORE_INSPIRATION,
                       CORE_INSPIRATION_WHY, CORE_ANTI,
                       f"**This loop's goal:** {SEED_GOAL}",
                       f"**How this loop serves the core:** {SEED_SERVES}",
                       f"**Expected observable outcome:** {SEED_OUTCOME}",
                       f"- docs/example.md — {SEED_REFERENCE_WHY}"):
            self.assertIn(needle, prompt)
        self.assertIn("Role: specifier", prompt)
        self.assertIn("Allowed inputs: .prumo/artifacts/00_seed.md", prompt)

    def test_north_star_injected_into_every_worker_prompt_but_not_review_inputs(self):
        self.fill_seed()
        self.must_mutate("seed")
        state = load_state(self.target)
        prompts = {}
        for stage in WORKER_STAGES:
            state["stage"] = stage
            state["awaiting_human"] = False
            write_state(self.target, state)
            payload = json.loads(self.must("next", "--json").stdout)
            prompt = payload["prompt"]
            prompts[stage] = prompt
            self.assertTrue(prompt.startswith(f"DISPATCH_WORKER [{stage}]\n\n{NORTH_STAR_HEADER}\n"), stage)
            self.assertIn(CORE_ABOUT, prompt)
        review = prompts["REVIEW"]
        self.assertIn("Inspect ONLY:", review)
        self.assertIn(".prumo/artifacts/01_spec.md", review)
        self.assertNotIn(".prumo/core.md", review)
        self.assertNotIn(".prumo/core.json", review)

    def test_north_star_empty_when_core_missing_or_malformed(self):
        self.fill_seed()
        self.must_mutate("seed")
        for mutation in ("missing", "malformed"):
            core = self.target / ".prumo" / "core.json"
            if mutation == "missing":
                core.unlink()
                (self.target / ".prumo" / "core.md").unlink()
            else:
                self.write_valid_core()
                core.write_text("{ not json\n", encoding="utf-8")
            payload = json.loads(self.must("next", "--json").stdout)
            self.assertEqual(payload["directive"], "DISPATCH_WORKER")
            self.assertNotIn("Project North Star", payload["prompt"])
            self.assertTrue(payload["prompt"].startswith("DISPATCH_WORKER [SPEC]\n\nRole: specifier"))

    def test_next_json_run_local_at_gate(self):
        self.goto_build()
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["directive"], "RUN_LOCAL")
        self.assertIn("gate", payload["command"])


class TestChainedDirectives(PrumoTestCase):
    """Every successful mutation returns a directive that matches saved state."""

    def split_chained(self, r, label):
        idx = r.stdout.find("\n{")
        self.assertGreater(idx, 0, f"{label}: no chained JSON payload in stdout:\n{r.stdout}")
        return r.stdout[:idx].rstrip("\n"), json.loads(r.stdout[idx + 1:])

    def assert_chained(self, r, label, directive=None):
        head, payload = self.split_chained(r, label)
        state = load_state(self.target)
        self.assertEqual(payload["stage"], state["stage"], label)
        self.assertEqual(payload["loop"], state["loop"], label)
        self.assertEqual(payload["bolt"], state["bolt"], label)
        self.assertIn(payload["directive"], VALID_DIRECTIVES, label)
        if directive:
            self.assertEqual(payload["directive"], directive, label)
        self.assertTrue(head, label)
        return head, payload

    def assert_text_chained(self, r, label):
        lines = r.stdout.rstrip("\n").split("\n")
        self.assertTrue(lines[0], label)
        self.assertFalse(r.stdout.lstrip().startswith("{"), label)
        next_lines = [ln for ln in lines if ln.startswith("Next: ")]
        self.assertEqual(len(next_lines), 1, f"{label}: {r.stdout}")
        return lines[0], next_lines[0]

    def test_seed_chains_specifier_dispatch(self):
        self.fill_seed()
        head, payload = self.assert_chained(self.must("seed", "--json"), "seed", "DISPATCH_WORKER")
        self.assertEqual(head, "Seed -> Spec")
        self.assertEqual(payload["stage"], "SPEC")
        self.assertEqual(payload["role"], "specifier")
        self.assertIn("DISPATCH_WORKER [SPEC]", payload["prompt"])

    def test_worker_advances_chain_the_v2_path(self):
        self.fill_seed()
        self.must_mutate("seed", "--json")
        self.fill_spec()
        head, payload = self.assert_chained(self.must("advance", "--json"), "advance/SPEC", "WAIT_HUMAN")
        self.assertEqual(head, "Spec -> Spec approval")
        head, payload = self.assert_chained(self.must("approve-spec", "--json"), "approve-spec", "DISPATCH_WORKER")
        self.assertTrue(head.startswith("Spec approval -> Build"), head)
        self.assertEqual(payload["role"], "builder")
        self.fill_bolt(1)
        head, payload = self.assert_chained(self.must("advance", "--json"), "advance/BUILD", "RUN_LOCAL")
        self.assertEqual(head, "Build -> Gate")
        self.assertIn("gate", payload["command"])
        head, payload = self.assert_chained(self.must("gate", "--json"), "gate", "DISPATCH_WORKER")
        self.assertIn("PASS, 2 file(s) sealed", head)
        self.assertEqual(payload["role"], "reviewer")
        self.fill_review("APPROVED")
        head, payload = self.assert_chained(self.must("advance", "--json"), "advance/REVIEW", "WAIT_HUMAN")
        self.assertEqual(head, "Review -> Check (APPROVED)")
        self.assertEqual(payload["stage"], "CHECK")

    def test_next_bolt_and_steer_chain(self):
        self.goto_check(planned=2)
        self.commit_all("bolt1")
        head, payload = self.assert_chained(self.must("next-bolt", "--json"), "next-bolt", "DISPATCH_WORKER")
        self.assertEqual(head, "Check -> Build (build pass 02)")
        self.assertEqual((payload["stage"], payload["bolt"]), ("BUILD", 2))
        # Return to CHECK, then steer; both directions chain the builder.
        self.fill_bolt(2)
        self.assert_chained(self.must("advance", "--json"), "advance bolt2")
        self.assert_chained(self.must("gate", "--json"), "gate bolt2")
        self.fill_review("APPROVED")
        self.assert_chained(self.must("advance", "--json"), "review bolt2")
        head, payload = self.assert_chained(
            self.must("steer", "--feedback", "tighten errors", "--json"), "steer", "DISPATCH_WORKER")
        self.assertEqual(head, "steer -> Build (human_feedback.md written)")
        self.assertEqual(payload["stage"], "BUILD")

    def test_close_loop_next_chains_seed_question(self):
        self.goto_check(planned=1)
        head, payload = self.assert_chained(
            self.must("close-loop", "--next", "--json"), "close-loop --next", "WAIT_HUMAN")
        self.assertEqual(head, "Check -> Seed (run 02)")
        self.assertEqual((payload["loop"], payload["stage"]), (2, "SEED"))
        self.assertEqual(payload["question"]["phase"], "SEED_INTERVIEW")

    def test_terminal_close_loop_chains_done(self):
        self.goto_check(planned=1)
        head, payload = self.assert_chained(self.must("close-loop", "--json"), "close-loop", "DONE")
        self.assertEqual(head, "Check -> Done")
        self.assertEqual(payload["directive"], "DONE")

    def test_reset_breaker_chains_build_dispatch(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["max_retries"] = 0
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        self.run_cmd("gate")
        self.assertTrue(load_state(self.target)["circuit_broken"])
        self.must("next")
        head, payload = self.assert_chained(self.must("reset-breaker", "--json"), "reset-breaker", "DISPATCH_WORKER")
        self.assertEqual(head, "reset-breaker -> Build (last_error.txt kept)")
        self.assertEqual(payload["stage"], "BUILD")

    def test_text_mode_keeps_confirmation_and_shows_next_step(self):
        self.fill_seed()
        head, next_line = self.assert_text_chained(self.must_mutate("seed"), "seed")
        self.assertEqual(head, "Seed -> Spec")
        self.assertEqual(next_line, "Next: Worker needed (DISPATCH_WORKER) [Spec] — role specifier")
        self.fill_spec()
        head, next_line = self.assert_text_chained(self.must("advance"), "advance/SPEC")
        self.assertEqual(head, "Spec -> Spec approval")
        self.assertTrue(next_line.startswith("Next: Decision needed (WAIT_HUMAN) — "), next_line)
        self.assertIn("approve-spec", next_line)
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        head, next_line = self.assert_text_chained(self.must_mutate("advance"), "advance/BUILD")
        self.assertEqual(head, "Build -> Gate")
        self.assertTrue(next_line.startswith("Next: Run locally (RUN_LOCAL): "), next_line)
        self.assertIn("gate", next_line)

    def test_gate_failures_print_no_chained_directive(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        self.must("next")
        r = self.run_cmd("gate", "--json")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("Next:", r.stdout)
        self.assertNotIn("\n{", r.stdout)
        self.assertEqual(load_state(self.target)["stage"], "BUILD")

    def test_unconfigured_gate_prints_no_chained_directive_and_stays_polled(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["gates"] = [{"name": "Lint", "cmd": ""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        for flags in (("--json",), ()):  # exit 4 mutates nothing, so no new poll is needed
            r = self.run_cmd("gate", *flags)
            self.assertEqual(r.returncode, 4, r.stderr)
            self.assertEqual(r.stdout.strip(), "")
        self.assertEqual(load_state(self.target)["stage"], "GATE")
        self._override_config()
        self.must("gate", "--json")

    def test_next_json_prints_exactly_one_payload(self):
        self.fill_seed()
        self.must_mutate("seed")
        r = self.must("next", "--json")
        obj, end = json.JSONDecoder().raw_decode(r.stdout)
        self.assertEqual(r.stdout[end:].strip(), "")
        self.assertEqual(obj["directive"], "DISPATCH_WORKER")

    def test_core_check_output_is_unchanged_by_json_flag(self):
        self.write_valid_core()
        expected = "core: valid — core.json complete, core.md matches the deterministic render"
        self.assertEqual(self.must("core", "--check").stdout.strip(), expected)
        self.assertEqual(self.must("core", "--check", "--json").stdout.strip(), expected)

    def test_core_render_md_json_chains_seed_question(self):
        self.write_valid_core()
        head, payload = self.assert_chained(
            self.must("core", "--render-md", "--approved-by", "Test Human", "--json"),
            "core --render-md")
        self.assertTrue(head.startswith("core: core.json stamped"), head)
        self.assertEqual((payload["stage"], payload["directive"]), ("SEED", "WAIT_HUMAN"))

    def test_core_render_md_json_without_state_file_still_succeeds(self):
        self.write_valid_core()
        (self.target / ".prumo" / "state.json").unlink()
        r = self.run_cmd("core", "--render-md", "--approved-by", "Test Human", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("core.md rendered", r.stdout)


class TestChainedDirectiveTotality(unittest.TestCase):
    """emit_chained must never turn a saved success into an error."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = prumo_core.Workspace(str(Path(self.tmp.name) / "repo"))

    def tearDown(self):
        self.tmp.cleanup()

    def _broken(self, *a, **k):
        raise RuntimeError("directive builder exploded")

    def test_emit_chained_survives_builder_exception(self):
        state = dict(prumo_core.DEFAULT_STATE)
        state["stage"] = "BUILD"
        cfg = dict(prumo_core.DEFAULT_CONFIG)
        old_build, old_line, old_args = prumo_core.build_next_json, prumo_core._one_line_directive, prumo_core._ARGS
        try:
            prumo_core.build_next_json = self._broken
            prumo_core._one_line_directive = self._broken
            for json_mode in (False, True):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    prumo_core._ARGS = argparse.Namespace(json=json_mode)
                    prumo_core.emit_chained(self.ws, state, cfg, "done")
                self.assertEqual(buf.getvalue(), "")
        finally:
            prumo_core.build_next_json = old_build
            prumo_core._one_line_directive = old_line
            prumo_core._ARGS = old_args

    def test_emit_chained_survives_builder_exit(self):
        state = dict(prumo_core.DEFAULT_STATE)
        cfg = dict(prumo_core.DEFAULT_CONFIG)
        old_build, old_args = prumo_core.build_next_json, prumo_core._ARGS
        try:
            def _exit(*a, **k):
                sys.exit(7)
            prumo_core.build_next_json = _exit
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                prumo_core._ARGS = argparse.Namespace(json=True)
                prumo_core.emit_chained(self.ws, state, cfg, "done")
            self.assertEqual(buf.getvalue(), "")
        finally:
            prumo_core.build_next_json = old_build
            prumo_core._ARGS = old_args

    def test_emit_chained_without_parsed_args_is_text(self):
        state = dict(prumo_core.DEFAULT_STATE)
        state["stage"] = "DONE"
        cfg = dict(prumo_core.DEFAULT_CONFIG)
        old_args = prumo_core._ARGS
        try:
            prumo_core._ARGS = None
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                prumo_core.emit_chained(self.ws, state, cfg, "done")
            self.assertIn("Next: Done", buf.getvalue())
        finally:
            prumo_core._ARGS = old_args


class TestChainedDirectiveTotalityInFlow(PrumoTestCase):
    def test_seed_succeeds_with_broken_directive(self):
        self.fill_seed()
        script = (
            "import importlib.util\n"
            f"spec = importlib.util.spec_from_file_location('loops_copy', r'{self.prumo_py}')\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "def boom(*a, **k):\n"
            "    raise RuntimeError('broken directive path')\n"
            "mod.build_next_json = boom\n"
            "mod.main(['seed', '--json'])\n"
        )
        env = dict(os.environ)
        env.pop("PRUMO_MODE", None)
        env["PRUMO_APPROVER"] = "Test Human"
        r = subprocess.run([sys.executable, "-c", script], cwd=self.target,
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Seed -> Spec", r.stdout)
        self.assertEqual(load_state(self.target)["stage"], "SPEC")


class TestStateVersioning(PrumoTestCase):
    STALE_PREFIX = "STALE_STATE: state_version is"

    def versions(self):
        s = load_state(self.target)
        return s["state_version"], s["last_polled_version"]

    def assert_stale(self, r, label):
        self.assertEqual(r.returncode, 1, f"{label}: {r.stdout}\n{r.stderr}")
        self.assertIn(self.STALE_PREFIX, r.stderr, label)
        self.assertIn("Run 'python .prumo/prumo.py next --json' before mutating state.", r.stderr)

    def test_default_state_declares_both_versions(self):
        self.assertEqual(prumo_core.DEFAULT_STATE["state_version"], 1)
        self.assertEqual(prumo_core.DEFAULT_STATE["last_polled_version"], 0)

    def test_fresh_install_starts_unpolled_then_next_arms_it(self):
        self.assertEqual(load_state(self.target)["last_polled_version"], 0)
        self.must("next")
        version, polled = self.versions()
        self.assertEqual(polled, version)
        self.fill_seed()
        self.must("seed")
        self.assertEqual(load_state(self.target)["stage"], "SPEC")

    def test_seed_advance_and_gate_each_increment_exactly_once(self):
        self.fill_seed()
        self.must("next")
        before, _ = self.versions()
        self.must("seed")
        self.assertEqual(self.versions()[0] - before, 1, "seed")
        self.fill_spec()
        self.must("next")
        before, _ = self.versions()
        self.must("advance")
        self.assertEqual(self.versions()[0] - before, 1, "advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must("next")
        before, _ = self.versions()
        self.must("gate")
        self.assertEqual(self.versions()[0] - before, 1, "gate")

    def test_next_status_and_core_render_do_not_increment(self):
        self.write_valid_core()
        before, _ = self.versions()
        self.must("next")
        self.must("next", "--json")
        self.must("status")
        self.assertEqual(self.versions()[0], before)
        before, _ = self.versions()
        self.must("core", "--render-md", "--approved-by", "Test Human")
        self.assertEqual(self.versions()[0], before)

    def test_text_directive_arms_the_next_mutation(self):
        self.fill_seed()
        self.must("next")
        r = self.must("seed")
        self.assertIn("Next: Worker needed (DISPATCH_WORKER) [Spec]", r.stdout)
        version, polled = self.versions()
        self.assertEqual(polled, version)
        self.fill_spec()
        self.must("advance")
        self.assertEqual(load_state(self.target)["stage"], "SPEC_APPROVAL")

    def test_unpolled_state_is_refused_then_next_rearms(self):
        self.fill_seed()
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        self.assert_stale(self.run_cmd("seed"), "seed on an unpolled state")
        self.assertEqual(load_state(self.target)["stage"], "SEED")
        self.must("next")
        self.must("seed")
        self.assertEqual(load_state(self.target)["stage"], "SPEC")

    def test_stale_refusal_precedes_stage_and_validation(self):
        state = load_state(self.target)
        state["stage"] = "SPEC"
        state["last_polled_version"] = 0
        write_state(self.target, state)
        r = self.run_cmd("approve-spec")
        self.assert_stale(r, "approve-spec in a stale SPEC")
        self.assertNotIn("invalid in stage", r.stderr)

    def test_every_mutating_command_is_stale_gated(self):
        cases = [
            (("seed",), "SEED", False),
            (("advance",), "SPEC", False),
            (("run-worker",), "BUILD", False),
            (("gate",), "GATE", False),
            (("approve-spec",), "SPEC_APPROVAL", False),
            (("amend-spec", "--reason", "x", "--approved-by", "Ana"), "BUILD", False),
            (("next-bolt", "--approved-by", "Ana"), "CHECK", False),
            (("steer", "--feedback", "x", "--approved-by", "Ana"), "CHECK", False),
            (("reset-breaker", "--approved-by", "Ana"), "BUILD", True),
            (("close-loop", "--approved-by", "Ana"), "CHECK", False),
            (("drop", "--reason", "x", "--approved-by", "Ana"), "CHECK", False),
            (("rework", "--feedback", "x", "--approved-by", "Ana"), "SPEC_APPROVAL", False),
        ]
        for args, stage, broken in cases:
            state = load_state(self.target)
            state["stage"] = stage
            state["circuit_broken"] = broken
            state["last_polled_version"] = 0
            write_state(self.target, state)
            self.assert_stale(self.run_cmd(*args), f"{args[0]} in {stage}")

    def test_read_only_commands_never_gated(self):
        self.write_valid_core()
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        for args in (("status",), ("next",), ("next", "--json"), ("doctor",), ("core", "--check"), ("core",)):
            r = self.run_cmd(*args)
            self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
            self.assertNotIn(self.STALE_PREFIX, r.stderr)

    def test_init_is_not_gated(self):
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        self.assertEqual(self.run_cmd("init").returncode, 0)

    def test_whole_loop_chains_without_extra_polls(self):
        self.fill_seed()
        self.must("next")
        self.must("seed", "--json")
        self.fill_spec(planned=1)
        self.must("advance", "--json")
        self.must("approve-spec", "--json")
        self.fill_bolt(1)
        self.must("advance", "--json")
        self.must("gate", "--json")
        self.fill_review("APPROVED")
        self.must("advance", "--json")
        self.must("close-loop", "--json")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "DONE")
        self.assertEqual(state["last_polled_version"], state["state_version"])

    def test_failed_gate_requires_a_poll_before_the_retry(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        self.must("next")
        self.assertEqual(self.run_cmd("gate").returncode, 1)
        self.fill_bolt(1)
        self.assert_stale(self.run_cmd("advance"), "advance after an unpolled failed gate")
        self.must("next")
        self.must("advance")

    def test_legacy_state_without_version_fields_is_migrated(self):
        self.fill_seed()
        sp = self.target / ".prumo" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        for key in ("state_version", "last_polled_version"):
            state.pop(key)
        sp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.assertEqual(self.run_cmd("status").returncode, 0)
        self.assertEqual(self.versions(), (1, 1))
        self.must("seed")
        self.assertEqual(load_state(self.target)["stage"], "SPEC")

    def test_migration_and_corrupt_version_fields_do_not_bump(self):
        sp = self.target / ".prumo" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        for key in ("state_version", "last_polled_version", "bolt_base", "baseline", "spec_hash"):
            state.pop(key, None)
        sp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.assertEqual(self.run_cmd("status").returncode, 0)
        self.assertEqual(self.versions(), (1, 1))
        state["state_version"] = None
        state["last_polled_version"] = "two"
        sp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.assertEqual(self.run_cmd("status").returncode, 0)
        self.assertEqual(self.versions(), (1, 1))


class TestStateVersioningUnit(unittest.TestCase):
    """The I/O layer: save_state bumps; persistence and polling do not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = prumo_core.Workspace(str(Path(self.tmp.name) / "repo"))
        self.ws.workspace.mkdir(parents=True, exist_ok=True)
        self.state = dict(prumo_core.DEFAULT_STATE)
        prumo_core.save_state(self.ws, self.state)

    def tearDown(self):
        self.tmp.cleanup()

    def on_disk(self):
        return json.loads(self.ws.state_path.read_text(encoding="utf-8"))

    def test_save_state_bumps_by_one(self):
        self.assertEqual(self.on_disk()["state_version"], 2)
        prumo_core.save_state(self.ws, self.state)
        self.assertEqual(self.on_disk()["state_version"], 3)

    def test_persist_state_does_not_bump(self):
        prumo_core._persist_state(self.ws, self.state)
        prumo_core._persist_state(self.ws, self.state)
        self.assertEqual(self.on_disk()["state_version"], 2)

    def test_mark_polled_records_without_bumping(self):
        self.state["state_version"] = 7
        self.state["last_polled_version"] = 3
        prumo_core._persist_state(self.ws, self.state)
        prumo_core.mark_polled(self.ws, self.state)
        disk = self.on_disk()
        self.assertEqual((disk["state_version"], disk["last_polled_version"]), (7, 7))

    def test_require_fresh_poll_passes_when_equal_and_dies_when_not(self):
        prumo_core.require_fresh_poll(self.ws, {"state_version": 4, "last_polled_version": 4})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                prumo_core.require_fresh_poll(self.ws, {"state_version": 4, "last_polled_version": 3})
        self.assertEqual(ctx.exception.code, prumo_core.EXIT_FAIL)
        self.assertIn("STALE_STATE: state_version is 4 (last polled 3)", err.getvalue())

    def test_load_state_does_not_bump_on_migration(self):
        self.ws.state_path.write_text(json.dumps({"loop": 1, "stage": "SEED"}, indent=2) + "\n", encoding="utf-8")
        state = prumo_core.load_state(self.ws)
        self.assertEqual((state["state_version"], state["last_polled_version"]), (1, 1))
        self.assertEqual(self.on_disk()["state_version"], 1)


# --------------------------------------------------------------------------- #
# Physical blind review (sealing)
# --------------------------------------------------------------------------- #

SEALED_DIR = Path(".prumo") / ".sealed"
EVIDENCE = Path(".prumo") / "artifacts" / "02_evidence.md"
BOLT_01 = Path(".prumo") / "artifacts" / "bolts" / "bolt_01.md"


class SealingCase(PrumoTestCase):
    def goto_review(self, planned=2):
        """Drive to a passing GATE and return (state, sealed-content digests)."""
        self.goto_build(planned=planned)
        self.must_mutate("gate")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "REVIEW")
        sealed = self.target / SEALED_DIR
        before = {
            "02_evidence.md": sha256_of(sealed / "02_evidence.md"),
            "bolt_01.md": sha256_of(sealed / "bolt_01.md"),
        }
        return state, before

    def assert_sealed(self, state):
        self.assertFalse((self.target / EVIDENCE).exists())
        self.assertFalse((self.target / BOLT_01).exists())
        self.assertTrue((self.target / SEALED_DIR / "02_evidence.md").exists())
        self.assertTrue((self.target / SEALED_DIR / "bolt_01.md").exists())
        self.assertEqual(
            sorted(e["path"] for e in state["sealed_files"]),
            sorted([BOLT_01.as_posix(), EVIDENCE.as_posix()]),
        )
        for entry in state["sealed_files"]:
            self.assertEqual(set(entry), {"path", "sealed", "sha256"})
            self.assertEqual(entry["sealed"], (SEALED_DIR / Path(entry["path"]).name).as_posix())

    def assert_unsealed(self, state, before, bolt_may_change=False):
        self.assertEqual(state["sealed_files"], [])
        self.assertFalse((self.target / SEALED_DIR).exists())
        for rel, path in (("02_evidence.md", self.target / EVIDENCE),
                          ("bolt_01.md", self.target / BOLT_01)):
            self.assertTrue(path.exists(), rel)
            if rel == "bolt_01.md" and bolt_may_change:
                # Human decisions are recorded in Section 6 after the restore;
                # that deliberate audit write is not a sealing corruption.
                self.assertIn("filled by test worker", path.read_text(encoding="utf-8"), rel)
            else:
                self.assertEqual(sha256_of(path), before[rel], rel)


class TestBlindReviewSealing(SealingCase):
    def test_default_state_declares_sealed_files(self):
        self.assertEqual(prumo_core.DEFAULT_STATE["sealed_files"], [])
        self.assertEqual(load_state(self.target).get("sealed_files"), [])

    def test_gate_pass_seals_evidence_and_bolt_report(self):
        state, before = self.goto_review()
        self.assert_sealed(state)
        self.assertEqual(
            {Path(e["path"]).name: e["sha256"] for e in state["sealed_files"]},
            before,
        )

    def test_reviewer_prompt_names_the_seal_without_widening_inputs(self):
        self.goto_review()
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["role"], "reviewer")
        prompt = payload["prompt"]
        self.assertIn("sealed in .prumo/.sealed/", prompt)
        self.assertIn("02_evidence.md", prompt)
        self.assertIn("Inspect ONLY:", prompt)
        self.assertNotIn(".prumo/.sealed", prompt.split("Note:")[0])

    def test_unseal_on_approved_restores_byte_identical(self):
        state, before = self.goto_review()
        self.assert_sealed(state)
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "CHECK")
        self.assert_unsealed(state, before)

    def test_unseal_on_blocked_routes_to_build(self):
        state, before = self.goto_review()
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assert_unsealed(state, before)

    def test_unseal_when_breaker_trips_from_review(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        state, before = self.goto_review()
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertTrue(state["circuit_broken"])
        self.assertEqual(state["stage"], "BUILD")
        self.assert_unsealed(state, before)
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("Circuit breaker tripped (CIRCUIT_BREAKER)"), r.stdout)

    def test_unseal_on_steer_and_reset_breaker(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        state, before = self.goto_review()
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        self.assertTrue(load_state(self.target)["circuit_broken"])
        self.must_mutate("steer", "--feedback", "fix the review findings")
        state = load_state(self.target)
        self.assertFalse(state["circuit_broken"])
        self.assertEqual(state["stage"], "BUILD")
        self.assert_unsealed(state, before, bolt_may_change=True)
        self.assertIn("fix the review findings",
                      (self.target / ".prumo" / "artifacts" / "human_feedback.md").read_text(encoding="utf-8"))

    def test_unseal_on_rework_is_defensive(self):
        """rework has no REVIEW route in v2, but its restore path is unconditional."""
        state, before = self.goto_review()
        state["stage"] = "SPEC_APPROVAL"
        write_state_polled(self.target, state)
        self.must_mutate("rework", "--feedback", "contract needs another pass")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "SPEC")
        self.assert_unsealed(state, before)

    def test_unseal_on_next_bolt_is_defensive(self):
        state, before = self.goto_review(planned=2)
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        sealed_dir = self.target / SEALED_DIR
        sealed_dir.mkdir(parents=True, exist_ok=True)
        (sealed_dir / "02_evidence.md").write_bytes(b"stale\n")
        state = load_state(self.target)
        state["sealed_files"] = [{
            "path": EVIDENCE.as_posix(),
            "sealed": (SEALED_DIR / "02_evidence.md").as_posix(),
            "sha256": "",
        }]
        write_state_polled(self.target, state)
        self.commit_all("bolt1")
        self.must_mutate("next-bolt")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["sealed_files"], [])
        self.assertFalse(sealed_dir.exists())

    def test_close_loop_while_sealed_archives_restored_files(self):
        state, before = self.goto_review(planned=1)
        self.assert_sealed(state)
        state["stage"] = "CHECK"
        write_state_polled(self.target, state)
        self.must_mutate("close-loop")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "DONE")
        self.assertFalse((self.target / SEALED_DIR).exists())
        hist = self.target / ".prumo" / "history" / "loop_01"
        self.assertEqual(sha256_of(hist / "02_evidence.md"), before["02_evidence.md"])
        archived_bolt = (hist / "bolts" / "bolt_01.md").read_text(encoding="utf-8")
        self.assertIn("filled by test worker", archived_bolt)
        self.assertIn("`CLOSE_LOOP`", archived_bolt)

    def test_doctor_passes_during_review_and_warns_when_seal_outlives_it(self):
        self.goto_review()
        r = self.must("doctor")
        self.assertIn("PASS  seal: 2 file(s) sealed for blind review", r.stdout)
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        r = self.must("doctor")
        self.assertIn("WARN  seal:", r.stdout)
        self.assertIn("still sealed in stage BUILD", r.stdout)

    def test_seal_dir_is_blocked_by_the_guard_in_both_modes(self):
        guard_path = self.target / ".prumo" / "hooks" / "devin_guard.py"
        spec = importlib.util.spec_from_file_location("guard_for_seal_test", guard_path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        ws = self.target / ".prumo"
        for mode in ("worker", "human"):
            env = {"PRUMO_MODE": "worker"} if mode == "worker" else {}
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                reason = guard.protected_path_reason(".prumo/.sealed/02_evidence.md", ws)
                self.assertIsNotNone(reason, mode)
                self.assertIn("sealed", reason)

    def test_installed_gitignore_covers_the_seal(self):
        text = (self.target / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".prumo/.sealed/", text)
        r = subprocess.run([sys.executable, str(INSTALL_PY), str(self.target), "--mkdir"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = (self.target / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines.count(".prumo/.sealed/"), 1)


class TestBlindReviewSealingTotality(unittest.TestCase):
    """A failed seal or restore must never lose a file or corrupt the state."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.ws = prumo_core.Workspace(str(self.root / ".prumo"))
        self.ws.artifacts_dir.mkdir(parents=True)
        self.ws.bolts_dir.mkdir(parents=True)
        self.state = dict(prumo_core.DEFAULT_STATE)
        self.state["bolt"] = 1
        self.evidence = self.ws.artifact("02_evidence.md")
        self.bolt = self.ws.bolt_path(1)
        self.evidence.write_text("# evidence\n", encoding="utf-8")
        self.bolt.write_text("# bolt 01\n", encoding="utf-8")
        self.digests = {
            "evidence": sha256_of(self.evidence),
            "bolt": sha256_of(self.bolt),
        }

    def tearDown(self):
        for p in (self.ws.sealed_dir, self.ws.bolts_dir, self.ws.artifacts_dir, self.root / ".prumo"):
            if p.exists():
                os.chmod(p, 0o755)
        self.tmp.cleanup()

    def test_missing_file_is_simply_not_sealed(self):
        self.bolt.unlink()
        self.assertEqual(prumo_core.seal_review_inputs(self.ws, self.state), 1)
        self.assertEqual([e["path"] for e in self.state["sealed_files"]],
                         [".prumo/artifacts/02_evidence.md"])
        self.assertFalse(self.evidence.exists())
        self.assertTrue((self.ws.sealed_dir / "02_evidence.md").exists())

    def test_seal_rolls_back_and_raises_when_a_move_fails(self):
        self.ws.sealed_dir.write_text("not a directory\n", encoding="utf-8")
        with self.assertRaises(OSError):
            prumo_core.seal_review_inputs(self.ws, self.state)
        self.assertEqual(self.state["sealed_files"], [])
        self.assertTrue(self.evidence.exists())
        self.assertTrue(self.bolt.exists())

    def test_seal_rolls_back_after_a_partial_move(self):
        original_move = prumo_core.shutil.move
        calls = {"n": 0}
        def flaky_move(src, dest):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated move failure")
            return original_move(src, dest)
        prumo_core.shutil.move = flaky_move
        try:
            with self.assertRaises(OSError):
                prumo_core.seal_review_inputs(self.ws, self.state)
        finally:
            prumo_core.shutil.move = original_move
        self.assertEqual(self.state["sealed_files"], [])
        self.assertEqual(sha256_of(self.evidence), self.digests["evidence"])
        self.assertEqual(sha256_of(self.bolt), self.digests["bolt"])

    def test_failed_restore_keeps_the_entry_and_the_file_then_recovers(self):
        prumo_core.seal_review_inputs(self.ws, self.state)
        os.chmod(self.ws.bolts_dir, 0o500)
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                restored, remaining = prumo_core.unseal_review_inputs(self.ws, self.state)
        finally:
            os.chmod(self.ws.bolts_dir, 0o755)
        self.assertIn("could not restore sealed file", err.getvalue())
        self.assertEqual((restored, remaining), (1, 1))
        self.assertTrue((self.ws.sealed_dir / "bolt_01.md").exists())
        restored, remaining = prumo_core.unseal_review_inputs(self.ws, self.state)
        self.assertEqual((restored, remaining), (1, 0))
        self.assertEqual(self.state["sealed_files"], [])
        self.assertEqual(sha256_of(self.bolt), self.digests["bolt"])

    def test_unseal_is_idempotent_and_tolerant(self):
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, self.state), (0, 0))
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, {}), (0, 0))
        prumo_core.seal_review_inputs(self.ws, self.state)
        prumo_core.unseal_review_inputs(self.ws, self.state)
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, self.state), (0, 0))
        self.assertEqual(sha256_of(self.evidence), self.digests["evidence"])

    def test_unseal_on_exit_never_raises(self):
        prumo_core.seal_review_inputs(self.ws, self.state)
        original = prumo_core.unseal_review_inputs
        prumo_core.unseal_review_inputs = lambda ws, state: (_ for _ in ()).throw(RuntimeError("simulated"))
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                prumo_core.unseal_on_exit(self.ws, self.state)
        finally:
            prumo_core.unseal_review_inputs = original
        self.assertIn("could not unseal review files", err.getvalue())
        self.assertEqual(len(self.state["sealed_files"]), 2)

    def test_entry_shape_round_trips_through_json(self):
        prumo_core.seal_review_inputs(self.ws, self.state)
        round_tripped = json.loads(json.dumps(self.state))
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, round_tripped), (2, 0))
        self.assertEqual(round_tripped["sealed_files"], [])


class TestBlindReviewSealingUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.ws = prumo_core.Workspace(str(self.root / ".prumo"))
        self.ws.artifacts_dir.mkdir(parents=True)
        self.ws.bolts_dir.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sealed_dir_is_under_the_workspace(self):
        self.assertEqual(self.ws.sealed_dir, self.root / ".prumo" / ".sealed")

    def test_rel_round_trip(self):
        target = self.ws.artifact("02_evidence.md")
        rel = prumo_core._rel_to_root(self.ws, target)
        self.assertEqual(rel, ".prumo/artifacts/02_evidence.md")
        self.assertEqual(prumo_core._resolve_rel(self.ws, rel), target)

    def test_review_seal_targets_are_the_evidence_and_this_bolts_report(self):
        pairs = prumo_core.review_seal_targets(self.ws, 3)
        self.assertEqual([name for _, name in pairs], ["02_evidence.md", "bolt_03.md"])
        self.assertEqual(pairs[1][0], self.ws.bolt_path(3))

    def test_sealing_nothing_clears_the_record(self):
        state = dict(prumo_core.DEFAULT_STATE)
        state["sealed_files"] = [{"path": "x", "sealed": "y", "sha256": ""}]
        self.assertEqual(prumo_core.seal_review_inputs(self.ws, state), 0)
        self.assertEqual(state["sealed_files"], [])


if __name__ == "__main__":
    unittest.main()
