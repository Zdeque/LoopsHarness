"""The hand-driven human path: text mode only, no manual poll between steps.

This is the regression test for the four walls a hello-world run hit:

  W1  `next` at SEED told the user to fill the seed, then `seed` refused
      because the core was missing.
  W2  every transition printed "Next: ...", but following it produced
      STALE_STATE because only --json recorded the poll.
  W3  `advance` at GATE chained to a bare "WAIT_HUMAN" instead of naming
      the unconfigured gate.
  W4  a worker stage handed the human a brief that forbade `next`/`advance`
      without saying which role the human was playing.

The walkthrough uses only text commands and never runs `next` between a
transition and the command it printed, which is exactly how a human drives
Prumo from the README.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PY = REPO_ROOT / "install.py"


class HumanPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "repo"
        self.target.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "."], cwd=self.target, check=True)
        subprocess.run(
            [sys.executable, str(INSTALL_PY), str(self.target)],
            capture_output=True, text=True, check=True,
        )
        self.prumo_py = self.target / ".prumo" / "prumo.py"
        self.env = dict(os.environ)
        self.env.pop("PRUMO_MODE", None)
        self.env["PRUMO_APPROVER"] = "Ana Silva"
        subprocess.run(["git", "add", "-A"], cwd=self.target, check=True)
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=A", "commit", "-qm", "start"],
            cwd=self.target, check=True,
        )

    def tearDown(self):
        self.tmp.cleanup()

    # --- helpers ---------------------------------------------------------

    def run_cmd(self, *args, expect=0):
        r = subprocess.run(
            [sys.executable, str(self.prumo_py), *args],
            cwd=self.target, capture_output=True, text=True, env=self.env,
        )
        self.assertNotIn(
            "STALE_STATE", r.stderr,
            f"{args}: a human following the printed directive was refused\n{r.stderr}",
        )
        self.assertEqual(
            r.returncode, expect,
            f"{args} exited {r.returncode}\n--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}",
        )
        return r

    def next_line(self, r):
        lines = [ln for ln in r.stdout.splitlines() if ln.startswith("Next: ")]
        self.assertEqual(len(lines), 1, f"expected exactly one 'Next:' line:\n{r.stdout}")
        return lines[0]

    def write(self, rel, text):
        p = self.target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def replace_field(self, rel, label, value):
        p = self.target / rel
        text = p.read_text(encoding="utf-8")
        pattern = r"^- \*\*" + re.escape(label) + r":\*\*.*$"
        new, n = re.subn(pattern, f"- **{label}:** {value}", text, count=1, flags=re.M)
        self.assertEqual(n, 1, f"{rel}: field {label!r} not found in the template")
        p.write_text(new, encoding="utf-8")

    def fill_seed(self):
        self.replace_field(".prumo/artifacts/00_seed.md",
                           "How this loop serves the core",
                           "it proves the core idea with the smallest possible tool")
        self.replace_field(".prumo/artifacts/00_seed.md",
                           "Core Problem / Goal", "print a greeting from a CLI")
        self.replace_field(".prumo/artifacts/00_seed.md",
                           "Primary User", "me, at a terminal")
        self.replace_field(".prumo/artifacts/00_seed.md",
                           "Reference 1",
                           "`README.md` — *why:* it defines what the harness expects")
        self.replace_field(".prumo/artifacts/00_seed.md",
                           "Observable Outcome", "`hello` prints and its test passes")

    def fill_sinais(self):
        self.write(".prumo/artifacts/01_sinais.md", SINAIS)

    def fill_prototype(self):
        self.write(".prumo/prototypes/loop_01/variant_a/hello.py", 'print("hello")\n')
        self.write(".prumo/artifacts/02_prototype_log.md", PROTOTYPE_LOG)

    def fill_spec(self):
        self.write(".prumo/artifacts/03_intent.md", INTENT)
        self.write(".prumo/artifacts/04_spec.md", SPEC)

    def fill_build(self):
        self.write("hello.py", HELLO_PY)
        self.write("tests/test_hello.py", TEST_HELLO)
        self.write(".prumo/artifacts/bolts/bolt_01.md", BOLT)

    def configure_gates(self):
        p = self.target / ".prumo" / "config.json"
        cfg = json.loads(p.read_text(encoding="utf-8"))
        cfg["gates"] = [
            {"name": "Lint", "cmd": "{python} -m compileall -q hello.py"},
            {"name": "Tests", "cmd": "{python} -m unittest discover -s tests"},
            {"name": "Build", "cmd": "{python} -c \"import hello\""},
        ]
        p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    # --- the walkthrough -------------------------------------------------

    def test_text_only_walkthrough(self):
        # W1: the first instruction is the core interview, and it names the fix.
        # The text opens with one bearings line, then the question with its why.
        r = self.run_cmd("next")
        self.assertTrue(
            r.stdout.startswith(
                "run 01 · Seed (stage 1/16) · build pass 01 · attempt 1 of 3\n"
                "Decision needed (WAIT_HUMAN): Define the project core first"
            ),
            r.stdout,
        )
        self.assertIn("  why: the core is the innermost ring", r.stdout)
        self.assertIn("core --init", r.stdout)

        # L9: core --init creates the file and prints the questions.
        r = self.run_cmd("core", "--init")
        self.assertIn("project", r.stdout)
        self.assertIn("innermost_core", r.stdout)
        core = json.loads((self.target / ".prumo" / "core.json").read_text(encoding="utf-8"))
        core.update({
            "project": "Demo",
            "about": "a command-line tool that prints a greeting",
            "solves": "a need to prove the loop",
            "innermost_core": "one command and a test that proves it",
        })
        core["inspirations"] = [
            {"name": "Unix cat", "what": "a tiny tool", "why": "small tools can be complete",
             "take": "one job", "leave": "the man page"},
        ]
        core["anti_inspirations"] = [
            {"refuses": "a framework", "because": "the core is one command"},
        ]
        self.write(".prumo/core.json", json.dumps(core, indent=2))

        # B2: the render works without a prior `next`.
        r = self.run_cmd("core", "--render-md")
        self.assertIn("core.md rendered", r.stdout)

        # L13/L14: the seed question lists the real command, approver resolved.
        r = self.run_cmd("next")
        self.assertIn("00_seed.md", r.stdout)
        self.assertIn("seed", r.stdout)
        self.assertIn('"Ana Silva"', r.stdout)

        self.fill_seed()

        # W2: `seed` prints the next step; `advance` runs immediately after it.
        r = self.run_cmd("seed")
        self.assertEqual(self.next_line(r), "Next: Worker needed (DISPATCH_WORKER) [Scan] — role scanner")

        # W4: the text next names the role, the file, and the advance command.
        r = self.run_cmd("next")
        self.assertIn("you are the scanner", r.stdout)
        self.assertIn("01_sinais.md", r.stdout)
        self.assertIn("advance", r.stdout)

        self.fill_sinais()
        r = self.run_cmd("advance")  # no poll since `seed` printed the directive
        self.assertTrue(self.next_line(r).startswith("Next: Decision needed (WAIT_HUMAN) — "), r.stdout)

        # L13: the choose question lists the real options.
        r = self.run_cmd("next")
        self.assertIn("Option A", r.stdout)
        self.assertIn("choose --option A", r.stdout)

        r = self.run_cmd("choose", "--option", "A")
        self.assertEqual(self.next_line(r),
                         "Next: Worker needed (DISPATCH_WORKER) [Prototype] — role prototyper")

        self.fill_prototype()
        r = self.run_cmd("advance")
        self.assertTrue(self.next_line(r).startswith("Next: Decision needed (WAIT_HUMAN) — "), r.stdout)

        r = self.run_cmd("proto", "--action", "lock", "--variant", "Variant A")
        self.assertEqual(self.next_line(r),
                         "Next: Worker needed (DISPATCH_WORKER) [Spec] — role specifier")

        self.fill_spec()
        r = self.run_cmd("advance")
        self.assertTrue(self.next_line(r).startswith("Next: Decision needed (WAIT_HUMAN) — "), r.stdout)

        r = self.run_cmd("approve-spec")
        self.assertEqual(self.next_line(r),
                         "Next: Worker needed (DISPATCH_WORKER) [Build] — role builder")

        self.fill_build()
        r = self.run_cmd("advance")
        # W3: GATE must name the unconfigured gate, not print a bare WAIT_HUMAN.
        self.assertEqual(
            self.next_line(r),
            "Next: Decision needed (WAIT_HUMAN) — Configure gates in .prumo/config.json "
            "(gate 'Lint' has no command)",
        )

        # L10: gates suggests commands for this stack.
        r = self.run_cmd("gates")
        self.assertIn("Python", r.stdout)
        self.assertIn("unittest", r.stdout)

        # Configuring gates does not change state, so the poll from `advance`
        # still stands: `gate` runs without another `next`.
        self.configure_gates()
        r = self.run_cmd("gate")
        self.assertEqual(self.next_line(r),
                         "Next: Worker needed (DISPATCH_WORKER) [Review] — role reviewer")

        self.write(".prumo/artifacts/06_review.md", REVIEW)
        r = self.run_cmd("advance")
        self.assertTrue(self.next_line(r).startswith("Next: Decision needed (WAIT_HUMAN) — "), r.stdout)

        # L11: status shows the path with the current stage marked.
        r = self.run_cmd("status")
        self.assertIn("[Build pass check]", r.stdout)
        self.assertIn("Seed -> Scan", r.stdout)

    def test_core_render_without_any_poll(self):
        """A human who starts with the core, before ever running `next`."""
        self.run_cmd("core", "--init")
        core = json.loads((self.target / ".prumo" / "core.json").read_text(encoding="utf-8"))
        core.update({
            "project": "Demo", "about": "a demo", "solves": "a need",
            "innermost_core": "the core",
        })
        core["inspirations"] = [
            {"name": "n", "what": "w", "why": "y", "take": "t", "leave": "l"},
        ]
        core["anti_inspirations"] = [{"refuses": "r", "because": "b"}]
        self.write(".prumo/core.json", json.dumps(core, indent=2))
        r = self.run_cmd("core", "--render-md")
        self.assertIn("core.md rendered", r.stdout)

    def test_choose_error_never_echoes_the_option(self):
        """B1: the raw --option value must not be printed back."""
        self.run_cmd("core", "--init")
        core = json.loads((self.target / ".prumo" / "core.json").read_text(encoding="utf-8"))
        core.update({
            "project": "Demo", "about": "a demo", "solves": "a need",
            "innermost_core": "the core",
        })
        core["inspirations"] = [
            {"name": "n", "what": "w", "why": "y", "take": "t", "leave": "l"},
        ]
        core["anti_inspirations"] = [{"refuses": "r", "because": "b"}]
        self.write(".prumo/core.json", json.dumps(core, indent=2))
        self.run_cmd("core", "--render-md")
        self.run_cmd("next")
        self.fill_seed()
        self.run_cmd("seed")
        self.fill_sinais()
        self.run_cmd("advance")
        self.run_cmd("next")
        r = self.run_cmd("choose", "--option", "zebra; rm -rf /", expect=1)
        self.assertNotIn("zebra", r.stderr)
        self.assertNotIn("rm -rf", r.stderr)


SINAIS = """# Signals & Scope Candidates

