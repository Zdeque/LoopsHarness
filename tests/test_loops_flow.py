"""LOOPS harness unittest suite.

Uses only Python standard-library modules; subprocesses drive the installed harness.
"""

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PY = REPO_ROOT / "install.py"
CORE_LOOPS = REPO_ROOT / "loops_harness" / "payload" / "core" / "loops.py"

_spec = importlib.util.spec_from_file_location("loops_core_for_tests", CORE_LOOPS)
loops_core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(loops_core)

ARTIFACT_FILES = [
    "00_seed.md", "01_sinais.md", "02_prototype_log.md", "03_intent.md",
    "04_spec.md", "05_evidence.md", "06_review.md", "07_release.md",
    "08_medicoes.md", "09_next_loop.md",
]

FIRST_DEFAULT_CONSTRAINT = (
    "Never modify .loops/artifacts/04_spec.md after human approval."
)

# The North Star block every dispatch prompt opens with (loops.build_north_star_block).
NORTH_STAR_HEADER = "## Project North Star (read this before anything else)"
CORE_ABOUT = "A test project exercising deterministic loops."
CORE_SOLVES = "It keeps test loops small, inspectable, and tied to human approval."
CORE_INNERMOST = "Human-steered loops with deterministic gates and isolated workers."
CORE_INSPIRATION = "Unix pipelines"
CORE_INSPIRATION_WHY = "They show that narrow contracts keep automation inspectable."
CORE_ANTI = "Autonomous agents making human direction decisions"
SEED_GOAL = "Build a demo app."
SEED_SERVES = "Cuts a small deterministic slice toward the test project's core."
SEED_OUTCOME = "App ships and runs."
SEED_REFERENCE_WHY = "shows the scanner which constraints matter."

ALL_STAGES = ["SCAN", "PROTOTYPE", "SPEC", "BUILD", "REVIEW", "PUBLISH", "MEASURE"]


