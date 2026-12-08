"""Prumo unittest suite.

Uses only Python standard-library modules; subprocesses drive the installed harness.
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
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PY = REPO_ROOT / "install.py"
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"

_spec = importlib.util.spec_from_file_location("prumo_core_for_tests", CORE_PY)
prumo_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prumo_core)

ARTIFACT_FILES = [
    "00_seed.md", "01_sinais.md", "02_prototype_log.md", "03_intent.md",
    "04_spec.md", "05_evidence.md", "06_review.md", "07_release.md",
    "08_medicoes.md", "09_next_loop.md",
]

FIRST_DEFAULT_CONSTRAINT = (
    "Never modify .prumo/artifacts/04_spec.md after human approval."
)

# The North Star block every dispatch prompt opens with (prumo_core.build_north_star_block).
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
SEED_REFERENCE_WHY = "shows the scanner which constraints matter."

ALL_STAGES = ["SCAN", "PROTOTYPE", "SPEC", "BUILD", "REVIEW", "PUBLISH", "MEASURE"]


def load_state(target):
    with open(target / ".prumo" / "state.json", "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_state(target, state):
    p = target / ".prumo" / "state.json"
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")


def write_state_polled(target, state):
    """Hand-edit state.json the way the machine would, keeping it non-stale.

    State versioning refuses a mutation the orchestrator has not observed
    (`last_polled_version != state_version`). Tests that fabricate a stage must
    also record the poll, exactly as `next` would, so the fabricated state is
    legitimately reachable instead of tripping the stale-state guard.
    """
    state["last_polled_version"] = state.get("state_version", 1)
    write_state(target, state)


class PrumoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "repo"
        # Install
        r = subprocess.run(
            [sys.executable, str(INSTALL_PY), str(self.target), "--mkdir"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            self.fail(f"install failed: {r.stderr}")
        self.prumo_py = self.target / ".prumo" / "prumo.py"
        # Override config.json gates with cheap sys.executable -c commands
        self._override_config()
        # Set up a git repo with a base commit (B2 scope_check needs this).
        subprocess.run(["git", "init", "-q"], cwd=self.target, capture_output=True)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", "add", "-A"],
            cwd=self.target, capture_output=True,
        )
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", "base"],
            cwd=self.target, capture_output=True,
        )
        # Collect stderr across the whole test for set_field warning checks
        self._all_stderr = []
        # Incrementing counter so each fill call writes distinct content
        # (the A1 baseline check rejects identical rewrites on a retry).
        self._fill_counter = 0

    def tearDown(self):
        self.tmp.cleanup()

    def _override_config(self):
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        py = shlex.quote(sys.executable)
        cfg["gates"] = [
            {"name": "Lint", "cmd": f"{py} -c \"print('lint ok')\""},
            {"name": "Tests", "cmd": f"{py} -c \"print('tests ok')\""},
            {"name": "Build", "cmd": f"{py} -c \"print('build ok')\""},
        ]
        cfg["plugins"] = []
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")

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
        """Run a command that is expected to succeed (exit 0)."""
        r = self.run_cmd(*args, env_extra=env_extra)
        if r.returncode != 0:
            self.fail(
                f"command {args!r} exited {r.returncode}\n"
                f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
            )
        return r

    def must_mutate(self, *args, env_extra=None):
        """Run a state-mutating command, polling first for isolation.

        A chained text directive now records the poll too (the human saw it),
        so polling here is belt-and-braces: each mutation starts from a state
        the orchestrator has observed, whatever the previous command printed.
        """
        if "--json" not in args:
            self.must("next")
        return self.must(*args, env_extra=env_extra)

    def mutate_sequence(self, *calls):
        """Run several mutating commands, polling before each (or chaining).

        Each element is a tuple of command arguments.
        """
        for call in calls:
            self.must_mutate(*call)

    # --- artifact writers (start from the SEEDED real template text) --------

    def _seeded_template(self, name):
        """Read the seeded artifact (loop-substituted template) from .prumo/artifacts/."""
        p = self.target / ".prumo" / "artifacts" / name
        return p.read_text(encoding="utf-8")

    def _bolt_template(self, bolt):
        """Read .prumo/templates/bolt_template.md and substitute loop/bolt numbers."""
        tpl = (self.target / ".prumo" / "templates" / "bolt_template.md").read_text(encoding="utf-8")
        # mimic prumo.py substitution
        tpl = tpl.replace("loop_01", "loop_01")
        tpl = tpl.replace("bolt_01", f"bolt_{bolt:02d}")
        return tpl

    def write_artifact(self, name, content):
        p = self.target / ".prumo" / "artifacts" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(content)

    def _marker(self):
        """Return a distinct marker line per call (for the A1 baseline check)."""
        self._fill_counter += 1
        return f"<!-- filled by test worker #{self._fill_counter} -->"

    def write_valid_core(self):
        """Write a complete core.json, render core.md, and verify the pair.

        The core is a precondition for every seed command. Tests use the real
        `core --render-md` path rather than hand-writing core.md so the pair
        is guaranteed to satisfy the deterministic-drift check.
        """
        data = {
            "project": "Prumo test project",
            "written_at": "",
            "approved_by": "",
            "last_revised": "",
            "about": CORE_ABOUT,
            "solves": CORE_SOLVES,
            "innermost_core": CORE_INNERMOST,
            "inspirations": [
                {
                    "name": CORE_INSPIRATION,
                    "what": "Small tools composed through explicit inputs and outputs.",
                    "why": CORE_INSPIRATION_WHY,
                    "take": "Prefer deterministic handoffs and plain-text artifacts.",
                    "leave": "Do not copy shell-specific implementation details.",
                }
            ],
            "anti_inspirations": [
                {
                    "refuses": CORE_ANTI,
                    "because": "Direction belongs to the human; the machine only enforces the process.",
                }
            ],
        }
        core_json = self.target / ".prumo" / "core.json"
        core_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        # A fresh workspace is unpolled: poll once so the render is reachable.
        self.must("next")
        self.must("core", "--render-md", "--approved-by", "Test Human")
        self.must("core", "--check")

    def fill_seed(self):
        # Every seed command is core-gated; make that precondition explicit in
        # the harness instead of weakening the enforcement.
        self.write_valid_core()
        text = self._seeded_template("00_seed.md")
        # Fill all five C4 requirements so `seed` doesn't refuse: the core
        # link, problem, user, references with their why, and outcome. Use
        # direct text replacement since these are bullet-list fields, not
        # sign-off fields that set_field can find.
        text = text.replace(
            "- **How this loop serves the core:** ",
            f"- **How this loop serves the core:** {SEED_SERVES}",
            1,
        )
        text = text.replace(
            "- **Core Problem / Goal:** ",
            f"- **Core Problem / Goal:** {SEED_GOAL}",
            1,
        )
        text = text.replace(
            "- **Primary User:** ",
            "- **Primary User:** End user.",
            1,
        )
        text = re.sub(
            r"^- \*\*Reference 1:\*\*.*$",
            f"- **Reference 1:** docs/example.md — *why:* {SEED_REFERENCE_WHY}",
            text,
            count=1,
            flags=re.M,
        )
        text = text.replace(
            "- **Observable Outcome:**",
            f"- **Observable Outcome:** {SEED_OUTCOME}",
            1,
        )
        problems = prumo_core.seed_missing_fields(text)
        self.assertEqual(problems, [], f"test harness seed fill must be non-vacuous: {problems}")
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("00_seed.md", text)

    def fill_sinais(self):
        text = self._seeded_template("01_sinais.md")
        # Replace placeholder option titles with real ones (C3 check needs 2+ real titles).
        text = text.replace("### Option A: `<Short Candidate Title>`", "### Option A: `First`")
        text = text.replace("### Option B: `<Short Candidate Title>`", "### Option B: `Second`")
        text = text.replace("### Option C: `<Short Candidate Title>`", "### Option C: `Third`")
        if "### Option A:" not in text:
            marker = "## 4. Scope Candidates"
            if marker in text:
                insert = (
                    "\n### Option A: `First`\n- desc\n\n"
                    "### Option B: `Second`\n- desc\n"
                )
                text = text.replace(marker, marker + insert, 1)
        # C3 check: Recommended Option must name an existing option.
        text = text.replace(
            "- **Recommended Option:** `PENDING`",
            "- **Recommended Option:** `Option A`",
            1,
        )
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("01_sinais.md", text)

    def fill_prototype_log(self):
        text = self._seeded_template("02_prototype_log.md")
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("02_prototype_log.md", text)
        loop = load_state(self.target)["loop"]
        proto = self.target / ".prumo" / "prototypes" / f"loop_{loop:02d}"
        proto.mkdir(parents=True, exist_ok=True)
        (proto / "variant_a.txt").write_text("prototype content", encoding="utf-8")

    def fill_intent(self):
        text = self._seeded_template("03_intent.md")
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("03_intent.md", text)

    def fill_spec(self):
        text = self._seeded_template("04_spec.md")
        # Replace Section 3 (Acceptance Criteria) with real rows that pass B3 lint:
        # methods UNIT_TEST/GATE_CMD/DIFF_AUDIT, Target Bolt Bolt 01/02/All Bolts,
        # no subjective words, no placeholders.
        sec3_old_start = text.find("## 3. Binary Acceptance Criteria")
        sec3_old_end = text.find("## 4. Bolt Execution Plan")
        sec3 = (
            "## 3. Binary Acceptance Criteria (`AC-*`)\n"
            "<!-- Every criterion must be objectively verifiable as PASS or FAIL. -->\n\n"
            "| ID | Requirement Statement | Verification Method | Target Bolt |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| `AC-01` | Core module initializes and exits with code `0`. | `UNIT_TEST` | `Bolt 01` |\n"
            "| `AC-02` | Lint command exits with code `0`. | `GATE_CMD` | `Bolt 01` |\n"
            "| `AC-03` | Feature module initializes and exits with code `0`. | `UNIT_TEST` | `Bolt 02` |\n"
            "| `AC-04` | No items from 03_intent.md Section 3 appear in git diff. | `DIFF_AUDIT` | `All Bolts` |\n\n"
        )
        text = text[:sec3_old_start] + sec3 + text[sec3_old_end:]
        # Replace Section 4 (Bolt Execution Plan) with real allowed-file lists.
        sec4_old_start = text.find("## 4. Bolt Execution Plan")
        sec4_old_end = text.find("## 5. Dependency & Gate Enforcement Rules")
        sec4 = (
            "## 4. Bolt Execution Plan (Incremental Production Slices)\n"
            "<!-- Each Bolt must be small enough to implement, gate-check, and blind-review in a single worker pass. -->\n\n"
            "### `Bolt 01`: `Foundation & Core Logic`\n"
            "- **Objective:** Build the core module.\n"
            "- **Files Allowed to Create/Modify:**\n"
            "  - `src/app.py`\n"
            "- **Required Tests:** Unit test for app module.\n"
            "- **Acceptance Criteria Satisfied:** `AC-01`, `AC-02`\n\n"
            "### `Bolt 02`: `Feature module`\n"
            "- **Objective:** Build the feature module.\n"
            "- **Files Allowed to Create/Modify:**\n"
            "  - `src/feature/`\n"
            "- **Required Tests:** Unit test for feature module.\n"
            "- **Acceptance Criteria Satisfied:** `AC-03`, `AC-04`\n\n"
        )
        text = text[:sec4_old_start] + sec4 + text[sec4_old_end:]
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("04_spec.md", text)

    def fill_bolt(self, bolt=1):
        text = self._bolt_template(bolt)
        text = text + "\n" + self._marker() + "\n"
        bp = self.target / ".prumo" / "artifacts" / "bolts" / f"bolt_{bolt:02d}.md"
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_text(text, encoding="utf-8")
        # Simulate the builder writing only the allowed source files for this bolt.
        self.write_builder_files(bolt)

    def write_builder_files(self, bolt=1):
        """Write only the allowed source files for the given bolt."""
        if bolt == 1:
            (self.target / "src").mkdir(parents=True, exist_ok=True)
            (self.target / "src" / "app.py").write_text("# app module\n", encoding="utf-8")
        elif bolt == 2:
            (self.target / "src" / "feature").mkdir(parents=True, exist_ok=True)
            (self.target / "src" / "feature" / "__init__.py").write_text("# feature\n", encoding="utf-8")

    def commit_all(self, msg="build"):
        """Commit all changes so the next bolt's scope check only sees new work."""
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", "add", "-A"],
            cwd=self.target, capture_output=True,
        )
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@e", "commit", "-qm", msg],
            cwd=self.target, capture_output=True,
        )

    def fill_review(self, status="APPROVED"):
        # 06 needs the STATUS line on line 1; start from template then prepend
        text = self._seeded_template("06_review.md")
        # replace the first line (STATUS: PENDING ...) with the desired status
        lines = text.split("\n")
        lines[0] = f"STATUS: {status}"
        self.write_artifact("06_review.md", "\n".join(lines))

    def fill_release(self):
        text = self._seeded_template("07_release.md")
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("07_release.md", text)

    def fill_medicoes(self):
        text = self._seeded_template("08_medicoes.md")
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("08_medicoes.md", text)

    def fill_next_loop(self):
        text = self._seeded_template("09_next_loop.md")
        text = text + "\n" + self._marker() + "\n"
        self.write_artifact("09_next_loop.md", text)

    # --- helpers to drive the happy path ----------------------------------

    def goto_build(self):
        """Drive SEED -> BUILD (bolt 1) via the happy path, returning state."""
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")  # SCAN -> CHOOSE_SCOPE
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")  # PROTOTYPE -> PROTO_CHECK
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")  # SPEC -> SPEC_APPROVAL
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")  # BUILD -> GATE
        # A plain mutation leaves the orchestrator unpolled. Poll once here so
        # callers start from an observed GATE — the reachable orchestrator state.
        self.must("next")
        return load_state(self.target)

    def assert_no_set_field_warnings(self):
        """Assert no command's stderr in the whole flow contains 'set_field'."""
        combined = "\n".join(self._all_stderr)
        self.assertNotIn(
            "set_field", combined,
            f"a set_field warning (missing label) appeared in stderr:\n{combined}",
        )


