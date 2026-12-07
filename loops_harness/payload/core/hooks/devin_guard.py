#!/usr/bin/env python3
"""LOOPS guard hook for Devin CLI/Desktop (experimental, defense-in-depth).

Standard-library only. Reads the hook payload as JSON on stdin. Usage:

    python devin_guard.py record       # PostToolUse ask_user_question
    python devin_guard.py exec-guard   # PreToolUse exec
    python devin_guard.py write-guard  # PreToolUse edit|write|apply_patch

Exit 0 allows the call; exit 2 blocks it, with the reason on stderr.
The guard never blocks when it cannot understand the payload — the CLI's own
approver validation is the primary enforcement; this hook is a second line.
"""

import json
import os
import re
import sys
from pathlib import Path

HUMAN_COMMANDS = (
    "seed", "choose", "proto", "approve-spec", "next-bolt", "steer",
    "finish-build", "confirm-deploy", "reset-breaker", "close-loop", "rework",
    "core",
)


def find_workspace():
    """Walk up from cwd looking for a .loops directory."""
    here = Path.cwd().resolve()
    for candidate in [here, *here.parents]:
        if (candidate / ".loops").is_dir():
            return candidate / ".loops"
    return None


def sanitize_id(value):
    return re.sub(r"[^A-Za-z0-9._-]", "_", value or "")[:120]


def block(reason):
    sys.stderr.write(f"LOOPS guard: {reason}\n")
    sys.exit(2)


def load_payload():
    try:
        return json.load(sys.stdin)
    except Exception:
        return {}


def approval_path(ws, session_id, prompt_id):
    return ws / ".approvals" / f"{sanitize_id(session_id)}_{sanitize_id(prompt_id)}.json"


def spec_is_frozen(ws):
    try:
        state = json.loads((ws / "state.json").read_text(encoding="utf-8"))
        return bool(state.get("spec_hash"))
    except Exception:
        return False


def worker_mode():
    """True in an isolated worker sub-session (LOOPS_MODE=worker)."""
    return os.environ.get("LOOPS_MODE") == "worker"


def protected_path_reason(path_str, ws):
    """Return a block reason if path_str names a protected file, else None."""
    p = path_str.replace("\\", "/")
    if "/.loops/" in p:
        rel = p.split("/.loops/", 1)[1]
    elif p.startswith(".loops/"):
        rel = p[len(".loops/"):]
    else:
        return None
    if rel == "state.json":
        return "state.json is owned by the loops.py CLI; never edit it directly"
    if rel == "audit.log":
        return "audit.log is tamper-evident and owned by the loops.py CLI"
    if rel.startswith("history/"):
        return "history/ is immutable archive; never modify it"
    # The core is the human's innermost ring. In the main human-steered
    # session the orchestrator may draft it from the user's answers (that is
    # the designed exception); workers never touch it.
    if worker_mode() and rel in ("core.md", "core.json"):
        return f"{rel} is human-owned; workers never edit the project core"
    if rel == "artifacts/04_spec.md" and spec_is_frozen(ws):
        return "04_spec.md is frozen (spec_hash set); edits invalidate the digest"
    return None


def cmd_record(payload):
    ws = find_workspace()
    if ws is None:
        sys.exit(0)
    session_id = payload.get("session_id", "")
    prompt_id = payload.get("prompt_id", "")
    if not session_id or not prompt_id:
        sys.exit(0)
    approvals = ws / ".approvals"
    approvals.mkdir(parents=True, exist_ok=True)
    record = approval_path(ws, session_id, prompt_id)
    try:
        record.write_text(json.dumps({
            "session_id": session_id,
            "prompt_id": prompt_id,
            "event": "ask_user_question",
        }) + "\n", encoding="utf-8")
    except OSError:
        pass
    sys.exit(0)


def _extract_command(payload):
    ti = payload.get("tool_input") or {}
    return ti.get("command") or ""


def _exec_targets_protected(command, ws):
    """Heuristic: shell redirection or in-place tools writing to protected paths."""
    for m in re.finditer(r"(?:>>?|tee\s+|sed\s+-i[^\n]*?)\s*([^\s;&|]+)", command):
        reason = protected_path_reason(m.group(1), ws)
        if reason:
            return reason
    return None


def cmd_exec_guard(payload):
    ws = find_workspace()
    if ws is None:
        sys.exit(0)
    command = _extract_command(payload)
    if not command:
        sys.exit(0)

    # 1. protected-path writes through the shell
    reason = _exec_targets_protected(command, ws)
    if reason:
        block(reason)

    # 2. human-only loops.py commands need an approval record for this turn
    if "loops.py" not in command:
        sys.exit(0)
    invoked = [t for t in HUMAN_COMMANDS if re.search(r"(?:^|\s)" + re.escape(t) + r"(?:\s|$)", command)]
    if not invoked:
        sys.exit(0)
    session_id = payload.get("session_id", "")
    prompt_id = payload.get("prompt_id", "")
    record = approval_path(ws, session_id, prompt_id) if session_id and prompt_id else None
    if record is not None and record.exists():
        sys.exit(0)  # the user was asked this turn
    if "--approved-by" not in command:
        block(
            f"'{'/'.join(invoked)}' is a human decision command. Ask the user first "
            "(ask_user_question), then run it with --approved-by <their name>."
        )
    # has --approved-by but the user was never asked this turn
    block(
        f"'{'/'.join(invoked)}' was run without asking the user first. "
        "Use ask_user_question in this turn before recording a human decision."
    )


def cmd_write_guard(payload):
    ws = find_workspace()
    if ws is None:
        sys.exit(0)
    ti = payload.get("tool_input") or {}
    path_str = ti.get("file_path") or ti.get("path") or ti.get("notebook_path") or ""
    if not path_str:
        sys.exit(0)
    reason = protected_path_reason(str(path_str), ws)
    if reason:
        block(reason)
    sys.exit(0)


def main():
    if len(sys.argv) < 2:
        sys.exit(0)
    payload = load_payload()
    mode = sys.argv[1]
    if mode == "record":
        cmd_record(payload)
    elif mode == "exec-guard":
        cmd_exec_guard(payload)
    elif mode == "write-guard":
        cmd_write_guard(payload)
    sys.exit(0)


if __name__ == "__main__":
    main()