- **Loop:** `loop_01`
- **Generated By:** `scanner` (Worker)
- **Scanned At:** `2026-12-08T12:00:00Z`
- **Seed Reference:** `.prumo/artifacts/00_seed.md`

---

## 1. Repository & Environment Baseline

- **Repository State:** empty project, only .prumo installed
- **Detected Stack & Runtime:** Python 3
- **Existing Build / Test Commands:** none detected
- **Relevant Files Found:**
  - `.prumo/config.json` — harness configuration

---

## 2. Factual Answers to Seed Questions

1. **Question 1:**
   - **Finding:** none
   - **Evidence / Source:** not applicable

---

## 3. External References & Constraints Audit

| Constraint / Reference | Status | Factual Observation |
| :--- | :--- | :--- |
| Python stdlib only | `VERIFIED` | no dependencies declared |
| `README.md` | `ACCESSIBLE` | describes the harness |

---

## 4. Scope Candidates (Choose One for This Loop)

### Option A: Minimal hello CLI
- **Problem Addressed:** printing a greeting
- **Evidence / Signal:** the seed asks for exactly this
- **Prototype Effort:** `Low`
- **Primary Unknown to Test in Prototype:** none, it is trivial

### Option B: Hello CLI with a --name flag
- **Problem Addressed:** personalizing the greeting
- **Evidence / Signal:** none in the seed
- **Prototype Effort:** `Low`
- **Primary Unknown to Test in Prototype:** whether a flag is worth it