class TestLoopsFlow(PrumoTestCase):

    def test_full_happy_path_loop(self):
        # After install, bolt_template.md lives at .prumo/templates/bolt_template.md
        # and NOT under .prumo/templates/artifacts/
        self.assertTrue(
            (self.target / ".prumo" / "templates" / "bolt_template.md").exists(),
            "bolt_template.md must exist at .prumo/templates/bolt_template.md",
        )
        self.assertFalse(
            (self.target / ".prumo" / "templates" / "artifacts" / "bolt_template.md").exists(),
            "bolt_template.md must NOT exist under .prumo/templates/artifacts/",
        )

        # Drive SEED -> SPEC_APPROVAL with artifact assertions along the way.
        # must_mutate polls (`next`) before each plain mutation: state versioning
        # refuses a mutation the orchestrator has not observed.
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")  # SCAN -> CHOOSE_SCOPE
        self.must_mutate("choose", "--option", "A")
        # 01_sinais Section 5 contains **Selected Option:** `Option A`
        sinais = (self.target / ".prumo" / "artifacts" / "01_sinais.md").read_text(encoding="utf-8")
        self.assertIn("**Selected Option:** `Option A`", sinais)
        self.fill_prototype_log()
        self.must_mutate("advance")  # PROTOTYPE -> PROTO_CHECK
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        # 02 log contains **Decision:** `LOCKED`
        proto_log = (self.target / ".prumo" / "artifacts" / "02_prototype_log.md").read_text(encoding="utf-8")
        self.assertIn("**Decision:** `LOCKED`", proto_log)
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")  # SPEC -> SPEC_APPROVAL
        self.must_mutate("approve-spec")
        state = load_state(self.target)
        # 04_spec contains both digest lines with the state spec_hash
        spec = (self.target / ".prumo" / "artifacts" / "04_spec.md").read_text(encoding="utf-8")
        self.assertIn(f"**Frozen SHA-256:** `{state['spec_hash']}`", spec)
        self.assertIn(f"**Spec SHA-256 Digest:** `{state['spec_hash']}`", spec)
        self.fill_bolt(1)
        # next in BUILD contains DISPATCH_WORKER [BUILD] and the first default worker_constraint
        self.must_mutate("advance")  # BUILD -> GATE
        # back up to BUILD to inspect the BUILD prompt: set stage back to BUILD
        st = load_state(self.target)
        st["stage"] = "BUILD"
        write_state_polled(self.target, st)
        r = self.must("next")
        self.assertIn("DISPATCH_WORKER [BUILD]", r.stdout)
        self.assertIn(FIRST_DEFAULT_CONSTRAINT, r.stdout)
        # Every dispatch prompt opens with the project North Star (the core is
        # valid here — fill_seed wrote it).
        self.assertIn(NORTH_STAR_HEADER, r.stdout)
        self.assertIn(CORE_ABOUT, r.stdout)
        # restore GATE for the rest of the flow
        st["stage"] = "GATE"
        write_state_polled(self.target, st)

        # GATE
        self.must_mutate("gate")
        # REVIEW -> APPROVED
        self.fill_review("APPROVED")
        self.must_mutate("advance")  # REVIEW -> BOLT_CHECK
        # finish-build
        self.must_mutate("finish-build")  # BOLT_CHECK -> PUBLISH
        self.fill_release()
        self.must_mutate("advance")  # PUBLISH -> DEPLOY_CONFIRM
        self.must_mutate("confirm-deploy", "--tag", "v0.1.0")
        # 07 contains **Release Status:** `DEPLOYED` and the tag
        rel = (self.target / ".prumo" / "artifacts" / "07_release.md").read_text(encoding="utf-8")
        self.assertIn("**Release Status:** `DEPLOYED`", rel)
        self.assertIn("`v0.1.0`", rel)
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("advance")  # MEASURE -> CLOSE_LOOP
        self.must_mutate("close-loop", "--next")
        state = load_state(self.target)
        self.assertEqual(state["loop"], 2)
        self.assertEqual(state["stage"], "SEED")
        # history archive
        self.assertTrue((self.target / ".prumo" / "history" / "loop_01" / "04_spec.md").exists())
        self.assertTrue((self.target / ".prumo" / "history" / "loop_01" / "prototypes").exists())
        # history/loop_01/bolts/bolt_01.md exists
        self.assertTrue(
            (self.target / ".prumo" / "history" / "loop_01" / "bolts" / "bolt_01.md").exists(),
            "history/loop_01/bolts/bolt_01.md should exist",
        )
        # the core that governed the loop is archived beside state.json, and
        # the live core survives the close (copied, never moved)
        hist = self.target / ".prumo" / "history" / "loop_01"
        for name in ("core.md", "core.json"):
            self.assertEqual(
                (hist / name).read_bytes(),
                (self.target / ".prumo" / name).read_bytes(),
                f"history/loop_01/{name} must match the live core",
            )
        self.assertTrue((self.target / ".prumo" / "core.md").exists())
        self.assertTrue((self.target / ".prumo" / "core.json").exists())
        # freshly seeded 00_seed.md contains loop_02
        seed_text = (self.target / ".prumo" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        self.assertIn("loop_02", seed_text)
        # no set_field warnings against the real templates in the whole flow
        self.assert_no_set_field_warnings()

    def test_fail_fast_refine_and_pivot(self):
        # drive to PROTO_CHECK
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")  # PROTOTYPE -> PROTO_CHECK
        # refine
        self.must_mutate("proto", "--action", "refine", "--notes", "try X")
        state = load_state(self.target)
        self.assertEqual(state["proto_round"], 2)
        self.assertEqual(state["stage"], "PROTOTYPE")
        # 02 log gained a REFINE row
        log_text = (self.target / ".prumo" / "artifacts" / "02_prototype_log.md").read_text(encoding="utf-8")
        self.assertIn("`REFINE`", log_text)
        # re-fill prototype log + file, advance to PROTO_CHECK again
        self.fill_prototype_log()
        self.must_mutate("advance")
        # pivot
        self.must_mutate("proto", "--action", "pivot", "--notes", "switch to Y")
        state = load_state(self.target)
        self.assertEqual(state["proto_round"], 3)
        # 02 log gained a PIVOT row
        log_text = (self.target / ".prumo" / "artifacts" / "02_prototype_log.md").read_text(encoding="utf-8")
        self.assertIn("`PIVOT`", log_text)
        # pivot archive exists, sandbox empty
        pivot_dir = self.target / ".prumo" / "prototypes" / "_pivots" / "loop_01_round_02"
        self.assertTrue(pivot_dir.exists(), "pivot archive should exist")
        self.assertTrue(any(p.is_file() for p in pivot_dir.iterdir()), "archived file present")
        sandbox = self.target / ".prumo" / "prototypes" / "loop_01"
        self.assertTrue(sandbox.exists())
        self.assertEqual(list(sandbox.iterdir()), [], "sandbox should be empty after pivot")
        # then lock
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant B")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "SPEC")
        self.assert_no_set_field_warnings()

    def test_multi_bolt_and_human_steer(self):
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")  # -> BOLT_CHECK
        # commit bolt 1's work so bolt 2's scope check only sees new work
        self.commit_all("bolt1")
        # next-bolt
        self.must_mutate("next-bolt")
        state = load_state(self.target)
        self.assertEqual(state["bolt"], 2)
        self.assertEqual(state["stage"], "BUILD")
        # fill bolt 2, advance, gate, review approved, then steer
        self.fill_bolt(2)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")  # -> BOLT_CHECK
        self.must_mutate("steer", "--feedback", "tighten error handling")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        fb = self.target / ".prumo" / "artifacts" / "human_feedback.md"
        self.assertTrue(fb.exists())
        self.assertIn("tighten error handling", fb.read_text(encoding="utf-8"))
        # bolt_02.md Section 6 has `STEER` after steer
        bolt2 = (self.target / ".prumo" / "artifacts" / "bolts" / "bolt_02.md").read_text(encoding="utf-8")
        self.assertIn("`STEER`", bolt2)
        self.assert_no_set_field_warnings()

    def test_spec_tamper_blocks_gate(self):
        self.goto_build()
        # tamper with 04_spec.md
        spec = self.target / ".prumo" / "artifacts" / "04_spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\n<!-- tamper -->\n", encoding="utf-8")
        # gate cmd writes a marker file if it runs
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        marker = self.target / "marker.txt"
        py = shlex.quote(sys.executable)
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"open('{shlex.quote(str(marker))}','w').write('x')\""}]
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 2, f"expected tamper exit 2, got {r.returncode}: {r.stderr}")
        self.assertFalse(marker.exists(), "gate command must NOT run on tamper (marker should be absent)")
        # stage is still GATE after the exit-2 gate
        state = load_state(self.target)
        self.assertEqual(state["stage"], "GATE", "stage must remain GATE after tamper")

    def test_circuit_breaker_and_reset(self):
        # configure a failing gate
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        py = shlex.quote(sys.executable)
        cfg["max_retries"] = 2
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
        self.goto_build()
        # A failing gate still mutates state (retries / routing to BUILD), so
        # each attempt is an orchestrator step: poll, then run.
        # failure 1
        self.must("next")
        self.run_cmd("gate")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["retries"], 1)
        self.assertFalse(state["circuit_broken"])
        self.fill_bolt(1)
        self.must_mutate("advance")
        # failure 2
        self.must("next")
        self.run_cmd("gate")
        state = load_state(self.target)
        self.assertEqual(state["retries"], 2)
        self.assertFalse(state["circuit_broken"])
        self.fill_bolt(1)
        self.must_mutate("advance")
        # failure 3 -> breaker trips
        self.must("next")
        r = self.run_cmd("gate")
        state = load_state(self.target)
        self.assertTrue(state["circuit_broken"], "circuit_broken should be true after 3rd failure")
        self.assertEqual(state["stage"], "BUILD")
        # next prints CIRCUIT_BREAKER
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("Circuit breaker tripped (CIRCUIT_BREAKER)"), f"expected the breaker, got: {r.stdout!r}")
        # reset-breaker (next above already polled the tripped state)
        self.must("reset-breaker")
        state = load_state(self.target)
        self.assertFalse(state["circuit_broken"])
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["retries"], 0)
        # next starts with DISPATCH_WORKER
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("Worker needed (DISPATCH_WORKER)"), f"expected a worker dispatch, got: {r.stdout!r}")

    def test_blind_review_blocked_routes_to_build(self):
        self.goto_build()
        self.must_mutate("gate")
        # write STATUS: BLOCKED
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        le = self.target / ".prumo" / "artifacts" / "last_error.txt"
        self.assertTrue(le.exists(), "last_error.txt should be written on BLOCKED review")
        self.assertIn("STATUS: BLOCKED", le.read_text(encoding="utf-8"))

    def test_worker_mode_refuses_next(self):
        # PRUMO_MODE=worker makes next exit 3 (status is allowed)
        r = self.run_cmd("next", env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 3, f"expected exit 3, got {r.returncode}: {r.stderr}")
        # status is allowed even in worker mode
        r = self.run_cmd("status", env_extra={"PRUMO_MODE": "worker"})
        self.assertEqual(r.returncode, 0, f"status should be allowed in worker mode: {r.stderr}")

    def test_next_after_install_prints_wait_human(self):
        # fresh install: the first instruction is the core interview, because
        # `seed` refuses until the core validates. Text mode must not send the
        # user to the seed first (it did, and seed bounced them). The text
        # opens with one bearings line, then the question with its why.
        r = self.run_cmd("next")
        lines = r.stdout.splitlines()
        self.assertEqual(
            lines[0],
            "run 01 · Seed (stage 1/16) · build pass 01 · attempt 1 of 3",
            f"expected the bearings line first, got: {lines[0] if lines else ''!r}",
        )
        self.assertEqual(
            lines[1],
            "Decision needed (WAIT_HUMAN): Define the project core first (CORE_INTERVIEW).",
            f"expected the core interview second, got: {lines[1:2]!r}",
        )
        self.assertIn("core --init", r.stdout)

    def test_full_second_loop_archives(self):
        # complete loop 1
        self.goto_build()
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.commit_all("bolt1")
        self.must_mutate("finish-build")
        self.fill_release()
        self.must_mutate("advance")
        self.must_mutate("confirm-deploy", "--tag", "v1")
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("advance")
        self.must_mutate("close-loop", "--next")
        self.assertTrue((self.target / ".prumo" / "history" / "loop_01" / "04_spec.md").exists())
        # complete loop 2 as well (helpers write loop_01 paths in prototypes; the
        # artifact templates are re-seeded for loop 2 so text fills still apply)
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        self.commit_all("loop2-bolt1")
        self.must_mutate("finish-build")
        self.fill_release()
        self.must_mutate("advance")
        self.must_mutate("confirm-deploy", "--tag", "v2")
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("advance")
        self.must_mutate("close-loop")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "DONE")
        self.assertTrue(
            (self.target / ".prumo" / "history" / "loop_02" / "04_spec.md").exists(),
            "history/loop_02/ must exist after the second close-loop",
        )
        r = self.run_cmd("next")
        self.assertIn("Done", r.stdout)

    def test_next_json_at_wait_human_stages(self):
        def check_json(r, stage_name):
            self.assertEqual(r.returncode, 0, f"{stage_name}: next --json failed: {r.stderr}")
            payload = json.loads(r.stdout)
            self.assertEqual(payload["directive"], "WAIT_HUMAN", f"{stage_name}: {payload['directive']}")
            q = payload["question"]
            self.assertIsNotNone(q, f"{stage_name}: no question")
            opts = q["options"]
            self.assertGreaterEqual(len(opts), 1, f"{stage_name}: no options")
            self.assertLessEqual(len(opts), 4, f"{stage_name}: >4 options")
            recs = [o for o in opts if o["recommended"]]
            self.assertEqual(len(recs), 1, f"{stage_name}: exactly one recommended, got {len(recs)}")
            self.assertTrue(opts[0]["recommended"], f"{stage_name}: recommended must be first")
            for o in opts:
                if o["command"]:
                    self.assertIn("{approver}", o["command"], f"{stage_name}: command lacks approver placeholder")
            return payload

        # SEED, phase A: a fresh install has no valid core, so the machine
        # asks for the core interview before even mentioning 00_seed.md.
        r = self.run_cmd("next", "--json")
        payload = check_json(r, "SEED/CORE_INTERVIEW")
        self.assertEqual(payload["question"]["phase"], "CORE_INTERVIEW")
        self.assertEqual(payload["artifacts"], [".prumo/core.md", ".prumo/core.json"])
        self.assertTrue(payload["question"]["missing_core_fields"])

        # SEED, phase B: once the core validates, the same stage asks the seed
        # interview question and reports the seed's own missing fields.
        self.write_valid_core()
        r = self.run_cmd("next", "--json")
        payload = check_json(r, "SEED/SEED_INTERVIEW")
        self.assertEqual(payload["question"]["phase"], "SEED_INTERVIEW")
        self.assertEqual(payload["artifacts"], [".prumo/artifacts/00_seed.md"])
        self.assertIn("How this loop serves the core (§1)", payload["question"]["missing_fields"])
        self.assertTrue(
            any(e.startswith("References (§4):") for e in payload["question"]["missing_fields"]),
            payload["question"]["missing_fields"],
        )

        # CHOOSE_SCOPE (every mutation polls first: a plain mutation leaves the
        # orchestrator unpolled and the following one would be refused).
        self.fill_seed()
        self.must_mutate("seed")
        self.fill_sinais()
        self.must_mutate("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "CHOOSE_SCOPE")
        # PROTO_CHECK
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "PROTO_CHECK")
        # SPEC_APPROVAL
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "SPEC_APPROVAL")
        # BOLT_CHECK
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must_mutate("gate")
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "BOLT_CHECK")
        # DEPLOY_CONFIRM
        self.commit_all("b1")
        self.must_mutate("finish-build")
        self.fill_release()
        self.must_mutate("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "DEPLOY_CONFIRM")
        # CLOSE_LOOP
        self.must_mutate("confirm-deploy", "--tag", "v1")
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "CLOSE_LOOP")

    def test_next_json_malformed_core_stays_core_interview(self):
        # A malformed core.json must never traceback `next --json`; the machine
        # reports Phase A with the parse error as orchestrator-actionable data.
        (self.target / ".prumo" / "core.json").write_text("{ not json\n", encoding="utf-8")
        r = self.run_cmd("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        self.assertEqual(payload["question"]["phase"], "CORE_INTERVIEW")
        self.assertTrue(
            any("invalid JSON" in e for e in payload["question"]["missing_core_fields"]),
            payload["question"]["missing_core_fields"],
        )

    def test_next_json_dispatch(self):
        # SCAN: DISPATCH_WORKER with role and profile
        self.fill_seed()
        self.must("seed")
        r = self.run_cmd("next", "--json")
        payload = json.loads(r.stdout)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertEqual(payload["role"], "scanner")
        self.assertEqual(payload["subagent_profile"], "prumo-scanner")
        self.assertIn("DISPATCH_WORKER [SCAN]", payload["prompt"])
        # The North Star is the first thing the worker reads, right after the
        # header line and its blank line.
        self.assertTrue(
            payload["prompt"].startswith(
                "DISPATCH_WORKER [SCAN]\n\n" + NORTH_STAR_HEADER + "\n"),
            payload["prompt"][:200],
        )
        self.assertIn(CORE_ABOUT, payload["prompt"])
        # ...and the stage lines survive unchanged after it.
        self.assertIn("Role: scanner", payload["prompt"])
        self.assertIn(
            "Allowed inputs: .prumo/artifacts/00_seed.md + existing codebase",
            payload["prompt"],
        )

    def test_next_json_dispatch_without_core_has_no_north_star(self):
        # R4: a workspace with no core (an install made mid-loop) still
        # dispatches, and its prompt carries no North Star and no stray lines.
        self.fill_seed()
        self.must("seed")
        (self.target / ".prumo" / "core.json").unlink()
        (self.target / ".prumo" / "core.md").unlink()
        r = self.run_cmd("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertNotIn("Project North Star", payload["prompt"])
        self.assertTrue(
            payload["prompt"].startswith("DISPATCH_WORKER [SCAN]\n\nRole: scanner"),
            payload["prompt"][:200],
        )

    def test_north_star_injected_into_every_stage_prompt(self):
        # The block reaches all seven workers — it is the first thing each
        # reads, and it carries the core plus this loop's seed fields.
        self.fill_seed()
        self.must("seed")
        state = load_state(self.target)
        prompts = {}
        for stage in ALL_STAGES:
            state["stage"] = stage
            state["awaiting_human"] = False
            write_state(self.target, state)
            r = self.run_cmd("next", "--json")
            self.assertEqual(r.returncode, 0, f"{stage}: {r.stderr}")
            prompt = json.loads(r.stdout)["prompt"]
            prompts[stage] = prompt
            self.assertTrue(
                prompt.startswith(f"DISPATCH_WORKER [{stage}]\n\n{NORTH_STAR_HEADER}\n"),
                f"{stage}: North Star must follow the header: {prompt[:200]!r}",
            )
            for needle in (CORE_ABOUT, CORE_SOLVES, CORE_INNERMOST,
                           CORE_INSPIRATION, CORE_INSPIRATION_WHY,
                           CORE_ANTI,
                           f"**This loop's goal:** {SEED_GOAL}",
                           f"**How this loop serves the core:** {SEED_SERVES}",
                           f"**Expected observable outcome:** {SEED_OUTCOME}",
                           f"**Loop references and why:**\n- docs/example.md — {SEED_REFERENCE_WHY}"):
                self.assertIn(needle, prompt, f"{stage}: missing {needle!r}")
        # Deterministic: the same state renders the same prompt.
        state["stage"] = "BUILD"
        write_state(self.target, state)
        again = json.loads(self.run_cmd("next", "--json").stdout)["prompt"]
        self.assertEqual(again, prompts["BUILD"])

    def test_north_star_does_not_widen_review_inputs(self):
        # The North Star is injected context, never a file-access grant.
        self.fill_seed()
        self.must("seed")
        state = load_state(self.target)
        state["stage"] = "REVIEW"
        state["awaiting_human"] = False
        write_state(self.target, state)
        prompt = json.loads(self.run_cmd("next", "--json").stdout)["prompt"]
        self.assertIn("Inspect ONLY:", prompt)
        self.assertIn("and .prumo/artifacts/04_spec.md", prompt)
        self.assertNotIn(".prumo/core.md", prompt)
        self.assertNotIn(".prumo/core.json", prompt)

    def test_north_star_empty_when_core_malformed(self):
        # R4: a malformed core degrades to no block instead of crashing `next`.
        self.fill_seed()
        self.must("seed")
        (self.target / ".prumo" / "core.json").write_text("{ not json\n", encoding="utf-8")
        state = load_state(self.target)
        state["stage"] = "SPEC"
        state["awaiting_human"] = False
        write_state(self.target, state)
        r = self.run_cmd("next", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        prompt = json.loads(r.stdout)["prompt"]
        self.assertNotIn("Project North Star", prompt)
        self.assertTrue(prompt.startswith("DISPATCH_WORKER [SPEC]\n\nRole: specifier"), prompt[:200])

    def test_next_json_run_local(self):
        # GATE with configured gates: RUN_LOCAL
        self.goto_build()
        r = self.run_cmd("next", "--json")
        payload = json.loads(r.stdout)
        self.assertEqual(payload["directive"], "RUN_LOCAL")
        self.assertIn("gate", payload["command"])


VALID_DIRECTIVES = {"WAIT_HUMAN", "DISPATCH_WORKER", "RUN_LOCAL", "CIRCUIT_BREAKER", "DONE"}


class TestChainedDirectives(PrumoTestCase):
    """Every mutating command returns the next directive in the same call.

    The payload must agree with the saved state, so the orchestrator can act on
    it without a second round-trip to `next`.
    """

    def split_chained(self, r, label):
        """Split '<confirmation>\\n\\n<json>' into (confirmation, payload)."""
        idx = r.stdout.find("\n{")
        self.assertGreater(idx, 0, f"{label}: no chained JSON payload in stdout:\n{r.stdout}")
        head = r.stdout[:idx].rstrip("\n")
        payload = json.loads(r.stdout[idx + 1:])
        self.assertIsInstance(payload, dict, f"{label}: payload must be a JSON object")
        return head, payload

    def assert_chained(self, r, label, directive=None):
        """The payload must be a valid directive matching the saved state."""
        head, payload = self.split_chained(r, label)
        state = load_state(self.target)
        self.assertEqual(
            payload["stage"], state["stage"],
            f"{label}: payload stage {payload['stage']} != state stage {state['stage']}",
        )
        self.assertIn(payload["directive"], VALID_DIRECTIVES, f"{label}: {payload['directive']}")
        if directive is not None:
            self.assertEqual(payload["directive"], directive, f"{label}: {payload['directive']}")
        self.assertTrue(head, f"{label}: the confirmation line must be preserved")
        return head, payload

    def assert_text_chained(self, r, label):
        """Text mode: the confirmation line survives and the next step is printed."""
        lines = r.stdout.rstrip("\n").split("\n")
        self.assertTrue(lines[0], f"{label}: confirmation line missing:\n{r.stdout}")
        self.assertFalse(r.stdout.lstrip().startswith("{"), f"{label}: text mode printed JSON:\n{r.stdout}")
        next_lines = [ln for ln in lines if ln.startswith("Next: ")]
        self.assertEqual(len(next_lines), 1, f"{label}: expected one 'Next:' line:\n{r.stdout}")
        return lines[0], next_lines[0]

    def test_seed_chains_scan_dispatch(self):
        self.fill_seed()
        r = self.must("seed", "--json")
        head, payload = self.assert_chained(r, "seed", "DISPATCH_WORKER")
        self.assertEqual(head, "Seed -> Scan")
        self.assertEqual(payload["stage"], "SCAN")
        self.assertEqual(payload["role"], "scanner")
        self.assertIn("DISPATCH_WORKER [SCAN]", payload["prompt"])

    def test_advance_chains_wait_human_at_every_stage(self):
        # Only the first command polls: every --json success chains, so each
        # advance below is reachable without a separate `next`. In text mode the
        # poll is not recorded (the orchestrator got a summary, not a directive).
        self.fill_seed()
        self.must_mutate("seed", "--json")
        # SCAN -> CHOOSE_SCOPE
        self.fill_sinais()
        head, payload = self.assert_chained(self.must("advance", "--json"), "advance/SCAN", "WAIT_HUMAN")
        self.assertEqual(head, "Scan -> Choose scope")
        # PROTOTYPE -> PROTO_CHECK
        self.assert_chained(self.must("choose", "--option", "A", "--json"), "choose")
        self.fill_prototype_log()
        self.assert_chained(self.must("advance", "--json"), "advance/PROTOTYPE", "WAIT_HUMAN")
        # SPEC -> SPEC_APPROVAL
        self.assert_chained(
            self.must("proto", "--action", "lock", "--variant", "Variant A", "--json"), "proto")
        self.fill_intent()
        self.fill_spec()
        self.assert_chained(self.must("advance", "--json"), "advance/SPEC", "WAIT_HUMAN")
        # BUILD -> GATE is a local run, not a worker
        self.assert_chained(self.must("approve-spec", "--json"), "approve-spec")
        self.fill_bolt(1)
        self.assert_chained(self.must("advance", "--json"), "advance/BUILD", "RUN_LOCAL")
        # REVIEW -> BOLT_CHECK
        self.assert_chained(self.must("gate", "--json"), "gate")
        self.fill_review("APPROVED")
        self.assert_chained(self.must("advance", "--json"), "advance/REVIEW", "WAIT_HUMAN")

    def test_choose_and_proto_chain_worker_dispatch(self):
        # Chain end to end: only the first command needs a poll — every
        # --json success hands the next step in-band, so nothing goes stale.
        self.fill_seed()
        self.must_mutate("seed", "--json")
        self.fill_sinais()
        self.assert_chained(self.must("advance", "--json"), "advance")
        head, payload = self.assert_chained(
            self.must("choose", "--option", "A", "--json"), "choose", "DISPATCH_WORKER")
        self.assertEqual(head, "Choose scope -> Prototype (Option A)")
        self.assertEqual(payload["role"], "prototyper")
        self.fill_prototype_log()
        self.assert_chained(self.must("advance", "--json"), "advance")
        head, payload = self.assert_chained(
            self.must("proto", "--action", "lock", "--variant", "Variant A", "--json"),
            "proto lock", "DISPATCH_WORKER")
        self.assertEqual(head, "Prototype check -> Spec")
        self.assertEqual(payload["role"], "specifier")

    def test_approve_spec_chains_build_dispatch(self):
        self.goto_build()
        state = load_state(self.target)
        state["stage"] = "SPEC_APPROVAL"
        write_state_polled(self.target, state)
        head, payload = self.assert_chained(
            self.must("approve-spec", "--json"), "approve-spec", "DISPATCH_WORKER")
        self.assertTrue(head.startswith("Spec approval -> Build"))
        self.assertEqual(payload["stage"], "BUILD")
        self.assertEqual(payload["role"], "builder")

    def test_build_stage_commands_chain(self):
        """gate (pass), next-bolt and steer all chain the next directive."""
        self.goto_build()
        head, payload = self.assert_chained(self.must("gate", "--json"), "gate", "DISPATCH_WORKER")
        # Session 10: the confirmation names how many files were sealed for
        # blind review (05_evidence.md + bolts/bolt_01.md).
        self.assertEqual(head, "Gate -> Review (PASS, 2 file(s) sealed for blind review)")
        self.assertEqual(payload["role"], "reviewer")
        self.fill_review("APPROVED")
        self.assert_chained(self.must("advance", "--json"), "advance")
        self.commit_all("bolt1")
        head, payload = self.assert_chained(self.must("next-bolt", "--json"), "next-bolt", "DISPATCH_WORKER")
        self.assertEqual(head, "Build pass check -> Build (build pass 02)")
        self.assertEqual(payload["bolt"], 2)
        self.assertEqual(payload["role"], "builder")
        # steer is also a BUILD-stage command (from BOLT_CHECK)
        state = load_state(self.target)
        state["stage"] = "BOLT_CHECK"
        write_state_polled(self.target, state)
        head, payload = self.assert_chained(self.must("steer", "--feedback", "x", "--json"), "steer")
        self.assertEqual(head, "steer -> Build (human_feedback.md written)")
        self.assertEqual(payload["stage"], "BUILD")

    def test_tail_commands_chain(self):
        """finish-build, rework, confirm-deploy, close-loop all chain."""
        # Every step chains (--json), so one poll at the start carries the
        # whole tail — that is exactly what the versioning is meant to allow.
        self.goto_build()
        self.assert_chained(self.must("gate", "--json"), "gate")
        self.fill_review("APPROVED")
        self.assert_chained(self.must("advance", "--json"), "advance")
        self.commit_all("bolt1")
        self.assert_chained(self.must("finish-build", "--json"), "finish-build", "DISPATCH_WORKER")
        self.fill_release()
        self.assert_chained(self.must("advance", "--json"), "advance")
        head, payload = self.assert_chained(
            self.must("rework", "--feedback", "thin release notes", "--json"), "rework", "DISPATCH_WORKER")
        self.assertTrue(head.startswith("Deploy confirm -> Publish (rework:"))
        self.fill_release()
        self.assert_chained(self.must("advance", "--json"), "advance")
        self.assert_chained(self.must("confirm-deploy", "--tag", "v1", "--json"),
                            "confirm-deploy", "DISPATCH_WORKER")
        self.fill_medicoes()
        self.fill_next_loop()
        self.assert_chained(self.must("advance", "--json"), "advance")
        head, payload = self.assert_chained(self.must("close-loop", "--json"), "close-loop", "DONE")
        self.assertEqual(head, "Close run -> Done")

    def test_close_loop_next_chains_seed_question(self):
        self.goto_build()
        self.assert_chained(self.must("gate", "--json"), "gate")
        self.fill_review("APPROVED")
        self.assert_chained(self.must("advance", "--json"), "advance")
        self.commit_all("bolt1")
        self.assert_chained(self.must("finish-build", "--json"), "finish-build")
        self.fill_release()
        self.assert_chained(self.must("advance", "--json"), "advance")
        self.assert_chained(self.must("confirm-deploy", "--tag", "v1", "--json"), "confirm-deploy")
        self.fill_medicoes()
        self.fill_next_loop()
        self.assert_chained(self.must("advance", "--json"), "advance")
        head, payload = self.assert_chained(
            self.must("close-loop", "--next", "--json"), "close-loop --next", "WAIT_HUMAN")
        self.assertEqual(head, "Close run -> Seed (run 02)")
        self.assertEqual(payload["loop"], 2)
        self.assertIsNotNone(payload["question"])

    def test_reset_breaker_chains_build_dispatch(self):
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        py = shlex.quote(sys.executable)
        cfg["max_retries"] = 0
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
        self.goto_build()
        # the first failure exceeds max_retries=0 and trips the breaker. A
        # failed gate mutates state (it trips the breaker) without chaining, so
        # the orchestrator must observe the trip before steering out of it.
        self.run_cmd("gate")
        state = load_state(self.target)
        self.assertTrue(state["circuit_broken"], "breaker should be tripped")
        self.must("next")
        head, payload = self.assert_chained(
            self.must("reset-breaker", "--json"), "reset-breaker", "DISPATCH_WORKER")
        self.assertEqual(head, "reset-breaker -> Build (last_error.txt kept)")
        self.assertEqual(payload["stage"], "BUILD")

    def test_text_mode_keeps_confirmation_and_shows_next_step(self):
        self.fill_seed()
        r = self.must_mutate("seed")
        head, next_line = self.assert_text_chained(r, "seed")
        self.assertEqual(head, "Seed -> Scan")
        self.assertEqual(next_line, "Next: Worker needed (DISPATCH_WORKER) [Scan] — role scanner")
        # a WAIT_HUMAN next step names the recommended command
        self.fill_sinais()
        r = self.must_mutate("advance")
        head, next_line = self.assert_text_chained(r, "advance")
        self.assertEqual(head, "Scan -> Choose scope")
        self.assertTrue(next_line.startswith("Next: Decision needed (WAIT_HUMAN) — "), next_line)
        self.assertIn("choose --option A", next_line)
        # a RUN_LOCAL next step names the command to run
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        head, next_line = self.assert_text_chained(self.must_mutate("advance"), "advance/BUILD")
        self.assertEqual(head, "Build -> Gate")
        self.assertIn("gate", next_line)
        self.assertTrue(next_line.startswith("Next: Run locally (RUN_LOCAL): "), next_line)

    def test_gate_failure_prints_no_chained_directive(self):
        """A gate that cannot run (exit 4) must not chain anything."""
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        cfg["gates"] = [{"name": "Lint", "cmd": ""}]
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
        self.goto_build()
        for flags in (("--json",), ()):
            # exit 4 does not mutate state, so it does not consume the poll:
            # the retry needs no extra `next` (proven by the second iteration
            # and by the passing gate below).
            r = self.run_cmd("gate", *flags)
            self.assertEqual(r.returncode, 4, f"gate should exit 4: {r.stderr}")
            self.assertEqual(r.stdout.strip(), "", f"gate failure must print no directive: {r.stdout!r}")
        self.assertEqual(load_state(self.target)["stage"], "GATE")
        self._override_config()
        self.must("gate", "--json")

    def test_gate_failure_retry_prints_no_chained_directive(self):
        """A gate that fails (exit 1) must not chain anything either."""
        cfg_path = self.target / ".prumo" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        py = shlex.quote(sys.executable)
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
        self.goto_build()
        self.must("next")
        r = self.run_cmd("gate", "--json")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("{", r.stdout, f"failed gate must print no payload: {r.stdout!r}")
        self.assertNotIn("Next:", r.stdout)
        self.assertEqual(load_state(self.target)["stage"], "BUILD")

    def test_next_json_prints_exactly_one_payload(self):
        self.fill_seed()
        self.must_mutate("seed")
        r = self.must("next", "--json")
        obj, end = json.JSONDecoder().raw_decode(r.stdout)
        self.assertEqual(r.stdout[end:].strip(), "", f"next --json printed more than one payload: {r.stdout!r}")
        self.assertEqual(obj["directive"], "DISPATCH_WORKER")

    def test_core_check_output_unchanged(self):
        self.write_valid_core()
        r = self.must("core", "--check")
        self.assertEqual(
            r.stdout.strip(),
            "core: valid — core.json complete, core.md matches the deterministic render",
        )
        # --json is accepted but a read-only check still chains nothing
        r = self.must("core", "--check", "--json")
        self.assertEqual(
            r.stdout.strip(),
            "core: valid — core.json complete, core.md matches the deterministic render",
        )

    def test_core_render_md_json_chains_seed_question(self):
        self.write_valid_core()
        # re-render with --json: the stamp mutates state files, so it chains
        r = self.must("core", "--render-md", "--approved-by", "Test Human", "--json")
        head, payload = self.assert_chained(r, "core --render-md")
        self.assertTrue(head.startswith("core: core.json stamped"), head)
        self.assertEqual(payload["stage"], "SEED")
        self.assertEqual(payload["directive"], "WAIT_HUMAN")
        # text mode keeps the historical one-line output: no chained summary
        r = self.must("core", "--render-md", "--approved-by", "Test Human")
        self.assertEqual(len(r.stdout.strip().split("\n")), 1, r.stdout)
        self.assertNotIn("Next:", r.stdout)

    def test_core_render_md_json_without_state_file_still_succeeds(self):
        """A workspace with no state.json must not fail a successful render."""
        self.write_valid_core()
        (self.target / ".prumo" / "state.json").unlink()
        r = self.run_cmd("core", "--render-md", "--approved-by", "Test Human", "--json")
        self.assertEqual(r.returncode, 0, f"render must still succeed:\n{r.stdout}\n{r.stderr}")
        self.assertIn("core.md rendered", r.stdout)
        self.assertNotIn("Next:", r.stdout)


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
        old_build = prumo_core.build_next_json
        old_line = prumo_core._one_line_directive
        old_args = prumo_core._ARGS
        try:
            prumo_core.build_next_json = self._broken
            prumo_core._one_line_directive = self._broken
            for json_mode in (False, True):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    prumo_core._ARGS = argparse.Namespace(json=json_mode)
                    prumo_core.emit_chained(self.ws, state, cfg, "done")
                self.assertEqual(buf.getvalue(), "", "a broken builder must print nothing")
        finally:
            prumo_core.build_next_json = old_build
            prumo_core._one_line_directive = old_line
            prumo_core._ARGS = old_args

    def test_emit_chained_survives_builder_exit(self):
        """A builder that calls sys.exit must not kill an already-saved command."""
        state = dict(prumo_core.DEFAULT_STATE)
        state["stage"] = "BUILD"
        cfg = dict(prumo_core.DEFAULT_CONFIG)
        old_build = prumo_core.build_next_json
        old_args = prumo_core._ARGS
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
        """Called outside main() (no _ARGS), it degrades to text, never crashes."""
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
    """The real command still succeeds when the directive path is broken."""

    def test_seed_succeeds_with_broken_directive(self):
        self.fill_seed()
        # Run the installed copy's main() in-process with a broken builder, so
        # the command itself has to survive the failure.
        script = (
            "import runpy, sys\n"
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
        r = subprocess.run(
            [sys.executable, "-c", script],
            cwd=self.target, capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 0, f"seed must still succeed:\n{r.stdout}\n{r.stderr}")
        self.assertIn("Seed -> Scan", r.stdout)
        self.assertEqual(load_state(self.target)["stage"], "SCAN")


class TestStateVersioning(PrumoTestCase):
    """Monotonic state versioning and stale-state rejection.

    state_version bumps once per state mutation; last_polled_version records
    the version the orchestrator last observed (`next`, or a chained --json
    directive). A mutation the orchestrator has not observed is refused.
    """

    STALE_PREFIX = "STALE_STATE: state_version is"

    def versions(self):
        s = load_state(self.target)
        return s["state_version"], s["last_polled_version"]

    def assert_stale(self, r, label):
        self.assertEqual(r.returncode, 1, f"{label}: expected exit 1:\n{r.stdout}\n{r.stderr}")
        self.assertIn(self.STALE_PREFIX, r.stderr, f"{label}: {r.stderr!r}")
        self.assertIn(
            "Run 'python .prumo/prumo.py next --json' before mutating state.", r.stderr,
            f"{label}: {r.stderr!r}",
        )

    # --- the two fields ----------------------------------------------------

    def test_default_state_declares_both_versions(self):
        self.assertEqual(prumo_core.DEFAULT_STATE["state_version"], 1)
        self.assertEqual(prumo_core.DEFAULT_STATE["last_polled_version"], 0)

    def test_fresh_install_starts_unpolled_then_next_arms_it(self):
        # A fresh workspace starts with last_polled_version 0: the first `next`
        # is required before anything may mutate state.
        self.assertEqual(load_state(self.target)["last_polled_version"], 0)
        r = self.run_cmd("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        version, polled = self.versions()
        self.assertEqual(polled, version)
        # ...and the first mutating command works after that poll.
        self.fill_seed()
        self.must("seed")
        self.assertEqual(load_state(self.target)["stage"], "SCAN")

    # --- one command, one increment ---------------------------------------

    def test_seed_advance_and_gate_each_increment_exactly_once(self):
        self.fill_seed()
        self.must("next")
        before, _ = self.versions()
        self.must("seed")
        after, _ = self.versions()
        self.assertEqual(after - before, 1, "seed must bump state_version by exactly 1")

        self.fill_sinais()
        self.must("next")
        before, _ = self.versions()
        self.must("advance")
        after, _ = self.versions()
        self.assertEqual(after - before, 1, "advance must bump state_version by exactly 1")

        # Drive the rest of the path with plain mutations (each polled first).
        self.must_mutate("choose", "--option", "A")
        self.fill_prototype_log()
        self.must_mutate("advance")
        self.must_mutate("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must_mutate("advance")
        self.must_mutate("approve-spec")
        self.fill_bolt(1)
        self.must_mutate("advance")
        self.must("next")
        before, _ = self.versions()
        self.must("gate")
        after, _ = self.versions()
        self.assertEqual(after - before, 1, "gate must bump state_version by exactly 1")

    def test_every_mutating_command_increments_once(self):
        """One command = one increment, for each command in the machine."""
        self.fill_seed()
        self.must("next")
        steps = []
        before, _ = self.versions()
        self.must("seed")
        steps.append(("seed", before, self.versions()[0]))
        self.fill_sinais()
        self.must("next")
        before = self.versions()[0]
        self.must("advance")
        steps.append(("advance", before, self.versions()[0]))
        for args in (
            ("choose", "--option", "A"),
        ):
            self.must("next")
            before = self.versions()[0]
            self.must(*args)
            steps.append((args[0], before, self.versions()[0]))
        self.fill_prototype_log()
        self.must("next")
        before = self.versions()[0]
        self.must("advance")
        steps.append(("advance(PROTOTYPE)", before, self.versions()[0]))
        self.must("next")
        before = self.versions()[0]
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        steps.append(("proto", before, self.versions()[0]))
        self.fill_intent()
        self.fill_spec()
        self.must("next")
        before = self.versions()[0]
        self.must("advance")
        steps.append(("advance(SPEC)", before, self.versions()[0]))
        self.must("next")
        before = self.versions()[0]
        self.must("approve-spec")
        steps.append(("approve-spec", before, self.versions()[0]))
        self.fill_bolt(1)
        self.must("next")
        before = self.versions()[0]
        self.must("advance")
        steps.append(("advance(BUILD)", before, self.versions()[0]))
        self.must("next")
        before = self.versions()[0]
        self.must("gate")
        steps.append(("gate", before, self.versions()[0]))
        for label, before, after in steps:
            self.assertEqual(after - before, 1, f"{label}: {before} -> {after} (expected +1)")

    def test_next_and_core_render_do_not_increment(self):
        self.fill_seed()
        before, _ = self.versions()
        self.must("next")
        self.must("next", "--json")
        self.must("status")
        self.assertEqual(self.versions()[0], before, "polling and reading must not bump the version")
        # core --render-md writes the core files, not the state machine.
        before, _ = self.versions()
        self.must("core", "--render-md", "--approved-by", "Test Human")
        self.assertEqual(self.versions()[0], before, "core render must not bump the version")

    # --- stale rejection ---------------------------------------------------

    def test_text_directive_arms_the_next_mutation(self):
        """A printed directive is a poll: the next mutation runs without `next`."""
        self.fill_seed()
        self.must("next")
        r = self.must("seed")  # no --json: the human got the next step in text
        self.assertIn("Next: Worker needed (DISPATCH_WORKER) [Scan]", r.stdout)
        version, polled = self.versions()
        self.assertEqual((version, polled), (version, version),
                         "a printed directive must record the poll")
        # the very next mutation is allowed: no manual poll in between
        self.fill_sinais()
        self.must("advance")
        self.assertEqual(load_state(self.target)["stage"], "CHOOSE_SCOPE")

    def test_unpolled_state_is_refused(self):
        """The guard still refuses a state the orchestrator never observed."""
        self.fill_seed()
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        r = self.run_cmd("seed")
        self.assert_stale(r, "seed on an unpolled state")
        self.assertEqual(load_state(self.target)["stage"], "SEED")
        # `next` re-arms it
        self.must("next")
        self.assertEqual(self.versions()[1], self.versions()[0])
        self.must("seed")
        self.assertEqual(load_state(self.target)["stage"], "SCAN")

    def test_stale_refusal_precedes_stage_and_validation(self):
        """The stale guard runs before any stage or artifact validation."""
        state = load_state(self.target)
        state["stage"] = "SCAN"
        state["last_polled_version"] = 0
        write_state(self.target, state)
        # `choose` is valid in CHOOSE_SCOPE, but SCAN is the current stage:
        # without the guard this would report a stage error.
        r = self.run_cmd("choose", "--option", "A")
        self.assert_stale(r, "choose in a stale SCAN")
        self.assertNotIn("invalid in stage", r.stderr)

    def test_every_mutating_command_is_gated(self):
        """Each mutating command refuses a stale state before doing anything.

        `core --render-md` is deliberately exempt: the core is the human's
        file, not machine state, so a human may render it before the first
        `next` (see cmd_core).
        """
        cases = [
            (("seed",), "SEED"),
            (("choose", "--option", "A"), "CHOOSE_SCOPE"),
            (("proto", "--action", "lock"), "PROTO_CHECK"),
            (("approve-spec",), "SPEC_APPROVAL"),
            (("advance",), "SCAN"),
            (("gate",), "GATE"),
            (("next-bolt",), "BOLT_CHECK"),
            (("steer", "--feedback", "x"), "BOLT_CHECK"),
            (("finish-build",), "BOLT_CHECK"),
            (("confirm-deploy",), "DEPLOY_CONFIRM"),
            (("reset-breaker",), "BUILD"),
            (("close-loop",), "CLOSE_LOOP"),
            (("rework", "--feedback", "x"), "SPEC_APPROVAL"),
        ]
        for args, stage in cases:
            state = load_state(self.target)
            state["stage"] = stage
            state["circuit_broken"] = False
            state["last_polled_version"] = 0  # never observed
            write_state(self.target, state)
            r = self.run_cmd(*args)
            self.assert_stale(r, f"{args[0]} in {stage}")

    def test_read_only_commands_never_gated(self):
        self.write_valid_core()  # so `core --check` has a core to validate
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        for args in (("status",), ("next",), ("next", "--json"), ("doctor",),
                     ("core", "--check"), ("core",)):
            r = self.run_cmd(*args)
            self.assertEqual(r.returncode, 0, f"{args}: read-only must not be gated:\n{r.stderr}")
            self.assertNotIn(self.STALE_PREFIX, r.stderr, f"{args}: {r.stderr!r}")

    def test_init_is_not_gated(self):
        state = load_state(self.target)
        state["last_polled_version"] = 0
        write_state(self.target, state)
        r = self.run_cmd("init")
        self.assertEqual(r.returncode, 0, f"init creates the workspace and must not be gated: {r.stderr}")

    # --- chaining keeps working -------------------------------------------

    def test_chained_seed_then_advance_both_succeed(self):
        """Session 8 chaining survives: a --json success records the poll."""
        self.fill_seed()
        self.must("next")
        r = self.must("seed", "--json")
        self.assertIn("Seed -> Scan", r.stdout)
        version, polled = self.versions()
        self.assertEqual(polled, version, "a chained directive must record the poll")
        self.fill_sinais()
        r = self.must("advance", "--json")  # no `next` in between
        self.assertIn("Scan -> Choose scope", r.stdout)

    def test_whole_loop_chains_without_extra_polls(self):
        """From one poll, --json carries the loop: nothing goes stale."""
        self.fill_seed()
        self.must("next")
        self.must("seed", "--json")
        self.fill_sinais()
        self.must("advance", "--json")
        self.must("choose", "--option", "A", "--json")
        self.fill_prototype_log()
        self.must("advance", "--json")
        self.must("proto", "--action", "lock", "--variant", "Variant A", "--json")
        self.fill_intent()
        self.fill_spec()
        self.must("advance", "--json")
        self.must("approve-spec", "--json")
        self.fill_bolt(1)
        self.must("advance", "--json")
        self.must("gate", "--json")
        self.assertEqual(load_state(self.target)["stage"], "REVIEW")
        version, polled = self.versions()
        self.assertEqual(polled, version)

    def test_text_mode_records_the_poll(self):
        """A text-mode run prints the directive, so the poll is recorded."""
        self.fill_seed()
        self.must("next")
        version, polled = self.versions()
        self.must("seed")
        new_version, new_polled = self.versions()
        self.assertEqual(new_version, version + 1)
        self.assertEqual(new_polled, new_version,
                         "a printed text directive must record the poll")

    def test_gate_that_cannot_run_does_not_consume_the_poll(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["gates"] = [{"name": "Lint", "cmd": ""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        for _ in range(2):
            r = self.run_cmd("gate", "--json")
            self.assertEqual(r.returncode, 4, r.stderr)
            self.assertNotIn(self.STALE_PREFIX, r.stderr, "exit 4 must not trip the stale guard")

    def test_failed_gate_requires_a_poll_before_the_retry(self):
        """A failed gate mutates state, so the orchestrator must observe it."""
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        py = shlex.quote(sys.executable)
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.goto_build()
        self.must("next")
        r = self.run_cmd("gate")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(load_state(self.target)["stage"], "BUILD")
        self.fill_bolt(1)
        r = self.run_cmd("advance")
        self.assert_stale(r, "advance after an unpolled failed gate")
        self.must("next")
        self.must("advance")

    # --- backward compatibility -------------------------------------------

    def test_legacy_state_without_version_fields_is_migrated(self):
        self.fill_seed()
        sp = self.target / ".prumo" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        for key in ("state_version", "last_polled_version"):
            state.pop(key)
        sp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        # an existing install is not punished for upgrading: both initialize to 1
        r = self.run_cmd("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.versions(), (1, 1), "a legacy workspace is not stale")
        self.assertIn("state_version", sp.read_text(encoding="utf-8"))
        self.assertIn("last_polled_version", sp.read_text(encoding="utf-8"))
        r = self.run_cmd("next")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.versions(), (1, 1))
        # and a mutating command works immediately (no stale refusal)
        self.must("core", "--render-md", "--approved-by", "Test Human")
        self.must("seed")
        self.assertEqual(load_state(self.target)["stage"], "SCAN")

    def test_migration_does_not_bump_state_version(self):
        """Filling in missing keys is not a state transition."""
        sp = self.target / ".prumo" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        init_version = state["state_version"]
        for key in ("state_version", "last_polled_version", "bolt_base", "baseline", "spec_hash"):
            state.pop(key)
        sp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        r = self.run_cmd("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            self.versions(), (1, 1),
            f"the migration re-save must not increment (init left {init_version})",
        )

    def test_corrupt_version_fields_are_reinitialized(self):
        # A state.json that carries the fields but with unusable values (e.g.
        # truncated by an editor) is treated as legacy: both reset to 1.
        sp = self.target / ".prumo" / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8"))
        state["state_version"] = None
        state["last_polled_version"] = "two"
        sp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        r = self.run_cmd("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.versions(), (1, 1))


class TestStateVersioningUnit(unittest.TestCase):
    """The I/O layer: save_state bumps, _persist_state and mark_polled do not."""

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
        self.assertEqual(self.on_disk()["state_version"], 2)  # 1 from DEFAULT_STATE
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
        self.assertEqual(disk["last_polled_version"], 7)
        self.assertEqual(disk["state_version"], 7, "mark_polled must not bump state_version")

    def test_require_fresh_poll_passes_when_equal_and_dies_when_not(self):
        fresh = {"state_version": 4, "last_polled_version": 4}
        prumo_core.require_fresh_poll(self.ws, fresh)  # no exit
        stale = {"state_version": 4, "last_polled_version": 3}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                prumo_core.require_fresh_poll(self.ws, stale)
        self.assertEqual(ctx.exception.code, prumo_core.EXIT_FAIL)
        self.assertEqual(
            err.getvalue().strip(),
            "error: STALE_STATE: state_version is 4 (last polled 3). "
            "Run 'python .prumo/prumo.py next --json' before mutating state.",
        )

    def test_require_fresh_poll_defaults_when_fields_absent(self):
        # Absent fields read as version 1 / polled 0 — the fresh-install default.
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit):
                prumo_core.require_fresh_poll(self.ws, {})

    def test_load_state_does_not_bump_on_migration(self):
        self.ws.state_path.write_text(
            json.dumps({"loop": 1, "stage": "SEED"}, indent=2) + "\n", encoding="utf-8"
        )
        state = prumo_core.load_state(self.ws)
        self.assertEqual((state["state_version"], state["last_polled_version"]), (1, 1))
        self.assertEqual(self.on_disk()["state_version"], 1)


# --------------------------------------------------------------------------- #
# Session 10: physical blind review (sealing)
# --------------------------------------------------------------------------- #

SEALED_DIR = Path(".prumo") / ".sealed"
EVIDENCE = Path(".prumo") / "artifacts" / "05_evidence.md"
BOLT_01 = Path(".prumo") / "artifacts" / "bolts" / "bolt_01.md"


def sha256_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SealingCase(PrumoTestCase):
    """Shared helpers: drive to a passing GATE and inspect the seal."""

    def goto_review(self):
        """Drive to GATE, run the passing gate, return (state, hashes).

        The hashes are taken *after* the gate: a passing gate rewrites
        05_evidence.md, and the seal records the bytes it actually moved.
        """
        self.goto_build()
        self.must_mutate("gate")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "REVIEW", "a passing gate must enter REVIEW")
        sealed_dir = self.target / SEALED_DIR
        before = {
            "05_evidence.md": sha256_of(sealed_dir / "05_evidence.md"),
            "bolt_01.md": sha256_of(sealed_dir / "bolt_01.md"),
        }
        return state, before

    def assert_sealed(self, state):
        """Both files are absent from artifacts/ and present in .sealed/."""
        self.assertFalse((self.target / EVIDENCE).exists(),
                         "05_evidence.md must be absent during REVIEW")
        self.assertFalse((self.target / BOLT_01).exists(),
                         "bolts/bolt_01.md must be absent during REVIEW")
        self.assertTrue((self.target / SEALED_DIR / "05_evidence.md").exists())
        self.assertTrue((self.target / SEALED_DIR / "bolt_01.md").exists())
        self.assertEqual(
            sorted(e["path"] for e in state["sealed_files"]),
            sorted([BOLT_01.as_posix(), EVIDENCE.as_posix()]),
        )
        for entry in state["sealed_files"]:
            self.assertEqual(set(entry), {"path", "sealed", "sha256"},
                             f"unexpected sealed_files entry shape: {entry}")
            self.assertEqual(entry["sealed"], (SEALED_DIR / Path(entry["path"]).name).as_posix())

    def assert_unsealed(self, state, before):
        """Both files are back at their original paths, byte-identical."""
        self.assertEqual(state["sealed_files"], [], "sealed_files must be cleared")
        self.assertFalse((self.target / SEALED_DIR).exists(), ".prumo/.sealed/ must be removed")
        for rel, digest in (("05_evidence.md", before["05_evidence.md"]),
                            ("bolt_01.md", before["bolt_01.md"])):
            path = self.target / ".prumo" / "artifacts" / (
                "05_evidence.md" if rel == "05_evidence.md" else "bolts/bolt_01.md")
            self.assertTrue(path.exists(), f"{rel} must be restored at its original path")
            self.assertEqual(sha256_of(path), digest,
                             f"{rel} must be restored byte-identical (sha256)")


class TestBlindReviewSealing(SealingCase):
    """Seal on GATE -> REVIEW; unseal on every exit path."""

    def test_default_state_declares_sealed_files(self):
        self.assertEqual(prumo_core.DEFAULT_STATE["sealed_files"], [])
        # an existing workspace is migrated on load
        self.assertEqual(load_state(self.target).get("sealed_files"), [])

    def test_gate_pass_seals_evidence_and_bolt_report(self):
        state, before = self.goto_review()
        self.assert_sealed(state)
        # the sealed copies are the exact bytes the artifacts held
        self.assertEqual(sha256_of(self.target / SEALED_DIR / "05_evidence.md"),
                         before["05_evidence.md"])
        self.assertEqual(sha256_of(self.target / SEALED_DIR / "bolt_01.md"),
                         before["bolt_01.md"])
        # ...and the record carries those digests, so the round trip is provable
        self.assertEqual(
            {Path(e["path"]).name: e["sha256"] for e in state["sealed_files"]},
            {"05_evidence.md": before["05_evidence.md"], "bolt_01.md": before["bolt_01.md"]},
        )

    def test_reviewer_prompt_names_the_seal(self):
        self.goto_review()
        payload = json.loads(self.must("next", "--json").stdout)
        self.assertEqual(payload["directive"], "DISPATCH_WORKER")
        self.assertEqual(payload["role"], "reviewer")
        prompt = payload["prompt"]
        self.assertIn("sealed in .prumo/.sealed/", prompt)
        self.assertIn("05_evidence.md", prompt)
        # the seal widens nothing: the allowed-input line is unchanged
        self.assertIn("Inspect ONLY:", prompt)
        self.assertNotIn(".prumo/.sealed", prompt.split("Note:")[0])

    def test_unseal_on_approved_restores_byte_identical(self):
        state, before = self.goto_review()
        self.assert_sealed(state)
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BOLT_CHECK")
        self.assert_unsealed(state, before)

    def test_unseal_on_blocked_routes_to_build(self):
        state, before = self.goto_review()
        self.assert_sealed(state)
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD", "BLOCKED must route to BUILD")
        self.assert_unsealed(state, before)

    def test_unseal_when_breaker_trips_from_review(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0  # the first failure trips the breaker
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        state, before = self.goto_review()
        self.assert_sealed(state)
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        state = load_state(self.target)
        self.assertTrue(state["circuit_broken"], "max_retries=0 must trip the breaker")
        self.assertEqual(state["stage"], "BUILD")
        self.assert_unsealed(state, before)
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("Circuit breaker tripped (CIRCUIT_BREAKER)"), r.stdout)

    def test_unseal_on_steer_from_tripped_review(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        state, before = self.goto_review()
        sealed_bolt = (self.target / SEALED_DIR / "bolt_01.md").read_text(encoding="utf-8")
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        self.assertTrue(load_state(self.target)["circuit_broken"])
        self.must_mutate("steer", "--feedback", "try again")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["sealed_files"], [])
        self.assertFalse((self.target / SEALED_DIR).exists())
        # steer deliberately rewrites four Section 6 fields of the bolt report,
        # so byte-identity is not its invariant: the *restored* report is what
        # it edited. Every other line must be exactly the sealed one.
        restored = (self.target / BOLT_01).read_text(encoding="utf-8")
        self.assertIn("`STEER`", restored)
        self.assertIn("try again", restored)
        steered_fields = ("- **Decision:**", "- **Human Steering Notes:**",
                          "- **Approved By:**", "- **Recorded At:**")
        sealed_rest = [ln for ln in sealed_bolt.splitlines()
                       if not ln.startswith(steered_fields)]
        restored_rest = [ln for ln in restored.splitlines()
                         if not ln.startswith(steered_fields)]
        self.assertEqual(restored_rest, sealed_rest,
                         "steer changed a line of the bolt report it does not own")
        # the evidence, which steer never touches, is byte-identical
        self.assertEqual(sha256_of(self.target / EVIDENCE), before["05_evidence.md"])

    def test_unseal_on_reset_breaker_from_tripped_review(self):
        cfg_path = self.target / ".prumo" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["max_retries"] = 0
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        state, before = self.goto_review()
        self.fill_review("BLOCKED")
        self.must_mutate("advance")
        self.assertTrue(load_state(self.target)["circuit_broken"])
        self.must_mutate("reset-breaker")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assert_unsealed(state, before)

    def test_unseal_on_rework_leaving_a_sealed_review(self):
        """No route leaves REVIEW today, so force one: rework must still restore."""
        state, before = self.goto_review()
        state["stage"] = "CLOSE_LOOP"
        write_state_polled(self.target, state)
        self.must_mutate("rework", "--feedback", "measure it again")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "MEASURE")
        self.assert_unsealed(state, before)

    def test_unseal_on_next_bolt_is_defensive(self):
        state, before = self.goto_review()
        self.fill_review("APPROVED")
        self.must_mutate("advance")
        # Simulate an interrupted restore: the files are back, but the record
        # survived (and a stale copy sits in .sealed/).
        sealed_dir = self.target / SEALED_DIR
        sealed_dir.mkdir(parents=True, exist_ok=True)
        (sealed_dir / "05_evidence.md").write_bytes(b"stale\n")
        state = load_state(self.target)
        state["sealed_files"] = [{
            "path": EVIDENCE.as_posix(),
            "sealed": (SEALED_DIR / "05_evidence.md").as_posix(),
            "sha256": "",
        }]
        write_state_polled(self.target, state)
        self.commit_all("bolt1")
        self.must_mutate("next-bolt")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["sealed_files"], [])
        self.assertFalse(sealed_dir.exists(), "next-bolt must clear a stale seal")
        # the stale copy overwrote the evidence: the real one was already gone,
        # so the file exists again (never deleted) and the bolt advanced.
        self.assertTrue((self.target / EVIDENCE).exists())

    def test_close_loop_while_sealed_archives_restored_files(self):
        """A loop that somehow closes while sealed must not orphan the files."""
        state, before = self.goto_review()
        self.assert_sealed(state)
        # Fabricate the closing stage, as if the machine were driven past REVIEW.
        state["stage"] = "CLOSE_LOOP"
        write_state_polled(self.target, state)
        self.fill_medicoes()
        self.fill_next_loop()
        self.must_mutate("close-loop")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "DONE")
        self.assertEqual(state["sealed_files"], [])
        self.assertFalse((self.target / SEALED_DIR).exists(),
                         "close-loop must leave nothing behind in .sealed/")
        hist = self.target / ".prumo" / "history" / "loop_01"
        self.assertEqual(sha256_of(hist / "05_evidence.md"), before["05_evidence.md"],
                         "the archive must hold the evidence, byte-identical")
        self.assertEqual(sha256_of(hist / "bolts" / "bolt_01.md"), before["bolt_01.md"],
                         "the archive must hold the bolt report, byte-identical")

    def test_doctor_passes_during_review(self):
        self.goto_review()
        r = self.must("doctor")
        self.assertIn("PASS  seal: 2 file(s) sealed for blind review", r.stdout)
        self.assertNotIn("FAIL  seal", r.stdout)

    def test_doctor_flags_a_seal_that_outlived_its_review(self):
        state, _ = self.goto_review()
        state["stage"] = "BUILD"
        write_state_polled(self.target, state)
        r = self.must("doctor")
        self.assertIn("WARN  seal:", r.stdout)
        self.assertIn("still sealed in stage BUILD", r.stdout)

    def test_seal_dir_is_blocked_by_the_guard_in_both_modes(self):
        # The seal is only worth anything if the hook refuses to let a worker
        # read it. devin_guard is exercised end-to-end in tests/test_devin_guard.py;
        # this asserts the reason the sealing code depends on.
        guard_path = self.target / ".prumo" / "hooks" / "devin_guard.py"
        spec = importlib.util.spec_from_file_location("guard_for_seal_test", guard_path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        ws = self.target / ".prumo"
        for mode in ("worker", "human"):
            env = dict(os.environ)
            env.pop("PRUMO_MODE", None)
            if mode == "worker":
                env["PRUMO_MODE"] = "worker"
            with unittest.mock.patch.dict(os.environ, env, clear=True):
                reason = guard.protected_path_reason(
                    ".prumo/.sealed/05_evidence.md", ws)
                self.assertIsNotNone(reason, f".sealed must be protected in {mode} mode")
                self.assertIn("sealed", reason)

    def test_installed_gitignore_covers_the_seal(self):
        text = (self.target / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".prumo/.sealed/", text)
        # a reinstall does not duplicate it
        r = subprocess.run(
            [sys.executable, str(INSTALL_PY), str(self.target), "--mkdir"],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = (self.target / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines.count(".prumo/.sealed/"), 1,
                         f".prumo/.sealed/ duplicated on reinstall: {lines}")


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
        self.evidence = self.ws.artifact("05_evidence.md")
        self.bolt = self.ws.bolt_path(1)
        self.evidence.write_text("# evidence\n", encoding="utf-8")
        self.bolt.write_text("# bolt 01\n", encoding="utf-8")
        self.digests = {
            "evidence": hashlib.sha256(self.evidence.read_bytes()).hexdigest(),
            "bolt": hashlib.sha256(self.bolt.read_bytes()).hexdigest(),
        }

    def tearDown(self):
        # restore write permissions so TemporaryDirectory can clean up
        for p in [self.ws.sealed_dir, self.ws.bolts_dir, self.ws.artifacts_dir,
                  self.root / ".prumo"]:
            if p.exists():
                os.chmod(p, 0o755)
        self.tmp.cleanup()

    def test_missing_file_is_simply_not_sealed(self):
        self.bolt.unlink()
        sealed = prumo_core.seal_review_inputs(self.ws, self.state)
        self.assertEqual(sealed, 1)
        self.assertEqual([e["path"] for e in self.state["sealed_files"]],
                         [".prumo/artifacts/05_evidence.md"])
        self.assertFalse(self.evidence.exists())
        self.assertTrue((self.ws.sealed_dir / "05_evidence.md").exists())

    def test_seal_rolls_back_and_raises_when_a_move_fails(self):
        # A file where .prumo/.sealed/ should be a directory makes the seal
        # impossible: the policy is to raise, not to half-seal.
        self.ws.sealed_dir.write_text("not a directory\n", encoding="utf-8")
        with self.assertRaises(OSError):
            prumo_core.seal_review_inputs(self.ws, self.state)
        self.assertEqual(self.state["sealed_files"], [])
        self.assertTrue(self.evidence.exists(), "a failed seal must leave the evidence in place")
        self.assertTrue(self.bolt.exists(), "a failed seal must leave the bolt report in place")

    def test_seal_rolls_back_after_a_partial_move(self):
        """If the second move fails, the first is undone."""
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
        self.assertEqual(hashlib.sha256(self.evidence.read_bytes()).hexdigest(),
                         self.digests["evidence"])
        self.assertEqual(hashlib.sha256(self.bolt.read_bytes()).hexdigest(),
                         self.digests["bolt"])

    def test_failed_restore_keeps_the_entry_and_the_file(self):
        prumo_core.seal_review_inputs(self.ws, self.state)
        self.assertEqual(len(self.state["sealed_files"]), 2)
        # Make the destination unwritable so the restore cannot complete.
        os.chmod(self.ws.bolts_dir, 0o500)
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                restored, remaining = prumo_core.unseal_review_inputs(self.ws, self.state)
        finally:
            os.chmod(self.ws.bolts_dir, 0o755)
        self.assertIn("could not restore sealed file", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertEqual(remaining, 1, "the unrestored entry must stay recorded")
        self.assertEqual(len(self.state["sealed_files"]), 1)
        # Nothing was deleted: the bolt report is still in .sealed/.
        self.assertTrue((self.ws.sealed_dir / "bolt_01.md").exists())
        self.assertEqual(
            hashlib.sha256((self.ws.sealed_dir / "bolt_01.md").read_bytes()).hexdigest(),
            self.digests["bolt"],
        )
        # ...and a later retry finishes the job.
        restored, remaining = prumo_core.unseal_review_inputs(self.ws, self.state)
        self.assertEqual((restored, remaining), (1, 0))
        self.assertEqual(self.state["sealed_files"], [])
        self.assertFalse(self.ws.sealed_dir.exists())
        self.assertEqual(hashlib.sha256(self.bolt.read_bytes()).hexdigest(),
                         self.digests["bolt"])

    def test_unseal_is_idempotent_and_tolerant(self):
        # nothing sealed: a no-op, never an error
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, self.state), (0, 0))
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, {}), (0, 0))
        prumo_core.seal_review_inputs(self.ws, self.state)
        prumo_core.unseal_review_inputs(self.ws, self.state)
        self.assertEqual(prumo_core.unseal_review_inputs(self.ws, self.state), (0, 0))
        self.assertEqual(hashlib.sha256(self.evidence.read_bytes()).hexdigest(),
                         self.digests["evidence"])

    def test_unseal_on_exit_never_raises(self):
        prumo_core.seal_review_inputs(self.ws, self.state)

        def boom(ws, state):
            raise RuntimeError("simulated")

        original = prumo_core.unseal_review_inputs
        prumo_core.unseal_review_inputs = boom
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                prumo_core.unseal_on_exit(self.ws, self.state)  # must not raise
        finally:
            prumo_core.unseal_review_inputs = original
        self.assertIn("could not unseal review files", err.getvalue())
        self.assertEqual(len(self.state["sealed_files"]), 2, "the record must survive")

    def test_entry_shape_round_trips_through_json(self):
        prumo_core.seal_review_inputs(self.ws, self.state)
        round_tripped = json.loads(json.dumps(self.state))
        restored, remaining = prumo_core.unseal_review_inputs(self.ws, round_tripped)
        self.assertEqual((restored, remaining), (2, 0))
        self.assertEqual(round_tripped["sealed_files"], [])


class TestBlindReviewSealingUnit(unittest.TestCase):
    """The helpers are pure enough to pin their contracts directly."""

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
        target = self.ws.artifact("05_evidence.md")
        rel = prumo_core._rel_to_root(self.ws, target)
        self.assertEqual(rel, ".prumo/artifacts/05_evidence.md")
        self.assertEqual(prumo_core._resolve_rel(self.ws, rel), target)

    def test_review_seal_targets_are_the_evidence_and_this_bolts_report(self):
        pairs = prumo_core.review_seal_targets(self.ws, 3)
        self.assertEqual([name for _, name in pairs], ["05_evidence.md", "bolt_03.md"])
        self.assertEqual(pairs[1][0], self.ws.bolt_path(3))

    def test_sealing_nothing_clears_the_record(self):
        state = dict(prumo_core.DEFAULT_STATE)
        state["sealed_files"] = [{"path": "x", "sealed": "y", "sha256": ""}]
        self.assertEqual(prumo_core.seal_review_inputs(self.ws, state), 0)
        self.assertEqual(state["sealed_files"], [])


if __name__ == "__main__":
    unittest.main()
