#!/usr/bin/env python3
"""Mutation testing for the LOOPS harness.

Copies the repo into a temp dir, applies one known mutation to core/loops.py,
and runs the unittest target expected to catch it. If the tests still pass,
the mutation survived — meaning the suite has a hole.

Usage: python scripts/mutation_check.py [--list] [--only NAME]
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Each mutation: (name, what it breaks, old text, new text, unittest target)
MUTATIONS = [
    (
        "invert_hash_check",
        "spec tamper is never detected",
        "if actual != stored:",
        "if actual == stored:",
        "tests.test_guards.TestGuards.test_digest_line_edit_allowed_other_edit_tamper",
    ),
    (
        "scope_check_always_passes",
        "out-of-scope files are never caught",
        '    if not cfg.get("scope_check", False):\n        return "SKIPPED", [], []',
        '    if not cfg.get("scope_check", False):\n        return "SKIPPED", [], []\n    return "PASS", [], []',
        "tests.test_guards.TestGuards.test_out_of_scope_file_fails_gate",
    ),
    (
        "worker_guard_disabled",
        "workers can drive the machine",
        "def check_worker_guard():\n",
        "def check_worker_guard():\n    return\n",
        "tests.test_guards.TestGuards.test_worker_mode_refuses_state_changing_commands",
    ),
    (
        "baseline_check_removed",
        "stale artifacts satisfy retries",
        "def check_baseline_changed(ws, state, stage):",
        "def check_baseline_changed(ws, state, stage):\n    return True, []",
        "tests.test_guards.TestGuards.test_stale_baseline_blocks_advance",
    ),
    (
        "approver_always_valid",
        "AI-named approvals accepted",
        "def validate_approver(name, cfg):",
        "def validate_approver(name, cfg):\n    return True, ''",
        "tests.test_guards.TestGuards.test_ai_approver_exit_5",
    ),
    (
        "spec_lint_skipped",
        "subjective acceptance criteria pass",
        "spec_errors = lint_spec(spec_text)",
        "spec_errors = []",
        "tests.test_guards.TestGuards.test_subjective_ac_word_blocks_advance",
    ),
    (
        "timeout_ignored",
        "gates hang forever instead of timing out",
        "timeout = g.get(\"timeout_sec\", default_timeout)",
        "timeout = None",
        "tests.test_guards.TestGuards.test_gate_timeout_fails",
    ),
    (
        "audit_chain_broken",
        "audit log tampering undetectable",
        "def verify_audit(path):",
        "def verify_audit(path):\n    return 'PASS', ''",
        "tests.test_unit.TestAuditChain.test_tampered_fails",
    ),
]


def copy_repo(dest):
    for name in ("core", "templates", "plugins", "tests", "install.py"):
        src = REPO_ROOT / name
        if src.is_dir():
            shutil.copytree(src, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, dest / name)


def apply_mutation(loops_path, old, new):
    text = loops_path.read_text(encoding="utf-8")
    if old not in text:
        return False
    loops_path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return True


def run_mutation(name, old, new, target, verbose=False):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d) / "repo"
        tmp.mkdir()
        copy_repo(tmp)
        loops_path = tmp / "core" / "loops.py"
        if not apply_mutation(loops_path, old, new):
            return "ERROR", "mutation text not found in core/loops.py"
        # tests import core/loops.py from the copied tree: point them there by
        # running inside the copy (REPO_ROOT resolves relative to the test file)
        r = subprocess.run(
            [sys.executable, "-m", "unittest", target],
            cwd=tmp, capture_output=True, text=True,
        )
        if verbose:
            sys.stdout.write(r.stdout[-2000:] + r.stderr[-2000:])
        if r.returncode == 0:
            return "SURVIVED", "tests passed despite the mutation"
        return "KILLED", ""


def main():
    p = argparse.ArgumentParser(description="LOOPS mutation checker")
    p.add_argument("--list", action="store_true")
    p.add_argument("--only", default=None)
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args()

    if args.list:
        for name, desc, *_ in MUTATIONS:
            print(f"{name}: {desc}")
        return 0

    mutations = MUTATIONS
    if args.only:
        mutations = [m for m in MUTATIONS if m[0] == args.only]
        if not mutations:
            sys.stderr.write(f"no mutation named {args.only}\n")
            return 2

    failures = 0
    for name, desc, old, new, target in mutations:
        print(f"[{name}] {desc} ... ", end="", flush=True)
        outcome, detail = run_mutation(name, old, new, target, verbose=args.verbose)
        print(outcome + (f" ({detail})" if detail else ""))
        if outcome != "KILLED":
            failures += 1

    print()
    if failures:
        print(f"MUTATION CHECK FAILED: {failures} mutation(s) survived or errored")
        return 1
    print(f"mutation check passed: all {len(mutations)} mutations killed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