### Scanner Recommendation
- **Recommended Option:** `Option A`
- **Recommendation Reason:** smallest cut that proves the core

---

## 5. Human Scope Decision (Required before `PROTOTYPE`)

- **Selected Option:** `PENDING`
- **Discarded Options (Out of Scope for This Loop):**
- **Human Steering Notes:**
- **Approved By:** `PENDING`
- **Approved At:** `PENDING`

---

## 6. Open Questions & Assumptions (Max 5 Questions)

### Open Questions for Human

### Assumptions Made by `scanner`

- Python is available.
"""

PROTOTYPE_LOG = """# Prototype Log — Fail-Fast Exploration

- **Loop:** `loop_01`
- **Selected Scope Option:** `Option A`
- **Sandbox Directory:** `.prumo/prototypes/loop_01/`
- **Current Round:** `1`
- **Prototype Status:** `IN_PROGRESS`

---

## 1. Fail-Fast Hypothesis & Sandbox Rules

- **Primary Unknown Being Tested:** whether one command is enough
- **Disposable Code Rule:** All files live strictly inside `.prumo/prototypes/loop_01/`.

---

## 2. Prototype Variants Built (Round 1)

### Variant A: one-line script
- **Entrypoint / Path:** `.prumo/prototypes/loop_01/variant_a/`
- **How to Run / Preview:** `python .prumo/prototypes/loop_01/variant_a/hello.py`
- **Visual / Output Proof:** prints hello
- **Core Idea Tested:** one command
- **Observed Strengths:** trivial to run
- **Observed Friction / Failure Modes:** none