def load_state(target):
    with open(target / ".loops" / "state.json", "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_state(target, state):
    p = target / ".loops" / "state.json"
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")


class LoopsTestCase(unittest.TestCase):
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
        self.loops_py = self.target / ".loops" / "loops.py"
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
        cfg_path = self.target / ".loops" / "config.json"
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
        env.pop("LOOPS_MODE", None)
        env.setdefault("LOOPS_APPROVER", "Test Human")
        if env_extra:
            env.update(env_extra)
        r = subprocess.run(
            [sys.executable, str(self.loops_py), *args],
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

    # --- artifact writers (start from the SEEDED real template text) --------

    def _seeded_template(self, name):
        """Read the seeded artifact (loop-substituted template) from .loops/artifacts/."""
        p = self.target / ".loops" / "artifacts" / name
        return p.read_text(encoding="utf-8")

    def _bolt_template(self, bolt):
        """Read .loops/templates/bolt_template.md and substitute loop/bolt numbers."""
        tpl = (self.target / ".loops" / "templates" / "bolt_template.md").read_text(encoding="utf-8")
        # mimic loops.py substitution
        tpl = tpl.replace("loop_01", "loop_01")
        tpl = tpl.replace("bolt_01", f"bolt_{bolt:02d}")
        return tpl

    def write_artifact(self, name, content):
        p = self.target / ".loops" / "artifacts" / name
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
            "project": "LOOPS harness test project",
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
        core_json = self.target / ".loops" / "core.json"
        core_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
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
        problems = loops_core.seed_missing_fields(text)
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
        proto = self.target / ".loops" / "prototypes" / f"loop_{loop:02d}"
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
        bp = self.target / ".loops" / "artifacts" / "bolts" / f"bolt_{bolt:02d}.md"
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
        self.must("seed")
        self.fill_sinais()
        self.must("advance")  # SCAN -> CHOOSE_SCOPE
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")  # PROTOTYPE -> PROTO_CHECK
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must("advance")  # SPEC -> SPEC_APPROVAL
        self.must("approve-spec")
        self.fill_bolt(1)
        self.must("advance")  # BUILD -> GATE
        return load_state(self.target)

    def assert_no_set_field_warnings(self):
        """Assert no command's stderr in the whole flow contains 'set_field'."""
        combined = "\n".join(self._all_stderr)
        self.assertNotIn(
            "set_field", combined,
            f"a set_field warning (missing label) appeared in stderr:\n{combined}",
        )


class TestLoopsFlow(LoopsTestCase):

    def test_full_happy_path_loop(self):
        # After install, bolt_template.md lives at .loops/templates/bolt_template.md
        # and NOT under .loops/templates/artifacts/
        self.assertTrue(
            (self.target / ".loops" / "templates" / "bolt_template.md").exists(),
            "bolt_template.md must exist at .loops/templates/bolt_template.md",
        )
        self.assertFalse(
            (self.target / ".loops" / "templates" / "artifacts" / "bolt_template.md").exists(),
            "bolt_template.md must NOT exist under .loops/templates/artifacts/",
        )

        # Drive SEED -> SPEC_APPROVAL with artifact assertions along the way.
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")  # SCAN -> CHOOSE_SCOPE
        self.must("choose", "--option", "A")
        # 01_sinais Section 5 contains **Selected Option:** `Option A`
        sinais = (self.target / ".loops" / "artifacts" / "01_sinais.md").read_text(encoding="utf-8")
        self.assertIn("**Selected Option:** `Option A`", sinais)
        self.fill_prototype_log()
        self.must("advance")  # PROTOTYPE -> PROTO_CHECK
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        # 02 log contains **Decision:** `LOCKED`
        proto_log = (self.target / ".loops" / "artifacts" / "02_prototype_log.md").read_text(encoding="utf-8")
        self.assertIn("**Decision:** `LOCKED`", proto_log)
        self.fill_intent()
        self.fill_spec()
        self.must("advance")  # SPEC -> SPEC_APPROVAL
        self.must("approve-spec")
        state = load_state(self.target)
        # 04_spec contains both digest lines with the state spec_hash
        spec = (self.target / ".loops" / "artifacts" / "04_spec.md").read_text(encoding="utf-8")
        self.assertIn(f"**Frozen SHA-256:** `{state['spec_hash']}`", spec)
        self.assertIn(f"**Spec SHA-256 Digest:** `{state['spec_hash']}`", spec)
        self.fill_bolt(1)
        # next in BUILD contains DISPATCH_WORKER [BUILD] and the first default worker_constraint
        self.must("advance")  # BUILD -> GATE
        # back up to BUILD to inspect the BUILD prompt: set stage back to BUILD
        st = load_state(self.target)
        st["stage"] = "BUILD"
        write_state(self.target, st)
        r = self.must("next")
        self.assertIn("DISPATCH_WORKER [BUILD]", r.stdout)
        self.assertIn(FIRST_DEFAULT_CONSTRAINT, r.stdout)
        # Every dispatch prompt opens with the project North Star (the core is
        # valid here — fill_seed wrote it).
        self.assertIn(NORTH_STAR_HEADER, r.stdout)
        self.assertIn(CORE_ABOUT, r.stdout)
        # restore GATE for the rest of the flow
        st["stage"] = "GATE"
        write_state(self.target, st)

        # GATE
        self.must("gate")
        # REVIEW -> APPROVED
        self.fill_review("APPROVED")
        self.must("advance")  # REVIEW -> BOLT_CHECK
        # finish-build
        self.must("finish-build")  # BOLT_CHECK -> PUBLISH
        self.fill_release()
        self.must("advance")  # PUBLISH -> DEPLOY_CONFIRM
        self.must("confirm-deploy", "--tag", "v0.1.0")
        # 07 contains **Release Status:** `DEPLOYED` and the tag
        rel = (self.target / ".loops" / "artifacts" / "07_release.md").read_text(encoding="utf-8")
        self.assertIn("**Release Status:** `DEPLOYED`", rel)
        self.assertIn("`v0.1.0`", rel)
        self.fill_medicoes()
        self.fill_next_loop()
        self.must("advance")  # MEASURE -> CLOSE_LOOP
        self.must("close-loop", "--next")
        state = load_state(self.target)
        self.assertEqual(state["loop"], 2)
        self.assertEqual(state["stage"], "SEED")
        # history archive
        self.assertTrue((self.target / ".loops" / "history" / "loop_01" / "04_spec.md").exists())
        self.assertTrue((self.target / ".loops" / "history" / "loop_01" / "prototypes").exists())
        # history/loop_01/bolts/bolt_01.md exists
        self.assertTrue(
            (self.target / ".loops" / "history" / "loop_01" / "bolts" / "bolt_01.md").exists(),
            "history/loop_01/bolts/bolt_01.md should exist",
        )
        # the core that governed the loop is archived beside state.json, and
        # the live core survives the close (copied, never moved)
        hist = self.target / ".loops" / "history" / "loop_01"
        for name in ("core.md", "core.json"):
            self.assertEqual(
                (hist / name).read_bytes(),
                (self.target / ".loops" / name).read_bytes(),
                f"history/loop_01/{name} must match the live core",
            )
        self.assertTrue((self.target / ".loops" / "core.md").exists())
        self.assertTrue((self.target / ".loops" / "core.json").exists())
        # freshly seeded 00_seed.md contains loop_02
        seed_text = (self.target / ".loops" / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        self.assertIn("loop_02", seed_text)
        # no set_field warnings against the real templates in the whole flow
        self.assert_no_set_field_warnings()

    def test_fail_fast_refine_and_pivot(self):
        # drive to PROTO_CHECK
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")  # PROTOTYPE -> PROTO_CHECK
        # refine
        self.must("proto", "--action", "refine", "--notes", "try X")
        state = load_state(self.target)
        self.assertEqual(state["proto_round"], 2)
        self.assertEqual(state["stage"], "PROTOTYPE")
        # 02 log gained a REFINE row
        log_text = (self.target / ".loops" / "artifacts" / "02_prototype_log.md").read_text(encoding="utf-8")
        self.assertIn("`REFINE`", log_text)
        # re-fill prototype log + file, advance to PROTO_CHECK again
        self.fill_prototype_log()
        self.must("advance")
        # pivot
        self.must("proto", "--action", "pivot", "--notes", "switch to Y")
        state = load_state(self.target)
        self.assertEqual(state["proto_round"], 3)
        # 02 log gained a PIVOT row
        log_text = (self.target / ".loops" / "artifacts" / "02_prototype_log.md").read_text(encoding="utf-8")
        self.assertIn("`PIVOT`", log_text)
        # pivot archive exists, sandbox empty
        pivot_dir = self.target / ".loops" / "prototypes" / "_pivots" / "loop_01_round_02"
        self.assertTrue(pivot_dir.exists(), "pivot archive should exist")
        self.assertTrue(any(p.is_file() for p in pivot_dir.iterdir()), "archived file present")
        sandbox = self.target / ".loops" / "prototypes" / "loop_01"
        self.assertTrue(sandbox.exists())
        self.assertEqual(list(sandbox.iterdir()), [], "sandbox should be empty after pivot")
        # then lock
        self.fill_prototype_log()
        self.must("advance")
        self.must("proto", "--action", "lock", "--variant", "Variant B")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "SPEC")
        self.assert_no_set_field_warnings()

    def test_multi_bolt_and_human_steer(self):
        self.goto_build()
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")  # -> BOLT_CHECK
        # commit bolt 1's work so bolt 2's scope check only sees new work
        self.commit_all("bolt1")
        # next-bolt
        self.must("next-bolt")
        state = load_state(self.target)
        self.assertEqual(state["bolt"], 2)
        self.assertEqual(state["stage"], "BUILD")
        # fill bolt 2, advance, gate, review approved, then steer
        self.fill_bolt(2)
        self.must("advance")
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")  # -> BOLT_CHECK
        self.must("steer", "--feedback", "tighten error handling")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        fb = self.target / ".loops" / "artifacts" / "human_feedback.md"
        self.assertTrue(fb.exists())
        self.assertIn("tighten error handling", fb.read_text(encoding="utf-8"))
        # bolt_02.md Section 6 has `STEER` after steer
        bolt2 = (self.target / ".loops" / "artifacts" / "bolts" / "bolt_02.md").read_text(encoding="utf-8")
        self.assertIn("`STEER`", bolt2)
        self.assert_no_set_field_warnings()

    def test_spec_tamper_blocks_gate(self):
        self.goto_build()
        # tamper with 04_spec.md
        spec = self.target / ".loops" / "artifacts" / "04_spec.md"
        spec.write_text(spec.read_text(encoding="utf-8") + "\n<!-- tamper -->\n", encoding="utf-8")
        # gate cmd writes a marker file if it runs
        cfg_path = self.target / ".loops" / "config.json"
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
        cfg_path = self.target / ".loops" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        py = shlex.quote(sys.executable)
        cfg["max_retries"] = 2
        cfg["gates"] = [{"name": "Lint", "cmd": f"{py} -c \"raise SystemExit(1)\""}]
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
            fh.write("\n")
        self.goto_build()
        # failure 1
        self.run_cmd("gate")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["retries"], 1)
        self.assertFalse(state["circuit_broken"])
        self.fill_bolt(1)
        self.must("advance")
        # failure 2
        self.run_cmd("gate")
        state = load_state(self.target)
        self.assertEqual(state["retries"], 2)
        self.assertFalse(state["circuit_broken"])
        self.fill_bolt(1)
        self.must("advance")
        # failure 3 -> breaker trips
        r = self.run_cmd("gate")
        state = load_state(self.target)
        self.assertTrue(state["circuit_broken"], "circuit_broken should be true after 3rd failure")
        self.assertEqual(state["stage"], "BUILD")
        # next prints CIRCUIT_BREAKER
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("CIRCUIT_BREAKER"), f"expected CIRCUIT_BREAKER, got: {r.stdout!r}")
        # reset-breaker
        self.must("reset-breaker")
        state = load_state(self.target)
        self.assertFalse(state["circuit_broken"])
        self.assertEqual(state["stage"], "BUILD")
        self.assertEqual(state["retries"], 0)
        # next starts with DISPATCH_WORKER
        r = self.run_cmd("next")
        self.assertTrue(r.stdout.startswith("DISPATCH_WORKER"), f"expected DISPATCH_WORKER, got: {r.stdout!r}")

    def test_blind_review_blocked_routes_to_build(self):
        self.goto_build()
        self.must("gate")
        # write STATUS: BLOCKED
        self.fill_review("BLOCKED")
        self.must("advance")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "BUILD")
        le = self.target / ".loops" / "artifacts" / "last_error.txt"
        self.assertTrue(le.exists(), "last_error.txt should be written on BLOCKED review")
        self.assertIn("STATUS: BLOCKED", le.read_text(encoding="utf-8"))

    def test_worker_mode_refuses_next(self):
        # LOOPS_MODE=worker makes next exit 3 (status is allowed)
        r = self.run_cmd("next", env_extra={"LOOPS_MODE": "worker"})
        self.assertEqual(r.returncode, 3, f"expected exit 3, got {r.returncode}: {r.stderr}")
        # status is allowed even in worker mode
        r = self.run_cmd("status", env_extra={"LOOPS_MODE": "worker"})
        self.assertEqual(r.returncode, 0, f"status should be allowed in worker mode: {r.stderr}")

    def test_next_after_install_prints_wait_human(self):
        # fresh install: next prints WAIT_HUMAN for SEED
        r = self.run_cmd("next")
        first_line = r.stdout.splitlines()[0] if r.stdout else ""
        self.assertEqual(
            first_line,
            "WAIT_HUMAN: Fill .loops/artifacts/00_seed.md and run 'seed'",
            f"expected WAIT_HUMAN line, got: {first_line!r}",
        )

    def test_full_second_loop_archives(self):
        # complete loop 1
        self.goto_build()
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")
        self.commit_all("bolt1")
        self.must("finish-build")
        self.fill_release()
        self.must("advance")
        self.must("confirm-deploy", "--tag", "v1")
        self.fill_medicoes()
        self.fill_next_loop()
        self.must("advance")
        self.must("close-loop", "--next")
        self.assertTrue((self.target / ".loops" / "history" / "loop_01" / "04_spec.md").exists())
        # complete loop 2 as well (helpers write loop_01 paths in prototypes; the
        # artifact templates are re-seeded for loop 2 so text fills still apply)
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must("advance")
        self.must("approve-spec")
        self.fill_bolt(1)
        self.must("advance")
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")
        self.commit_all("loop2-bolt1")
        self.must("finish-build")
        self.fill_release()
        self.must("advance")
        self.must("confirm-deploy", "--tag", "v2")
        self.fill_medicoes()
        self.fill_next_loop()
        self.must("advance")
        self.must("close-loop")
        state = load_state(self.target)
        self.assertEqual(state["stage"], "DONE")
        self.assertTrue(
            (self.target / ".loops" / "history" / "loop_02" / "04_spec.md").exists(),
            "history/loop_02/ must exist after the second close-loop",
        )
        r = self.run_cmd("next")
        self.assertIn("DONE", r.stdout)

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
        self.assertEqual(payload["artifacts"], [".loops/core.md", ".loops/core.json"])
        self.assertTrue(payload["question"]["missing_core_fields"])

        # SEED, phase B: once the core validates, the same stage asks the seed
        # interview question and reports the seed's own missing fields.
        self.write_valid_core()
        r = self.run_cmd("next", "--json")
        payload = check_json(r, "SEED/SEED_INTERVIEW")
        self.assertEqual(payload["question"]["phase"], "SEED_INTERVIEW")
        self.assertEqual(payload["artifacts"], [".loops/artifacts/00_seed.md"])
        self.assertIn("How this loop serves the core (§1)", payload["question"]["missing_fields"])
        self.assertTrue(
            any(e.startswith("References (§4):") for e in payload["question"]["missing_fields"]),
            payload["question"]["missing_fields"],
        )

        # CHOOSE_SCOPE
        self.fill_seed()
        self.must("seed")
        self.fill_sinais()
        self.must("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "CHOOSE_SCOPE")
        # PROTO_CHECK
        self.must("choose", "--option", "A")
        self.fill_prototype_log()
        self.must("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "PROTO_CHECK")
        # SPEC_APPROVAL
        self.must("proto", "--action", "lock", "--variant", "Variant A")
        self.fill_intent()
        self.fill_spec()
        self.must("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "SPEC_APPROVAL")
        # BOLT_CHECK
        self.must("approve-spec")
        self.fill_bolt(1)
        self.must("advance")
        self.must("gate")
        self.fill_review("APPROVED")
        self.must("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "BOLT_CHECK")
        # DEPLOY_CONFIRM
        self.commit_all("b1")
        self.must("finish-build")
        self.fill_release()
        self.must("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "DEPLOY_CONFIRM")
        # CLOSE_LOOP
        self.must("confirm-deploy", "--tag", "v1")
        self.fill_medicoes()
        self.fill_next_loop()
        self.must("advance")
        r = self.run_cmd("next", "--json")
        check_json(r, "CLOSE_LOOP")

    def test_next_json_malformed_core_stays_core_interview(self):
        # A malformed core.json must never traceback `next --json`; the machine
        # reports Phase A with the parse error as orchestrator-actionable data.
        (self.target / ".loops" / "core.json").write_text("{ not json\n", encoding="utf-8")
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
        self.assertEqual(payload["subagent_profile"], "loops-scanner")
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
            "Allowed inputs: .loops/artifacts/00_seed.md + existing codebase",
            payload["prompt"],
        )

    def test_next_json_dispatch_without_core_has_no_north_star(self):
        # R4: a workspace with no core (an install made mid-loop) still
        # dispatches, and its prompt carries no North Star and no stray lines.
        self.fill_seed()
        self.must("seed")
        (self.target / ".loops" / "core.json").unlink()
        (self.target / ".loops" / "core.md").unlink()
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
        self.assertIn("and .loops/artifacts/04_spec.md", prompt)
        self.assertNotIn(".loops/core.md", prompt)
        self.assertNotIn(".loops/core.json", prompt)

    def test_north_star_empty_when_core_malformed(self):
        # R4: a malformed core degrades to no block instead of crashing `next`.
        self.fill_seed()
        self.must("seed")
        (self.target / ".loops" / "core.json").write_text("{ not json\n", encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()
