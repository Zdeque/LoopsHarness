#!/usr/bin/env python3
"""Prumo guard hook for Devin CLI/Desktop and Claude Code (experimental).

Standard-library only. Reads the hook payload as JSON on stdin. Usage:

    python devin_guard.py record       # PostToolUse ask_user_question / AskUserQuestion
    python devin_guard.py exec-guard   # PreToolUse exec / Bash
    python devin_guard.py write-guard  # PreToolUse edit|write|apply_patch / Write|Edit|MultiEdit
    python devin_guard.py read-guard   # PreToolUse read|grep|glob / Read|Grep|Glob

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
    "seed", "approve-spec", "amend-spec", "next-bolt", "steer", "reset-breaker",
    "close-loop", "drop", "rework", "core",
)

# Inline-code indicators that a script intends to write, not read.
PY_WRITE_INDICATORS = (
    "'w'", '"w"', "'a'", '"a"', "'wb'", '"wb"', "'ab'", '"ab"',
    "write_text", "write_bytes", "shutil.copy", "shutil.copytree",
    "shutil.move", "os.replace", "os.rename", "os.remove", "os.unlink",
    "unlink", "rmtree", "truncate",
)

def find_workspace():
    """Walk up from cwd looking for a .prumo directory."""
    here = Path.cwd().resolve()
    for candidate in [here, *here.parents]:
        if (candidate / ".prumo").is_dir():
            return candidate / ".prumo"
    return None


def sanitize_id(value):
    return re.sub(r"[^A-Za-z0-9._-]", "_", value or "")[:120]


def block(reason):
    sys.stderr.write(f"Prumo guard: {reason}\n")
    sys.exit(2)


def load_payload():
    try:
        return json.load(sys.stdin)
    except Exception:
        return {}


def approval_path(ws, session_id, prompt_id):
    return ws / ".approvals" / f"{sanitize_id(session_id)}_{sanitize_id(prompt_id)}.json"


# Stages in which amending a frozen spec is legal. This mirrors
# AMEND_SPEC_STAGES in prumo.py (cmd_amend_spec); tests/test_devin_guard.py
# pins the two together.
SPEC_AMEND_STAGES = ("BUILD", "CHECK", "GATE")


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
    """True in an isolated worker sub-session (PRUMO_MODE=worker)."""
    return os.environ.get("PRUMO_MODE") == "worker"


def protected_path_reason(path_str, ws):
    """Return a block reason if path_str names a protected file, else None."""
    p = path_str.replace("\\", "/")
    if "/.prumo/" in p:
        rel = p.split("/.prumo/", 1)[1]
    elif p.startswith(".prumo/"):
        rel = p[len(".prumo/"):]
    else:
        return None
    # .prumo/.tmp/ is harness-owned scratch (e.g. the run-worker prompt file).
    # It is never a deliverable and never authoritative: the CLI writes it and
    # deletes it on every path, so nobody is blocked from touching it.
    if rel == ".tmp" or rel.startswith(".tmp/"):
        return None
    if rel == "state.json":
        return "state.json is owned by the prumo.py CLI; never edit it directly"
    if rel == "audit.log":
        return "audit.log is tamper-evident and owned by the prumo.py CLI"
    if rel == "history" or rel.startswith("history/"):
        return "history/ is immutable archive; never modify it"
    if rel == ".sealed" or rel.startswith(".sealed/"):
        return ("sealed artifacts are hidden from review on purpose; "
                ".prumo/.sealed/ is off limits in every mode")
    # Workers execute inside a contract; they never rewrite the harness that
    # enforces it. The human-steered orchestrator may still repair or update
    # these files when the user asks, so this protection is worker-only.
    if worker_mode() and (
        rel in ("prumo.py", "config.json")
        or rel in ("hooks", "plugins", "templates")
        or rel.startswith(("hooks/", "plugins/", "templates/"))
    ):
        return f"{rel} is harness tooling; workers never edit it"

    # The core is the human's innermost ring. In the main human-steered
    # session the orchestrator may draft it from the user's answers (that is
    # the designed exception); workers never touch it.
    if worker_mode() and rel in ("core.md", "core.json"):
        return f"{rel} is human-owned; workers never edit the project core"
    if rel == "artifacts/01_spec.md" and spec_is_frozen(ws):
        # The freeze is enforced by the CLI: `gate` compares the SHA-256 digest
        # and exits 2 on any edit that did not come through `amend-spec`. A
        # frozen contract is never worker-editable; builders implement it and
        # reviewers audit it, they do not rewrite it.
        if worker_mode():
            return "01_spec.md is frozen; workers never edit it after human approval"
        # In the human session the documented amend flow is "edit 01_spec.md,
        # then amend-spec to re-freeze and audit it", so editing is legal only
        # in the stages where amend-spec can ratify the edit.
        if state_stage(ws) in SPEC_AMEND_STAGES:
            return None
        return ("01_spec.md is frozen; amending is legal only at BUILD, CHECK, "
                "or GATE via amend-spec")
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
    """True when path names the .prumo directory itself, not something inside it."""
    return path.replace("\\", "/").rstrip("/").endswith(".prumo")


def _cp_targets_loops_root(argv):
    """cp/mv whose destination is the .prumo directory itself."""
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
    """sed -i writes input files, never the script operand(s).

    sed's first positional operand is the script only when no -e/-f script was
    supplied. Treating it as a file is harmless, but treating it as the script
    when -e was used misses the real first input file.
    """
    positional = []
    script_supplied = False
    skip = False
    end_options = False
    for arg in argv[1:]:
        if skip:
            skip = False
            continue
        if end_options:
            positional.append(arg)
            continue
        if arg == "--":
            end_options = True
            continue
        if arg in ("-e", "-f", "--expression", "--file"):
            script_supplied = True
            skip = True
            continue
        if arg == "-l":
            skip = True
            continue
        if (arg.startswith("--expression=") or arg.startswith("--file=")
                or (arg.startswith("-e") and len(arg) > 2)
                or (arg.startswith("-f") and len(arg) > 2)):
            script_supplied = True
            continue
        if arg.startswith("-"):
            continue
        positional.append(arg)
    targets = positional if script_supplied else positional[1:]
    return _any_protected(targets, ws)


def _sed_in_place(argv):
    """True when a sed argv uses a short or long in-place option.

    Short sed options may be clustered (`sed -ni`). Stop scanning a cluster at
    -e/-f/-l because the rest of the token is that option's argument, not more
    flags.
    """
    for arg in argv[1:]:
        if arg == "--in-place" or arg.startswith("--in-place="):
            return True
        if not arg.startswith("-") or arg.startswith("--") or arg == "-":
            continue
        for ch in arg[1:]:
            if ch == "i":
                return True
            if ch in "efl":
                break
    return False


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
    """Any path token reaching into .prumo/.sealed/ — reading it is blocked too."""
    for token in re.findall(r"[^\s;&|'\"()<>=]+", command):
        reason = protected_path_reason(token, ws)
        if reason and "sealed" in reason:
            return reason
    return None


def _shell_token_at(command, start):
    """Read a shell word starting at start, honoring quotes. Best effort."""
    token = []
    quote = ""
    i = start
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == quote:
                quote = ""
            else:
                token.append(ch)
        elif ch in "'\"":
            quote = ch
        elif ch.isspace() or ch in ";&|<>()":
            break
        else:
            token.append(ch)
        i += 1
    return "".join(token)


def _shell_redirection_targets(command):
    """Targets of `>`/`>>` outside quotes, preserving quoted target paths."""
    targets = []
    quote = ""
    i = 0
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == ">":
            j = i + 1
            if j < len(command) and command[j] == ">":
                j += 1
            while j < len(command) and command[j].isspace():
                j += 1
            # 2>&1 duplicates a descriptor; it does not write a file path.
            if j < len(command) and command[j] != "&":
                target = _shell_token_at(command, j)
                if target:
                    targets.append(target)
        i += 1
    return targets


def _exec_targets_protected(command, ws):
    """Heuristic: shell redirection or in-place tools writing to protected paths."""
    # Redirection operators inside quotes are prose, not shell syntax. The scan
    # is quote-aware so commit messages do not false-positive, while command-
    # specific cp/mv/rm/python checks below still inspect the original words.
    for target in _shell_redirection_targets(command):
        reason = protected_path_reason(target, ws)
        if reason:
            return reason
    reason = _sealed_read_targets_protected(command, ws)
    if reason:
        return reason
    for argv in _split_segments(command):
        name = os.path.basename(argv[0])
        if name in ("rm", "rmdir") and any(_is_loops_root(a) for a in _positional(argv)):
            return "the .prumo directory is owned by the prumo.py CLI; never delete it"
        if name in ("cp", "mv") and _cp_targets_loops_root(argv):
            return "the .prumo directory is owned by the prumo.py CLI; never replace it"
        if name in ("cp", "mv"):
            reason = _cp_targets_protected(argv, ws)
        elif name == "rm":
            reason = _delete_targets_protected(argv, ws)
        elif name == "tee":
            reason = _tee_targets_protected(argv, ws)
        elif name == "sed" and _sed_in_place(argv):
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

    # 2. human-only prumo.py commands need an approval record for this turn
    if "prumo.py" not in command:
        sys.exit(0)
    invoked = [t for t in HUMAN_COMMANDS if re.search(r"(?:^|\s)" + re.escape(t) + r"(?:\s|$)", command)]
    if "core" in invoked and not re.search(r"(?:^|\s)--(?:init|render-md)(?:\s|$)", command):
        # bare `core` and `core --check` only validate; they write nothing and
        # need no human approval checkpoint.
        invoked.remove("core")
    if not invoked:
        sys.exit(0)
    if worker_mode():
        block(
            f"workers never run human decision commands ('{'/'.join(invoked)}'); "
            "return the work to the orchestrator instead."
        )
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


def _read_targets(payload):
    """Filesystem targets of read/grep/glob tool payloads, across platforms."""
    ti = payload.get("tool_input") or {}
    if not isinstance(ti, dict):
        return []
    targets = []

    def add(value):
        if isinstance(value, str) and value:
            targets.append(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item:
                    targets.append(item)

    for key in ("file_path", "path", "notebook_path", "glob", "glob_pattern"):
        add(ti.get(key))
    tool_name = payload.get("tool_name")
    if isinstance(tool_name, str) and tool_name.lower() == "glob":
        # In Glob the search pattern itself is a filesystem pattern. In Grep it
        # is the text regex instead, so it is deliberately not included there.
        add(ti.get("pattern"))
    return targets


def cmd_read_guard(payload):
    ws = find_workspace()
    if ws is None:
        sys.exit(0)
    for path_str in _read_targets(payload):
        reason = protected_path_reason(path_str, ws)
        if reason and "sealed" in reason:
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
        elif mode == "read-guard":
            cmd_read_guard(payload)
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)  # a crashing guard breaks every tool call; fail open
    sys.exit(0)


if __name__ == "__main__":
    main()
