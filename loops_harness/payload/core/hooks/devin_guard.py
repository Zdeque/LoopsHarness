#!/usr/bin/env python3
"""LOOPS guard hook for Devin CLI/Desktop and Claude Code (experimental).

Standard-library only. Reads the hook payload as JSON on stdin. Usage:

    python devin_guard.py record       # PostToolUse ask_user_question / AskUserQuestion
    python devin_guard.py exec-guard   # PreToolUse exec / Bash
    python devin_guard.py write-guard  # PreToolUse edit|write|apply_patch / Write|Edit|MultiEdit

Exit 0 allows the call; exit 2 blocks it, with the reason on stderr.
The guard never blocks when it cannot understand the payload — the CLI's own
approver validation is the primary enforcement; this hook is a second line.
"""

import json
import os
import re
import shlex
import sys
from pathlib import Path

HUMAN_COMMANDS = (
    "seed", "choose", "proto", "approve-spec", "amend-spec", "next-bolt", "steer",
    "finish-build", "confirm-deploy", "reset-breaker", "close-loop", "rework",
    "core",
)

# Inline-code indicators that a script intends to write, not read.
PY_WRITE_INDICATORS = (
    "'w'", '"w"', "'a'", '"a"', "'wb'", '"wb"', "'ab'", '"ab"',
    "write_text", "write_bytes", "shutil.copy", "shutil.copytree",
    "shutil.move", "os.replace", "os.rename", "os.remove", "os.unlink",
    "unlink", "rmtree", "truncate",
)

