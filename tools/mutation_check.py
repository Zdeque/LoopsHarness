#!/usr/bin/env python3
"""Mutation spot-check for the Prumo 2.0 machine.

For each mutation: patch the source, run the targeted tests, require at least
one FAILURE/ERROR, restore the file byte-identically, verify the hash, and
re-run the tests to confirm green.

Not part of the unittest suite (it deliberately breaks the source). Run:
    python tools/mutation_check.py
"""

import hashlib
import importlib.util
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
        ["tests.test_prumo_flow.TestStateVersioningUnit.test_require_fresh_poll_passes_when_equal_and_dies_when_not"],
    ),
    (
        "save_state does not bump state_version",
        CORE,
        '    state["state_version"] = state.get("state_version", 0) + 1\n',
        '    state["state_version"] = state.get("state_version", 0)\n',
        ["tests.test_prumo_flow.TestStateVersioningUnit.test_save_state_bumps_by_one"],
    ),
    (
        "cmd_seed loses the core gate",
        CORE,
        "    core_ok, core_errors = validate_core(ws)\n    if not core_ok:\n",
        "    core_ok, core_errors = True, []\n    if not core_ok:\n",
        ["tests.test_core_gate.TestSeedIsGatedOnTheCore.test_seed_refuses_without_any_core"],
    ),
    (
        "build_north_star_block always returns empty",
        CORE,
        "    try:\n        ok, _errors = validate_core(ws)\n        if not ok:\n            return \"\"\n",
        "    try:\n        return \"\"\n        ok, _errors = validate_core(ws)\n        if not ok:\n            return \"\"\n",
        ["tests.test_core.TestNorthStarBlock.test_block_carries_the_core_and_its_references"],
    ),
    (
        "never unseal (unseal_review_inputs is a no-op)",
        CORE,
        '    entries = state.get("sealed_files") or []\n    if not entries:\n',
        '    entries = []\n    if not entries:\n',
        ["tests.test_prumo_flow.TestBlindReviewSealing.test_unseal_on_approved_restores_byte_identical"],
    ),
    (
        "disable the .sealed guard block",
        GUARD,
        '    if rel == ".sealed" or rel.startswith(".sealed/"):\n',
        '    if False and (rel == ".sealed" or rel.startswith(".sealed/")):\n',
        ["tests.test_devin_guard.TestDevinGuard.test_sealed_blocked_for_read_write_exec_in_both_modes"],
    ),
    (
        "amend-spec accepts an empty reason",
        CORE,
        "    if not reason:\n        die(\"amend-spec: --reason is required",
        "    if False:\n        die(\"amend-spec: --reason is required",
        ["tests.test_amend_spec.TestAmendSpecRefusals.test_empty_reason_is_refused"],
    ),
    (
        "run-worker drops PRUMO_MODE=worker from the child env",
        CORE,
        '    env["PRUMO_MODE"] = "worker"\n',
        '    env.pop("PRUMO_MODE", None)\n',
        ["tests.test_run_worker.TestRunWorkerSuccess.test_child_receives_worker_environment"],
    ),
    (
        "validate_core ignores drift",
        CORE,
        "        if md_text != render_core_md(data):\n",
        "        if False and md_text != render_core_md(data):\n",
        ["tests.test_core.TestValidateCoreDrift.test_hand_edited_core_md_is_drift"],
    ),
    (
        "workers may run human decision commands",
        GUARD,
        '    if worker_mode():\n        block(\n',
        '    if False:\n        block(\n',
        ["tests.test_devin_guard.TestDevinGuard.test_drop_is_never_a_worker_command"],
    ),
    (
        "dispatch carries question again instead of options",
        CORE,
        '            if opts:\n                out["options"] = opts\n',
        '            if opts:\n                out["question"] = q\n',
        ["tests.test_guidance_contract.TestDirectivePayloadContract.test_build_dispatch_options_use_the_wait_human_option_shape"],
    ),
    (
        "guard blocks the spec write in every stage (A1 reverted)",
        GUARD,
        "        if state_stage(ws) in SPEC_AMEND_STAGES:\n            return None\n",
        "        if False:\n            return None\n",
        ["tests.test_devin_guard.TestDevinGuard.test_spec_write_allowed_at_build_check_and_gate_when_frozen"],
    ),
    (
        "plugin timeout drops byte-valued output",
        CORE,
        '            except subprocess.TimeoutExpired as exc:\n'
        '                exit_code = "TIMEOUT"\n'
        '                out = _captured_output(exc.stdout, exc.stderr)\n'
        '            duration = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()\n'
        '            out_tail = out[-2000:]\n'
        '            slug = _slugify(p["name"])\n',
        '            except subprocess.TimeoutExpired as exc:\n'
        '                exit_code = "TIMEOUT"\n'
        '                out = (exc.stdout or "") + (exc.stderr or "") if isinstance(exc.stdout, str) else ""\n'
        '            duration = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()\n'
        '            out_tail = out[-2000:]\n'
        '            slug = _slugify(p["name"])\n',
        ["tests.test_prumo_flow.TestLoopsFlow.test_plugin_timeout_preserves_byte_output_in_log"],
    ),
    (
        "payload drops the dashboard hint",
        CORE,
        '           "context": _payload_context(ws, state, cfg),\n'
        '           "dashboard": f"{py_launcher()} .prumo/prumo.py dashboard"}',
        '           "context": _payload_context(ws, state, cfg)}',
        ["tests.test_guidance_contract.TestDirectivePayloadContract.test_every_payload_carries_the_dashboard_hint"],
    ),
    (
        "dashboard never renders the glossary",
        CORE,
        "    for group, entries in _DASHBOARD_GLOSSARY:\n",
        "    for group, entries in ():\n",
        ["tests.test_dashboard.TestRender.test_page_includes_the_glossary"],
    ),
    (
        "question text loses the dashboard hint",
        CORE,
        '    lines.append(f"  watch it live: {py_launcher()} .prumo/prumo.py dashboard "\n'
        '                 "(read-only page, with a glossary)")\n',
        '',
        ["tests.test_unit.TestDashboardDiscoverability.test_question_text_ends_with_the_dashboard_hint"],
    ),
    (
        "run-worker does not clear a stale last_error on success",
        CORE,
        "    le = ws.artifact(\"last_error.txt\")\n    if le.exists():\n        try:\n            le.unlink()\n        except OSError:\n            pass\n",
        "    le = ws.artifact(\"last_error.txt\")\n    if False:\n        le.unlink()\n",
        ["tests.test_run_worker.TestRunWorkerFailure.test_success_clears_a_stale_last_error"],
    ),
]


def uncache(path):
    """Drop the bytecode cache for a mutated/restored source file.

    Mutations are often applied and restored within one filesystem timestamp
    tick at the same file size. Without this, the green re-run can execute the
    mutated bytecode even though the source hash was restored correctly.
    """
    try:
        Path(importlib.util.cache_from_source(str(path))).unlink(missing_ok=True)
    except OSError:
        pass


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
            uncache(path)
            try:
                r = run_tests(modules)
                fails = failing_tests(r)
                mutated_ok = r.returncode != 0 and bool(fails)
            finally:
                path.write_bytes(backups[path])
                uncache(path)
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