### Prototyper Recommendation
- **Recommended Variant:** `Variant A`

---

## 3. Iteration History (`refine` / `pivot` Log)

| Round | Trigger | Human Notes / Direction | Changes Made by `prototyper` | Timestamp |
| :--- | :--- | :--- | :--- | :--- |
| `1` | `INITIAL` | Scope option selected in `01_sinais.md` | Built variant A | `2026-12-08T12:00:00Z` |

---

## 4. Validated Learnings (Carry-Over to `SPEC`)

- **What Worked (Keep in Spec):**
  - a single command
- **What Failed Fast (Explicitly Exclude from v1 Spec):**
  - flags, libraries

---

## 5. Human Prototype Decision (Required before `SPEC`)

- **Decision:** `PENDING`
- **Winning Variant:** `PENDING`
- **Human Steering Notes:**
- **Approved By:** `PENDING`
- **Locked At:** `PENDING`
"""

INTENT = """# Loop Intent — Scope Boundaries & Architectural Trade-Offs

- **Loop:** `loop_01`
- **Generated By:** `specifier` (Worker)
- **Created At:** `2026-12-08T12:00:00Z`
- **Selected Scope:** `Option A`
- **Locked Prototype:** `.prumo/prototypes/loop_01/variant_a/`
- **Approval Status:** `PENDING`

---

## 1. Core Intent & Target Outcome

A single command prints `hello` and exits `0`.

## 2. Implementation Approaches Considered

### Approach 1: `single script` *(Recommended)*
- **Description:** one file with a `main()` and one unittest.
- **Pros:** smallest surface.
- **Cons:** none for this scope.

### Approach 2: `package with entry point`
- **Description:** a package with `pyproject.toml`.
- **Pros:** installable.
- **Cons:** more files than the core needs.

### Decision Rationale
The core is one command.

## 3. Explicit Exclusions (Out of Scope for This Loop)

- No `--name` flag.
- No packaging or console-script entry point.

## 4. Key Technical Risks & Guardrails

- **Risk:** none identified.
- **Guardrail:** stdlib only.

## 5. Measurement Anchor (For `MEASURE` Stage)

- **Primary Metric:** `hello` exits `0` and prints `hello`
- **Target:** `1` of `1` runs on `2026-12-08`
- **Measurement Method:** run the script and unittest

## 6. Human Intent Sign-Off

- **Decision:** `PENDING`
- **Human Notes:**
- **Approved By:** `PENDING`
- **Approved At:** `PENDING`

## 7. Assumptions & Open Questions (Max 5 Questions)

### Assumptions Made by `specifier`

- Python is available as `python3`.

### Open Questions for Human
"""

SPEC = """# Technical Specification — Frozen Build Contract

- **Loop:** `loop_01`
- **Generated By:** `specifier` (Worker)
- **Contract Status:** `DRAFT`

---

## 1. Production Architecture & File Map

| Path | Purpose |
| :--- | :--- |
| `hello.py` | the command |
| `tests/test_hello.py` | the test |