# Release verbs the publisher must never run — the human deploys.
RELEASE_PATTERNS = (
    (re.compile(r"(?:^|[\s;&|(])git\s+push(?:\s|$)"), "git push"),
    (re.compile(r"(?:^|[\s;&|(])gh\s+pr\s+merge(?:\s|$)"), "gh pr merge"),
    (re.compile(r"(?:^|[\s;&|(])gh\s+release\s+create(?:\s|$)"), "gh release create"),
    (re.compile(r"(?:^|[\s;&|(])npm\s+publish(?:\s|$)"), "npm publish"),
    (re.compile(r"(?:^|[\s;&|(])twine\s+upload(?:\s|$)"), "twine upload"),
    (re.compile(r"(?:^|[\s;&|(])cargo\s+publish(?:\s|$)"), "cargo publish"),
    (re.compile(r"(?:^|[\s;&|(])docker\s+push(?:\s|$)"), "docker push"),
    (re.compile(r"(?:^|[\s;&|(])poetry\s+publish(?:\s|$)"), "poetry publish"),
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


# Stages in which amending a frozen spec is legal. This mirrors
# AMEND_SPEC_STAGES in loops.py (cmd_amend_spec); tests/test_devin_guard.py
# pins the two together.
SPEC_AMEND_STAGES = ("BUILD", "BOLT_CHECK")


def spec_is_frozen(ws):
    try:
        state = json.loads((ws / "state.json").read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return False
        return bool(state.get("spec_hash"))
    except Exception:
        return False


def state_stage(ws):
    """Current stage, or "" when state.json is missing/unreadable/malformed."""
    try:
        state = json.loads((ws / "state.json").read_text(encoding="utf-8"))
        stage = state.get("stage") if isinstance(state, dict) else None
        return stage if isinstance(stage, str) else ""
    except Exception:
        return ""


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
    # .loops/.tmp/ is harness-owned scratch (e.g. the run-worker prompt file).
    # It is never a deliverable and never authoritative: the CLI writes it and
    # deletes it on every path, so nobody is blocked from touching it.
    if rel == ".tmp" or rel.startswith(".tmp/"):
        return None
    if rel == "state.json":
        return "state.json is owned by the loops.py CLI; never edit it directly"
    if rel == "audit.log":
        return "audit.log is tamper-evident and owned by the loops.py CLI"
    if rel == "history" or rel.startswith("history/"):
        return "history/ is immutable archive; never modify it"
    if rel == ".sealed" or rel.startswith(".sealed/"):
        return ("sealed artifacts are hidden from review on purpose; "
                ".loops/.sealed/ is off limits in every mode")
    # The core is the human's innermost ring. In the main human-steered
    # session the orchestrator may draft it from the user's answers (that is
    # the designed exception); workers never touch it.
    if worker_mode() and rel in ("core.md", "core.json"):
        return f"{rel} is human-owned; workers never edit the project core"
    if rel == "artifacts/04_spec.md" and spec_is_frozen(ws):
        # The freeze is enforced by the CLI: `gate` compares the SHA-256 digest
        # and exits 2 on any edit that did not come through `amend-spec`. This
        # hook therefore only answers "is editing legal *right now*". It is, at
        # BUILD and BOLT_CHECK — the stages `amend-spec` accepts — because that
        # is the documented amend flow: edit 04_spec.md, then amend-spec to
        # re-freeze and audit it. Blocking the edit everywhere made that flow
        # impossible for `edit`-tool users while shell heredocs slipped past it.
        if state_stage(ws) in SPEC_AMEND_STAGES:
            return None
        return ("04_spec.md is frozen; amending is legal only at BUILD or "
                "BOLT_CHECK via amend-spec")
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


def consume_approval(record):
    """Burn a single-use approval token; tolerant of races and permissions."""
    try:
        record.unlink()
    except OSError:
        pass


def _extract_command(payload):
    ti = payload.get("tool_input") or {}
    if not isinstance(ti, dict):
        return ""
    command = ti.get("command") or ""
    return command if isinstance(command, str) else ""


def _shell_chunks(command):
    """Split on &&, ||, ;, | and newlines — but never inside quotes."""
    chunks, current, quote, i = [], [], "", 0
    while i < len(command):
        ch = command[i]
        if quote:
            current.append(ch)
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
            current.append(ch)
        elif command[i:i + 2] in ("&&", "||"):
            chunks.append("".join(current))
            current = []
            i += 1
        elif ch in ";|\n":
            chunks.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    chunks.append("".join(current))
    return chunks


def _split_segments(command):
    """Split a shell line into simple-command argument lists, best effort."""
    segments = []
    for chunk in _shell_chunks(command):
        try:
            argv = shlex.split(chunk, comments=False)
        except ValueError:
            argv = chunk.split()
        if argv:
            segments.append(argv)
    return segments


def _positional(argv):
    return [a for a in argv if not a.startswith("-")]


def _tee_targets_protected(argv, ws):
    """tee writes to every positional argument (skipping -a/-i and friends)."""
    return _any_protected(_positional(argv), ws)


def _is_loops_root(path):
    """True when path names the .loops directory itself, not something inside it."""
    return path.replace("\\", "/").rstrip("/").endswith(".loops")


def _cp_targets_loops_root(argv):
    """cp/mv whose destination is the .loops directory itself."""
    positional = _positional(argv)
    return len(positional) >= 2 and _is_loops_root(positional[-1])


def _cp_targets_protected(argv, ws):
    """cp/mv write to their destination: last positional, or mv -t DIR."""
    for idx, arg in enumerate(argv[1:], start=1):
        if arg in ("-t", "--target-directory"):
            if idx + 1 < len(argv):
                return protected_path_reason(argv[idx + 1], ws)
        elif arg.startswith("--target-directory="):
            return protected_path_reason(arg.split("=", 1)[1], ws)
    positional = _positional(argv)
    if len(positional) < 2:
        return None
    return protected_path_reason(positional[-1], ws)


def _delete_targets_protected(argv, ws):
    """rm deletes every positional argument."""
    return _any_protected(_positional(argv), ws)


def _any_protected(paths, ws):
    for path in paths:
        reason = protected_path_reason(path, ws)
        if reason:
            return reason
    return None


def _sed_targets_protected(argv, ws):
    """sed -i writes to every positional argument after the script (and -e/-f)."""
    targets = []
    skip = False
    for arg in argv[1:]:
        if skip:
            skip = False
            continue
        if arg in ("-e", "-f", "-l"):
            skip = True
            continue
        if arg.startswith("-"):
            continue
        targets.append(arg)
    return _any_protected(targets[1:], ws)  # targets[0] is the sed script


def _inline_code_targets_protected(code, ws):
    """Conservative: a protected path literal AND a write indicator, or nothing."""
    if not any(indicator in code for indicator in PY_WRITE_INDICATORS):
        return None
    for m in re.finditer(r"""['"]([^'"\n]+)['"]""", code):
        reason = protected_path_reason(m.group(1), ws)
        if reason:
            return reason
    return None


def _sealed_read_targets_protected(command, ws):
    """Any path token reaching into .loops/.sealed/ — reading it is blocked too."""
    for token in re.findall(r"[^\s;&|'\"()<>=]+", command):
        reason = protected_path_reason(token, ws)
        if reason and "sealed" in reason:
            return reason
    return None


def _exec_targets_protected(command, ws):
    """Heuristic: shell redirection or in-place tools writing to protected paths."""
    for m in re.finditer(r"(?:>>?|tee\s+|sed\s+-i[^\n]*?)\s*([^\s;&|]+)", command):
        reason = protected_path_reason(m.group(1), ws)
        if reason:
            return reason
    reason = _sealed_read_targets_protected(command, ws)
    if reason:
        return reason
    for argv in _split_segments(command):
        name = os.path.basename(argv[0])
        if name in ("rm", "rmdir") and any(_is_loops_root(a) for a in _positional(argv)):
            return "the .loops directory is owned by the loops.py CLI; never delete it"
        if name in ("cp", "mv") and _cp_targets_loops_root(argv):
            return "the .loops directory is owned by the loops.py CLI; never replace it"
        if name in ("cp", "mv"):
            reason = _cp_targets_protected(argv, ws)
        elif name == "rm":
            reason = _delete_targets_protected(argv, ws)
        elif name == "tee":
            reason = _tee_targets_protected(argv, ws)
        elif name == "sed" and any(a.startswith("-i") for a in argv[1:]):
            reason = _sed_targets_protected(argv, ws)
        elif re.fullmatch(r"python[0-9.]*", name):
            reason = None
            for idx, arg in enumerate(argv[:-1]):
                if arg == "-c":
                    reason = _inline_code_targets_protected(argv[idx + 1], ws)
                    break
        else:
            reason = None
        if reason:
            return reason
    return None


def _unquoted(command):
    """Drop quoted spans so verbs inside commit messages/prose do not match."""
    return re.sub(r"'[^']*'|\"[^\"]*\"", " ", command)


def _release_command(command):
    """Name of a destructive release verb in command, or None."""
    flat = _unquoted(command)
    for pattern, label in RELEASE_PATTERNS:
        if pattern.search(flat):
            return label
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

    # 2. release verbs belong to the human once the loop reaches PUBLISH
    if state_stage(ws) == "PUBLISH":
        release = _release_command(command)
        if release:
            block(
                f"'{release}' is the human's step: at PUBLISH the publisher prepares "
                "the release runbook (07_release.md) and the human deploys. Show the "
                "runbook and ask the user (ask_user_question) instead of deploying."
            )

    # 3. human-only loops.py commands need an approval record for this turn
    if "loops.py" not in command:
        sys.exit(0)
    invoked = [t for t in HUMAN_COMMANDS if re.search(r"(?:^|\s)" + re.escape(t) + r"(?:\s|$)", command)]
    if not invoked:
        sys.exit(0)
    session_id = payload.get("session_id", "")
    prompt_id = payload.get("prompt_id", "")
    record = approval_path(ws, session_id, prompt_id) if session_id and prompt_id else None
    if record is not None and record.exists():
        consume_approval(record)  # single use: one approval, one command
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


def _write_targets(payload):
    """Every path a write-ish tool would touch, across platforms."""
    ti = payload.get("tool_input") or {}
    if not isinstance(ti, dict):
        return []
    targets = []
    for key in ("file_path", "path", "notebook_path"):
        value = ti.get(key)
        if isinstance(value, str) and value:
            targets.append(value)
    edits = ti.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, dict):
                value = edit.get("file_path") or edit.get("path")
                if isinstance(value, str) and value:
                    targets.append(value)
    return targets


def cmd_write_guard(payload):
    ws = find_workspace()
    if ws is None:
        sys.exit(0)
    for path_str in _write_targets(payload):
        reason = protected_path_reason(path_str, ws)
        if reason:
            block(reason)
    sys.exit(0)


def main():
    if len(sys.argv) < 2:
        sys.exit(0)
    payload = load_payload()
    if not isinstance(payload, dict):
        sys.exit(0)
    mode = sys.argv[1]
    try:
        if mode == "record":
            cmd_record(payload)
        elif mode == "exec-guard":
            cmd_exec_guard(payload)
        elif mode == "write-guard":
            cmd_write_guard(payload)
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)  # a crashing guard breaks every tool call; fail open
    sys.exit(0)


if __name__ == "__main__":
    main()
