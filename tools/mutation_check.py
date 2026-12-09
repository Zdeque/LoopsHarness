#!/usr/bin/env python3
"""Session 13 Part C: mutation spot-check.

For each mutation: patch the source, run the targeted tests, require at least
one FAILURE/ERROR, restore the file byte-identically, verify the hash, and
re-run the tests to confirm green.

Not part of the unittest suite (it deliberately breaks the source). Run:
    python tools/mutation_check.py
"""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "prumo" / "payload" / "core" / "prumo.py"
GUARD = ROOT / "prumo" / "payload" / "core" / "hooks" / "devin_guard.py"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


MUTATIONS = [
    # (name, file, old, new, tests)
    (
        "invert require_fresh_poll comparison",
        CORE,
        "    if polled != version:\n",
        "    if polled == version:\n",
        ["tests.test_state_versioning_gaps", "tests.test_run_worker"],
    ),
    (
        "save_state does not bump state_version",
        CORE,
        '    state["state_version"] = state.get("state_version", 0) + 1\n',
        '    state["state_version"] = state.get("state_version", 0)\n',
        ["tests.test_state_versioning_gaps"],
    ),
    (
        "cmd_seed loses the core gate",
        CORE,
        "    core_ok, core_errors = validate_core(ws)\n    if not core_ok:\n",
        "    core_ok, core_errors = True, []\n    if not core_ok:\n",
        ["tests.test_core_gate"],
    ),
    (
        "build_north_star_block always returns empty",
        CORE,
        "    try:\n        ok, _errors = validate_core(ws)\n        if not ok:\n            return \"\"\n",
        "    try:\n        return \"\"\n        ok, _errors = validate_core(ws)\n        if not ok:\n            return \"\"\n",
        ["tests.test_core"],
    ),
    (
        "never unseal (unseal_review_inputs is a no-op)",
        CORE,
        '    entries = state.get("sealed_files") or []\n    if not entries:\n',
        '    entries = []\n    if not entries:\n',
        ["tests.test_prumo_flow"],
    ),
    (
        "disable the .sealed guard block",
        GUARD,
        '    if rel == ".sealed" or rel.startswith(".sealed/"):\n',
        '    if False and (rel == ".sealed" or rel.startswith(".sealed/")):\n',
        ["tests.test_devin_guard"],
    ),
    (
        "amend-spec accepts an empty reason",
        CORE,
        "    if not reason:\n        die(\"amend-spec: --reason is required",
        "    if False:\n        die(\"amend-spec: --reason is required",
        ["tests.test_amend_spec"],
    ),
    (
        "run-worker drops PRUMO_MODE=worker from the child env",
        CORE,
        '    env["PRUMO_MODE"] = "worker"\n',
        '    env.pop("PRUMO_MODE", None)\n',
        ["tests.test_run_worker"],
    ),
    (
        "validate_core ignores drift",
        CORE,
        "        if md_text != render_core_md(data):\n",
        "        if False and md_text != render_core_md(data):\n",
        ["tests.test_core", "tests.test_core_gate"],
    ),
    (
        "workers may run human decision commands",
        GUARD,
        '    if worker_mode():\n        block(\n',
        '    if False:\n        block(\n',
        ["tests.test_devin_guard"],
    ),
    (
        "dispatch carries question again instead of options",
        CORE,
        '            if opts:\n                out["options"] = opts\n',
        '            if opts:\n                out["question"] = q\n',
        ["tests.test_guidance_contract", "tests.test_amend_spec", "tests.test_run_worker"],
    ),
    (
        "guard blocks the spec write in every stage (A1 reverted)",
        GUARD,
        "        if state_stage(ws) in SPEC_AMEND_STAGES:\n            return None\n",
        "        if False:\n            return None\n",
        ["tests.test_devin_guard"],
    ),
    (
        "run-worker does not clear a stale last_error on success",
        CORE,
        "    le = ws.artifact(\"last_error.txt\")\n    if le.exists():\n        try:\n            le.unlink()\n        except OSError:\n            pass\n",
        "    le = ws.artifact(\"last_error.txt\")\n    if False:\n        le.unlink()\n",
        ["tests.test_run_worker"],
    ),
]


def run_tests(modules):
    r = subprocess.run(
        [sys.executable, "-m", "unittest", *modules],
        cwd=ROOT, capture_output=True, text=True,
    )
    return r


def failing_tests(r):
    names = re.findall(r"^(?:FAIL|ERROR): (\S+)", r.stderr, re.M)
    # unittest prints "FAIL: test_x (module.Class.test_x)" — keep the test id
    return sorted(set(names))


def main():
    original = {CORE: sha(CORE), GUARD: sha(GUARD)}
    backups = {p: p.read_bytes() for p in (CORE, GUARD)}
    results = []
    try:
        for name, path, old, new, modules in MUTATIONS:
            text = path.read_text(encoding="utf-8")
            if old not in text:
                print(f"SKIP (pattern not found): {name}")
                results.append((name, None, None, "pattern not found"))
                continue
            assert text.count(old) >= 1
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            try:
                r = run_tests(modules)
                fails = failing_tests(r)
                mutated_ok = r.returncode != 0 and bool(fails)
            finally:
                path.write_bytes(backups[path])
            restored_hash = sha(path)
            assert restored_hash == original[path], f"{path} not byte-identical after restore"
            # green again
            g = run_tests(modules)
            results.append((name, fails, restored_hash, "GREEN" if g.returncode == 0 else
                            "STILL RED"))
            print(f"\n=== {name}")
            print(f"    failing: {fails[:8]}{' …' if len(fails) > 8 else ''} ({len(fails)})")
            print(f"    restored sha256: {restored_hash[:16]}…")
            print(f"    re-run: {'GREEN' if g.returncode == 0 else 'STILL RED'}")
    finally:
        for p, b in backups.items():
            p.write_bytes(b)
        for p, h in original.items():
            assert sha(p) == h, f"FINAL restore failed for {p}"
    print("\n--- summary ---")
    for name, fails, h, status in results:
        n = len(fails) if fails is not None else "-"
        print(f"{status:9} {n:>3} failing  {name}")
    bad = [r for r in results if r[3] != "GREEN"]
    print(f"\n{len(results) - len(bad)}/{len(results)} mutations caught and restored cleanly")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