---

## 2. Data Contracts, Schemas & Interfaces

### Contract A: `hello.py`
```text
Field / Parameter | Type | Required | Constraint / Default
------------------|------|----------|---------------------
(none)            | -    | -        | no arguments
```

### Contract B: `Error & Edge-Case Behavior`
- **Empty / Missing Input:** not applicable
- **Invalid Input:** not applicable

---

## 3. Binary Acceptance Criteria (`AC-*`)

| ID | Requirement Statement | Verification Method | Target Bolt |
| :--- | :--- | :--- | :--- |
| `AC-01` | `python hello.py` prints `hello` and exits with code `0`. | `UNIT_TEST` | `Bolt 01` |
| `AC-02` | `python -m unittest discover -s tests` exits with code `0`. | `GATE_CMD` | `Bolt 01` |

---

## 4. Bolt Execution Plan (Incremental Production Slices)

### `Bolt 01`: `the command and its test`
- **Objective:** add `hello.py` and one test.
- **Files Allowed to Create/Modify:**
  - `hello.py`
  - `tests/test_hello.py`
- **Required Tests:** `tests/test_hello.py`
- **Acceptance Criteria Satisfied:** `AC-01`, `AC-02`

---

## 5. Dependency & Gate Enforcement Rules
- **Approved New Dependencies:** `None`
- **Forbidden Patterns:**
  - Hardcoded secrets, tokens, or absolute local machine paths.

- **Mandatory Gate Commands (`.prumo/config.json`):**
  1. Lint & static typecheck
  2. Automated test suite
  3. Production build & active plugins

---

## 6. Human Spec Freeze Sign-Off

- **Decision:** `PENDING`
- **Spec SHA-256 Digest:** `PENDING`
- **Human Notes:**
- **Approved By:** `PENDING`
- **Frozen At:** `PENDING`
- **Amendments:** `PENDING`
- **Last Amendment:** `PENDING`
"""

HELLO_PY = '''def main():
    print("hello")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

TEST_HELLO = '''import subprocess
import sys
import unittest
from pathlib import Path


class TestHello(unittest.TestCase):
    def test_prints_hello(self):
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent.parent / "hello.py")],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "hello")


if __name__ == "__main__":
    unittest.main()
'''

BOLT = """# Bolt Execution Record — Production Slice Summary

- **Loop:** `loop_01`
- **Bolt:** `bolt_01`
- **Generated By:** `builder` (Worker)
- **Completed At:** `2026-12-08T12:10:00Z`
- **Spec Reference:** `.prumo/artifacts/04_spec.md`
- **Attempt:** `1`
- **Bolt Status:** `READY_FOR_GATE`

---

## 1. Bolt Objective & Spec Alignment

- **Bolt Title:** `the command and its test`
- **Trigger Context:** `INITIAL_BUILD`
- **Trigger Reference:** `None`
- **Acceptance Criteria Addressed:** `AC-01`, `AC-02`

---

## 2. Files Created & Modified

- **Files:**
  - `hello.py`
  - `tests/test_hello.py`
- **Boundary Check:** both files are in the spec's allowed list.

---

## 3. Automated Tests & Pre-Gate Verification

- **Tests Added / Updated:** `tests/test_hello.py`
- **Commands Run Locally:** `python3 hello.py` exit 0; `python3 -m unittest discover -s tests` exit 0

---

## 4. Edge Cases, Constraints & Reviewer Notes

- **Edge Cases Handled:** none needed
- **New Dependencies Added:** `None`
- **Exclusion Compliance:** no `--name` flag, no packaging.

---

## 5. Release Changelog Snippet (Carry-Over to `07_release.md`)

- `hello.py` prints `hello`.

---

## 6. Human Bolt Check-In (Populated After `GATE` + `REVIEW`)

- **Decision:** `PENDING`
- **Human Steering Notes:**
- **Approved By:** `PENDING`
- **Recorded At:** `PENDING`
"""

REVIEW = """STATUS: APPROVED

# Blind Code Review — loop_01 / bolt_01

## Verdict
APPROVED.

## Per-criterion audit
- `AC-01`: `hello.py` prints `hello` and exits `0` — present in the diff.
- `AC-02`: `tests/test_hello.py` runs under unittest — present in the diff.

## Exclusions
No `--name` flag, no packaging found in the diff.
"""


if __name__ == "__main__":
    unittest.main()
