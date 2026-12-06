#!/usr/bin/env python3
"""LOOPS harness core: deterministic state machine, gates, and CLI.

Standard-library only. No third-party imports.
"""

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# --------------------------------------------------------------------------- #
# Constants and default configuration
# --------------------------------------------------------------------------- #

# Stages where `advance` is a valid command.
ADVANCE_STAGES = {
    "SCAN", "PROTOTYPE", "SPEC", "BUILD", "REVIEW",
    "PUBLISH", "MEASURE",
}

DEFAULT_CONFIG = {
    "project_name": "target-project",
    "max_retries": 2,
    "gates": [
        {"name": "Lint", "cmd": "echo 'Configure lint command in .loops/config.json'"},
        {"name": "Tests", "cmd": "echo 'Configure test command in .loops/config.json'"},
        {"name": "Build", "cmd": "echo 'Configure build command in .loops/config.json'"},
    ],
    "plugins": [
        {
            "name": "visual_proof",
            "enabled": False,
            "cmd": "python .loops/plugins/web_visual.py --urls / --viewports 1440x900,390x844",
        }
    ],
    "worker_constraints": [
        "Never modify .loops/artifacts/04_spec.md after human approval.",
        "Keep each Bolt focused on the files listed in 04_spec.md Section 4.",
    ],
}

DEFAULT_STATE = {
    "loop": 1,
    "stage": "SEED",
    "bolt": 1,
    "proto_round": 1,
    "retries": 0,
    "awaiting_human": True,
    "circuit_broken": False,
    "selected_scope": "",
    "spec_hash": "",
    "updated_at": "",
}

ARTIFACT_FILES = [
    "00_seed.md", "01_sinais.md", "02_prototype_log.md", "03_intent.md",
    "04_spec.md", "05_evidence.md", "06_review.md", "07_release.md",
    "08_medicoes.md", "09_next_loop.md",
]

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_TAMPER = 2
EXIT_WORKER = 3

MASK = "<MASKED>"


# --------------------------------------------------------------------------- #
# Workspace discovery
# --------------------------------------------------------------------------- #

class Workspace:
    """Resolves the .loops workspace and repo root from --root or cwd."""

    def __init__(self, root_override=None):
        if root_override:
            self.workspace = Path(root_override).resolve()
        else:
            here = Path(__file__).resolve().parent
            if here.name == ".loops":
                self.workspace = here
            else:
                self.workspace = Path.cwd().resolve() / ".loops"
        self.repo_root = self.workspace.parent

    # paths ---------------------------------------------------------------
    @property
    def state_path(self):
        return self.workspace / "state.json"

    @property
    def config_path(self):
        return self.workspace / "config.json"

    @property
    def audit_path(self):
        return self.workspace / "audit.log"

    @property
    def artifacts_dir(self):
        return self.workspace / "artifacts"

    @property
    def prototypes_dir(self):
        return self.workspace / "prototypes"

    @property
    def history_dir(self):
        return self.workspace / "history"

    @property
    def templates_dir(self):
        return self.workspace / "templates"

    @property
    def artifact_templates_dir(self):
        return self.templates_dir / "artifacts"

    @property
    def bolt_template_path(self):
        return self.templates_dir / "bolt_template.md"

    @property
    def bolts_dir(self):
        return self.artifacts_dir / "bolts"

    def artifact(self, name):
        return self.artifacts_dir / name

    def bolt_path(self, bolt):
        return self.bolts_dir / f"bolt_{bolt:02d}.md"

    def proto_dir(self, loop):
        return self.prototypes_dir / f"loop_{loop:02d}"

    def history_loop_dir(self, loop):
        return self.history_dir / f"loop_{loop:02d}"


# --------------------------------------------------------------------------- #
# Logging helpers
# --------------------------------------------------------------------------- #

def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def audit(ws, evt, **kv):
    line = f"{now_iso()} | {evt}"
    if kv:
        line += " | " + " ".join(f"{k}={v}" for k, v in kv.items())
    line += "\n"
    try:
        with open(ws.audit_path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def warn(msg):
    sys.stderr.write(f"warning: {msg}\n")


def die(msg, code=EXIT_FAIL):
    sys.stderr.write(f"error: {msg}\n")
    sys.exit(code)


# --------------------------------------------------------------------------- #
# State and config I/O
# --------------------------------------------------------------------------- #

def load_state(ws):
    try:
        with open(ws.state_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        die(f"state.json not found at {ws.state_path}. Run 'init' first.", EXIT_FAIL)
    except json.JSONDecodeError as exc:
        die(f"state.json is corrupt: {exc}", EXIT_FAIL)


def save_state(ws, state):
    state["updated_at"] = now_iso()
    tmp = ws.state_path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, ws.state_path)


def load_config(ws):
    try:
        with open(ws.config_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except FileNotFoundError:
        die(f"config.json not found at {ws.config_path}. Run 'init' first.", EXIT_FAIL)
    except json.JSONDecodeError as exc:
        die(f"config.json is corrupt: {exc}", EXIT_FAIL)
    validate_config(cfg)
    return cfg


def validate_config(cfg):
    if not isinstance(cfg, dict):
        die("config.json: top-level value must be an object.")
    for field in ("project_name", "max_retries", "gates", "plugins", "worker_constraints"):
        if field not in cfg:
            die(f"config.json: missing required field '{field}'.")
    if not isinstance(cfg["project_name"], str):
        die("config.json: 'project_name' must be a string.")
    if not isinstance(cfg["max_retries"], int) or cfg["max_retries"] < 0:
        die("config.json: 'max_retries' must be an integer >= 0.")
    if not isinstance(cfg["gates"], list):
        die("config.json: 'gates' must be a list.")
    for i, g in enumerate(cfg["gates"]):
        if not isinstance(g, dict) or "name" not in g or "cmd" not in g:
            die(f"config.json: gates[{i}] must have 'name' and 'cmd'.")
        if not isinstance(g["name"], str) or not isinstance(g["cmd"], str):
            die(f"config.json: gates[{i}].name and .cmd must be strings.")
    if not isinstance(cfg["plugins"], list):
        die("config.json: 'plugins' must be a list.")
    for i, p in enumerate(cfg["plugins"]):
        for k in ("name", "enabled", "cmd"):
            if k not in p:
                die(f"config.json: plugins[{i}] missing '{k}'.")
        if not isinstance(p["name"], str) or not isinstance(p["cmd"], str):
            die(f"config.json: plugins[{i}].name and .cmd must be strings.")
        if not isinstance(p["enabled"], bool):
            die(f"config.json: plugins[{i}].enabled must be a bool.")
    if not isinstance(cfg["worker_constraints"], list) or not all(
        isinstance(x, str) for x in cfg["worker_constraints"]
    ):
        die("config.json: 'worker_constraints' must be a list of strings.")


# --------------------------------------------------------------------------- #
# Markdown field updater
# --------------------------------------------------------------------------- #

def set_field(text, section, label, value):
    """Replace the first `- **{label}:** ...` line in the given section.

    section=None means the header block (everything before the first `---` line).
    Otherwise section is the section number as a str, e.g. "5", matching the
    heading line that starts with `## 5.`. The scope runs up to the next
    `## ` heading.

    Replaces the first line matching `- **{label}:**` in that scope with
    `- **{label}:** {value}`, and re-appends the original trailing `<!-- ... -->`
    comment if the line had one. If the label isn't found, the text is returned
    unchanged and a warning is logged to stderr.
    """
    lines = text.split("\n")
    # Determine the scope [start, end)
    if section is None:
        # header block: everything before the first `---` line
        start = 0
        end = len(lines)
        for idx, ln in enumerate(lines):
            if ln.strip() == "---":
                end = idx
                break
    else:
        prefix = f"## {section}."
        start = None
        for idx, ln in enumerate(lines):
            if ln.startswith(prefix):
                start = idx + 1
                break
        if start is None:
            warn(f"set_field: section '{section}' not found")
            return text
        end = len(lines)
        for idx in range(start, len(lines)):
            if lines[idx].startswith("## "):
                end = idx
                break

    target = f"- **{label}:**"
    for idx in range(start, end):
        ln = lines[idx]
        if ln.lstrip().startswith(target):
            # capture trailing comment if present
            comment = ""
            m = re.search(r"(\s*<!--.*?-->)\s*$", ln)
            if m:
                comment = m.group(1)
            lines[idx] = f"{target} {value}{comment}"
            return "\n".join(lines)
    warn(f"set_field: label '{label}' not found in section '{section}'")
    return text


# --------------------------------------------------------------------------- #
# Spec digest (normalized)
# --------------------------------------------------------------------------- #

def _mask_spec_text(text):
    return re.sub(
        r"^(- \*\*(?:Frozen SHA-256|Spec SHA-256 Digest):\*\*).*$",
        r"\1 <MASKED>",
        text,
        flags=re.MULTILINE,
    )


def spec_digest(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    masked = _mask_spec_text(text)
    return hashlib.sha256(masked.encode("utf-8")).hexdigest()


def write_spec_digests(path, digest):
    """Write the digest into both digest lines of 04_spec.md, wrapped in backticks."""
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(
        r"^(- \*\*Frozen SHA-256:\*\*).*$",
        rf"\1 `{digest}`",
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^(- \*\*Spec SHA-256 Digest:\*\*).*$",
        rf"\1 `{digest}`",
        text,
        flags=re.MULTILINE,
    )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


# --------------------------------------------------------------------------- #
# Loop-number substitution when seeding templates
# --------------------------------------------------------------------------- #

def substitute_loop_numbers(text, loop):
    """Replace loop_01/loop_02 and Loop 01/Loop 02 with current/next loop numbers."""
    cur = f"loop_{loop:02d}"
    nxt = f"loop_{loop + 1:02d}"
    cur_disp = f"Loop {loop:02d}"
    nxt_disp = f"Loop {loop + 1:02d}"
    # Use placeholders so N and N+1 don't collide.
    text = text.replace("loop_01", "\x00CUR\x00")
    text = text.replace("loop_02", "\x00NXT\x00")
    text = text.replace("Loop 01", "\x00CURD\x00")
    text = text.replace("Loop 02", "\x00NXTD\x00")
    text = text.replace("\x00CUR\x00", cur)
    text = text.replace("\x00NXT\x00", nxt)
    text = text.replace("\x00CURD\x00", cur_disp)
    text = text.replace("\x00NXTD\x00", nxt_disp)
    return text


def substitute_bolt_numbers(text, bolt):
    """Replace bolt_01 with bolt_XX for the BUILD template comparison."""
    return text.replace("bolt_01", f"bolt_{bolt:02d}")


def pristine_template_text(ws, template_name, loop, bolt=None):
    """Return the loop-substituted pristine template text for comparison."""
    if template_name == "bolt_template.md":
        src = ws.bolt_template_path
    else:
        src = ws.artifact_templates_dir / template_name
    if not src.exists():
        return None
    with open(src, "r", encoding="utf-8") as fh:
        text = fh.read()
    text = substitute_loop_numbers(text, loop)
    if bolt is not None:
        text = substitute_bolt_numbers(text, bolt)
    return text


# --------------------------------------------------------------------------- #
# Artifact seeding
# --------------------------------------------------------------------------- #

def seed_artifacts(ws, loop):
    """Copy any missing artifact templates, substituting loop numbers."""
    ws.artifacts_dir.mkdir(parents=True, exist_ok=True)
    ws.bolts_dir.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACT_FILES:
        dest = ws.artifact(name)
        if dest.exists():
            continue
        src = ws.artifact_templates_dir / name
        if src.exists():
            with open(src, "r", encoding="utf-8") as fh:
                text = fh.read()
            text = substitute_loop_numbers(text, loop)
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(text)
        else:
            # minimal stub
            stub = f"# {name}\n\nLoop {loop:02d}\n"
            if name == "06_review.md":
                stub = "STATUS: PENDING\n\n# Blind Code Review\n\nLoop %02d\n" % loop
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(stub)


def reset_review(ws, loop):
    """Reset 06_review.md from its template (so an old APPROVED can't carry over)."""
    src = ws.artifact_templates_dir / "06_review.md"
    dest = ws.artifact("06_review.md")
    if src.exists():
        with open(src, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = substitute_loop_numbers(text, loop)
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write("STATUS: PENDING\n\n# Blind Code Review\n")


# --------------------------------------------------------------------------- #
# Artifact validation
# --------------------------------------------------------------------------- #

def artifact_differs_from_template(ws, name, loop, bolt=None):
    """True if the artifact's exact text != the loop-substituted pristine template."""
    dest = ws.artifact(name) if name != "BOLT" else ws.bolt_path(bolt)
    if not dest.exists():
        return False
    with open(dest, "r", encoding="utf-8") as fh:
        actual = fh.read()
    if not actual.strip():
        return False
    if name == "BOLT":
        pristine = pristine_template_text(ws, "bolt_template.md", loop, bolt)
    else:
        pristine = pristine_template_text(ws, name, loop)
    if pristine is None:
        return True
    return actual != pristine


def validate_artifact(ws, name, loop, bolt=None, require_files=False):
    """Return (ok, message). Used by `advance`."""
    if name == "BOLT":
        path = ws.bolt_path(bolt)
        label = f"bolts/bolt_{bolt:02d}.md"
    else:
        path = ws.artifact(name)
        label = name
    if not path.exists():
        return False, f"missing artifact: {label}"
    with open(path, "r", encoding="utf-8") as fh:
        content = fh.read()
    if not content.strip():
        return False, f"blank artifact: {label}"
    if name == "BOLT":
        pristine = pristine_template_text(ws, "bolt_template.md", loop, bolt)
    else:
        pristine = pristine_template_text(ws, name, loop)
    if pristine is not None and content == pristine:
        return False, f"artifact unchanged from template: {label}"
    if require_files:
        proto = ws.proto_dir(loop)
        has_file = any(p.is_file() for p in proto.rglob("*")) if proto.exists() else False
        if not has_file:
            return False, f"no prototype files under {proto.relative_to(ws.repo_root)}"
    return True, ""


# --------------------------------------------------------------------------- #
# Worker guard
# --------------------------------------------------------------------------- #

def check_worker_guard():
    if os.environ.get("LOOPS_MODE") == "worker":
        sys.stderr.write(
            "error: LOOPS_MODE=worker refuses this command (anti-recursion guard).\n"
        )
        sys.exit(EXIT_WORKER)


# --------------------------------------------------------------------------- #
# Stage-guarded command dispatch
# --------------------------------------------------------------------------- #

def require_stage(state, allowed, command):
    if state["stage"] not in allowed:
        die(
            f"command '{command}' is invalid in stage {state['stage']}. "
            f"Expected stage(s): {', '.join(sorted(allowed))}.",
            EXIT_FAIL,
        )


def require_breaker_clear(state, command):
    if state["circuit_broken"]:
        die(
            f"command '{command}' is invalid while the circuit breaker is tripped. "
            f"Run 'reset-breaker' or 'steer' first.",
            EXIT_FAIL,
        )


# --------------------------------------------------------------------------- #
# Worker prompt builders
# --------------------------------------------------------------------------- #

def worker_constraints_block(cfg):
    lines = ["", "Worker Constraints (from .loops/config.json):"]
    for c in cfg.get("worker_constraints", []):
        lines.append(f"- {c}")
    return "\n".join(lines)


def dispatch_prompt(stage, state, cfg, ws):
    loop = state["loop"]
    bolt = state["bolt"]
    round_n = state["proto_round"]
    loop_s = f"loop_{loop:02d}"
    bolt_s = f"bolt_{bolt:02d}"
    parts = [f"DISPATCH_WORKER [{stage}]", ""]
    if stage == "SCAN":
        parts += [
            "Role: scanner",
            f"Loop: {loop_s}",
            "Allowed inputs: .loops/artifacts/00_seed.md + existing codebase",
            "Required outputs: .loops/artifacts/01_sinais.md",
            "Worker laws: zero recursion; never spawn sub-agents; never run loops.py next/advance.",
        ]
    elif stage == "PROTOTYPE":
        parts += [
            "Role: prototyper",
            f"Loop: {loop_s} | Round: {round_n}",
            f"Selected scope: {state.get('selected_scope', '')}",
            "Allowed inputs: 01_sinais.md + human scope choice + human_feedback.md",
            "Required outputs: .loops/prototypes/loop_XX/* + 02_prototype_log.md",
            "Worker laws: write files only inside .loops/prototypes/loop_XX/; never touch production source.",
        ]
        fb = ws.artifact("human_feedback.md")
        if fb.exists():
            parts.append("")
            parts.append("Human feedback (refine/pivot notes):")
            parts.append(fb.read_text(encoding="utf-8"))
    elif stage == "SPEC":
        parts += [
            "Role: specifier",
            f"Loop: {loop_s}",
            "Allowed inputs: 01_sinais.md + .loops/prototypes/loop_XX/*",
            "Required outputs: 03_intent.md + 04_spec.md",
            "Worker laws: never modify 04_spec.md after human approval; produce both artifacts.",
        ]
    elif stage == "BUILD":
        parts += [
            "Role: builder",
            f"Loop: {loop_s} | Bolt: {bolt_s} | Attempt: {state['retries'] + 1}",
            "Allowed inputs: 04_spec.md + locked mockup + last_error.txt (if present) + human_feedback.md (if present)",
            "Required outputs: production code + tests + bolts/bolt_XX.md",
            f"Copy .loops/templates/bolt_template.md to .loops/artifacts/bolts/bolt_{bolt:02d}.md and fill it in.",
            "Worker laws: keep each Bolt within the files listed in 04_spec.md Section 4; never modify 04_spec.md.",
        ]
        le = ws.artifact("last_error.txt")
        if le.exists():
            parts.append("")
            parts.append("Last error (fix on this pass):")
            parts.append(le.read_text(encoding="utf-8"))
        fb = ws.artifact("human_feedback.md")
        if fb.exists():
            parts.append("")
            parts.append("Human feedback (steer):")
            parts.append(fb.read_text(encoding="utf-8"))
    elif stage == "REVIEW":
        parts += [
            "Role: reviewer",
            f"Loop: {loop_s} | Bolt: {bolt_s}",
            "Allowed inputs: ONLY git diff + .loops/artifacts/04_spec.md",
            "Required outputs: .loops/artifacts/06_review.md",
            "Worker laws: do not read build logs or commit messages; audit git diff strictly against 04_spec.md.",
            "Line 1 of 06_review.md MUST be 'STATUS: APPROVED' or 'STATUS: BLOCKED'.",
        ]
    elif stage == "PUBLISH":
        parts += [
            "Role: publisher",
            f"Loop: {loop_s}",
            "Allowed inputs: bolts/bolt_*.md + 05_evidence.md + 06_review.md",
            "Required outputs: .loops/artifacts/07_release.md",
            "Worker laws: never execute deploy/push/merge; only prepare the runbook.",
        ]
    elif stage == "MEASURE":
        parts += [
            "Role: analyst",
            f"Loop: {loop_s}",
            "Allowed inputs: 03_intent.md + real post-deploy data from user",
            "Required outputs: 08_medicoes.md + 09_next_loop.md",
            "Worker laws: every metric requires a date and source; write 'NOT MEASURED' for missing data.",
        ]
    parts.append(worker_constraints_block(cfg))
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_init(ws, args):
    """Create whatever is missing. Never overwrite anything."""
    ws.workspace.mkdir(parents=True, exist_ok=True)
    ws.artifacts_dir.mkdir(parents=True, exist_ok=True)
    ws.bolts_dir.mkdir(parents=True, exist_ok=True)
    ws.prototypes_dir.mkdir(parents=True, exist_ok=True)
    ws.history_dir.mkdir(parents=True, exist_ok=True)
    ws.templates_dir.mkdir(parents=True, exist_ok=True)
    ws.artifact_templates_dir.mkdir(parents=True, exist_ok=True)
    (ws.workspace / "plugins").mkdir(parents=True, exist_ok=True)

    # config.json: only when missing
    if not ws.config_path.exists():
        with open(ws.config_path, "w", encoding="utf-8") as fh:
            json.dump(DEFAULT_CONFIG, fh, indent=2, sort_keys=True)
            fh.write("\n")

    # state.json: only when missing
    if not ws.state_path.exists():
        state = dict(DEFAULT_STATE)
        save_state(ws, state)

    # audit.log: only when missing
    if not ws.audit_path.exists():
        ws.audit_path.touch()

    # seed artifacts (but not when DONE — the archived loop would get fresh
    # artifacts for the same loop number)
    state = load_state(ws)
    if state.get("stage") != "DONE":
        seed_artifacts(ws, state["loop"])
        # ensure prototype dir for current loop exists
        ws.proto_dir(state["loop"]).mkdir(parents=True, exist_ok=True)

    audit(ws, "INIT")
    print(f"Initialized LOOPS workspace at {ws.workspace}")


def cmd_status(ws, args):
    # status is allowed even in worker mode (read-only)
    state = load_state(ws)
    cfg = load_config(ws)
    short_hash = state.get("spec_hash", "")[:12] or "none"
    pending = _pending_command(state)
    print(f"Loop:      {state['loop']}")
    print(f"Stage:     {state['stage']}")
    print(f"Bolt:      {state['bolt']}")
    print(f"Round:     {state['proto_round']}")
    print(f"Retries:   {state['retries']}/{cfg['max_retries']}")
    print(f"Breaker:   {'TRIPPED' if state['circuit_broken'] else 'ok'}")
    print(f"Spec hash: {short_hash}")
    print(f"Pending:   {pending}")


def _pending_command(state):
    stage = state["stage"]
    if state.get("circuit_broken"):
        return "CIRCUIT_BREAKER (run 'reset-breaker' or 'steer')"
    table = {
        "SEED": "WAIT_HUMAN: fill 00_seed.md and run 'seed'",
        "CHOOSE_SCOPE": "WAIT_HUMAN: run 'choose --option X'",
        "PROTO_CHECK": "WAIT_HUMAN: run 'proto --action refine|pivot|lock'",
        "SPEC_APPROVAL": "WAIT_HUMAN: run 'approve-spec'",
        "BOLT_CHECK": "WAIT_HUMAN: run 'next-bolt', 'steer', or 'finish-build'",
        "DEPLOY_CONFIRM": "WAIT_HUMAN: run 'confirm-deploy --tag V'",
        "CLOSE_LOOP": "WAIT_HUMAN: run 'close-loop [--next]'",
        "GATE": "RUN_LOCAL: python .loops/loops.py gate",
        "DONE": "DONE",
    }
    return table.get(stage, f"DISPATCH_WORKER [{stage}] then 'advance'")


def cmd_next(ws, args):
    check_worker_guard()
    state = load_state(ws)
    cfg = load_config(ws)
    stage = state["stage"]

    if state.get("circuit_broken"):
        le = ws.artifact("last_error.txt")
        msg = "CIRCUIT_BREAKER: consecutive failure limit reached."
        if le.exists():
            msg += f" See {le.relative_to(ws.repo_root)}."
        print(msg)
        return

    if stage == "SEED":
        print("WAIT_HUMAN: Fill .loops/artifacts/00_seed.md and run 'seed'")
        return
    if stage == "CHOOSE_SCOPE":
        print("WAIT_HUMAN: Review 01_sinais.md and run 'choose --option X'")
        return
    if stage == "PROTO_CHECK":
        print("WAIT_HUMAN: Test prototype and run 'proto --action refine|pivot|lock'")
        return
    if stage == "SPEC_APPROVAL":
        print("WAIT_HUMAN: Review 03_intent.md & 04_spec.md and run 'approve-spec'")
        return
    if stage == "BOLT_CHECK":
        print("WAIT_HUMAN: Inspect 05_evidence.md & 06_review.md; run 'next-bolt', 'steer', or 'finish-build'")
        return
    if stage == "DEPLOY_CONFIRM":
        print("WAIT_HUMAN: Execute deploy and run 'confirm-deploy [--tag V]'")
        return
    if stage == "CLOSE_LOOP":
        print("WAIT_HUMAN: Run 'close-loop [--next]' to archive loop_%02d" % state["loop"])
        return
    if stage == "GATE":
        print("RUN_LOCAL: python .loops/loops.py gate")
        return
    if stage == "DONE":
        print("DONE")
        return
    # dispatch stages
    if stage in ("SCAN", "PROTOTYPE", "SPEC", "BUILD", "REVIEW", "PUBLISH", "MEASURE"):
        print(dispatch_prompt(stage, state, cfg, ws))
        return
    print(f"UNKNOWN stage: {stage}")


def cmd_seed(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"SEED"}, "seed")
    ok, msg = validate_artifact(ws, "00_seed.md", state["loop"])
    if not ok:
        die(msg, EXIT_FAIL)
    state["stage"] = "SCAN"
    state["awaiting_human"] = False
    save_state(ws, state)
    audit(ws, "TRANSITION", event="seed", to="SCAN")
    print("SEED -> SCAN")


def cmd_choose(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"CHOOSE_SCOPE"}, "choose")
    option = args.option.strip()
    # Accept "A" or "Option A"
    m = re.fullmatch(r"(?:Option\s+)?([A-Z])", option, re.I)
    if not m:
        die(f"choose: --option must be like 'A' or 'Option A', got '{option}'", EXIT_FAIL)
    letter = m.group(1).upper()
    opt_heading = f"### Option {letter}:"

    sinais_path = ws.artifact("01_sinais.md")
    if not sinais_path.exists():
        die("01_sinais.md not found", EXIT_FAIL)
    with open(sinais_path, "r", encoding="utf-8") as fh:
        sinais = fh.read()

    # find all option headings
    found = re.findall(r"^### (Option [A-Z]):", sinais, flags=re.M)
    if opt_heading not in sinais:
        die(
            f"choose: '{opt_heading}' not found in 01_sinais.md. Found options: {', '.join(found) or 'none'}",
            EXIT_FAIL,
        )

    discarded = [o for o in found if o != f"Option {letter}"]
    ts = now_iso()
    sinais = set_field(sinais, "5", "Selected Option", f"`Option {letter}`")
    sinais = set_field(sinais, "5", "Discarded Options (Out of Scope for This Loop)", ", ".join(f"`{d}`" for d in discarded) if discarded else "`None`")
    sinais = set_field(sinais, "5", "Human Steering Notes", args.notes or "")
    sinais = set_field(sinais, "5", "Approved At", f"`{ts}`")
    with open(sinais_path, "w", encoding="utf-8") as fh:
        fh.write(sinais)

    state["selected_scope"] = f"Option {letter}"
    state["stage"] = "PROTOTYPE"
    state["awaiting_human"] = False
    ws.proto_dir(state["loop"]).mkdir(parents=True, exist_ok=True)
    save_state(ws, state)
    audit(ws, "TRANSITION", event="choose", option=letter, to="PROTOTYPE")
    print(f"CHOOSE_SCOPE -> PROTOTYPE (Option {letter})")


def _append_proto_row(text, section, round_n, trigger, notes, ts):
    """Append a row to the Section 3 table of 02_prototype_log.md."""
    lines = text.split("\n")
    # find section 3
    prefix = f"## {section}."
    start = None
    for idx, ln in enumerate(lines):
        if ln.startswith(prefix):
            start = idx + 1
            break
    if start is None:
        warn(f"append_proto_row: section {section} not found")
        return text
    end = len(lines)
    for idx in range(start, len(lines)):
        if lines[idx].startswith("## "):
            end = idx
            break
    # find last row that starts with '|'
    last_row = None
    for idx in range(end - 1, start - 1, -1):
        if lines[idx].lstrip().startswith("|"):
            last_row = idx
            break
    if last_row is None:
        warn("append_proto_row: no table rows found in section 3")
        return text
    safe_notes = notes.replace("|", "\\|").replace("\n", " ")
    row = f"| `{round_n}` | `{trigger}` | {safe_notes} | `Pending prototyper` | `{ts}` |"
    lines.insert(last_row + 1, row)
    return "\n".join(lines)


def cmd_proto(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"PROTO_CHECK"}, "proto")
    action = args.action
    if action not in ("refine", "pivot", "lock"):
        die(f"proto: --action must be refine|pivot|lock, got '{action}'", EXIT_FAIL)

    log_path = ws.artifact("02_prototype_log.md")
    if not log_path.exists():
        die("02_prototype_log.md not found", EXIT_FAIL)
    with open(log_path, "r", encoding="utf-8") as fh:
        text = fh.read()

    ts = now_iso()
    notes = args.notes or ""
    loop = state["loop"]
    proto = ws.proto_dir(loop)

    if action == "refine":
        state["proto_round"] += 1
        round_n = state["proto_round"]
        # write notes to human_feedback.md
        with open(ws.artifact("human_feedback.md"), "w", encoding="utf-8") as fh:
            fh.write(f"REFINE (round {round_n}): {notes}\n")
        text = _append_proto_row(text, "3", round_n, "REFINE", notes, ts)
        text = set_field(text, None, "Prototype Status", "`IN_PROGRESS`")
        text = set_field(text, None, "Current Round", f"`{round_n}`")
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        state["stage"] = "PROTOTYPE"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="proto-refine", round=round_n, to="PROTOTYPE")
        print(f"PROTO_CHECK -> PROTOTYPE (round {round_n})")

    elif action == "pivot":
        round_n = state["proto_round"]
        # archive current sandbox
        pivot_dest = ws.prototypes_dir / "_pivots" / f"loop_{loop:02d}_round_{round_n:02d}"
        pivot_dest.mkdir(parents=True, exist_ok=True)
        if proto.exists():
            for item in proto.iterdir():
                shutil.move(str(item), str(pivot_dest / item.name))
        else:
            proto.mkdir(parents=True, exist_ok=True)
        state["proto_round"] += 1
        round_n = state["proto_round"]
        with open(ws.artifact("human_feedback.md"), "w", encoding="utf-8") as fh:
            fh.write(f"PIVOT (round {round_n}): {notes}\n")
        text = _append_proto_row(text, "3", round_n, "PIVOT", notes, ts)
        text = set_field(text, None, "Prototype Status", "`PIVOTED`")
        text = set_field(text, None, "Current Round", f"`{round_n}`")
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        state["stage"] = "PROTOTYPE"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="proto-pivot", round=round_n, to="PROTOTYPE",
              archive=str(pivot_dest.relative_to(ws.repo_root)))
        print(f"PROTO_CHECK -> PROTOTYPE (pivot, round {round_n})")

    else:  # lock
        text = set_field(text, "5", "Decision", "`LOCKED`")
        text = set_field(text, "5", "Winning Variant", f"`{args.variant or 'NOT PROVIDED'}`")
        text = set_field(text, "5", "Human Steering Notes", notes or "`NOT PROVIDED`")
        text = set_field(text, "5", "Locked At", f"`{ts}`")
        text = set_field(text, None, "Prototype Status", "`LOCKED`")
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        # delete human_feedback.md
        fb = ws.artifact("human_feedback.md")
        if fb.exists():
            fb.unlink()
        state["stage"] = "SPEC"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="proto-lock", to="SPEC")
        print("PROTO_CHECK -> SPEC")


def cmd_approve_spec(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"SPEC_APPROVAL"}, "approve-spec")
    ts = now_iso()
    notes = args.notes or ""

    # 04_spec.md: set Contract Status FROZEN, fill Section 6
    spec_path = ws.artifact("04_spec.md")
    if not spec_path.exists():
        die("04_spec.md not found", EXIT_FAIL)
    with open(spec_path, "r", encoding="utf-8") as fh:
        spec = fh.read()
    spec = set_field(spec, None, "Contract Status", "`FROZEN`")
    spec = set_field(spec, "6", "Decision", "`FROZEN`")
    spec = set_field(spec, "6", "Human Notes", notes)
    spec = set_field(spec, "6", "Frozen At", f"`{ts}`")
    with open(spec_path, "w", encoding="utf-8") as fh:
        fh.write(spec)

    # 03_intent.md: Approval Status + Section 6 APPROVED
    intent_path = ws.artifact("03_intent.md")
    if intent_path.exists():
        with open(intent_path, "r", encoding="utf-8") as fh:
            intent = fh.read()
        intent = set_field(intent, None, "Approval Status", "`APPROVED`")
        intent = set_field(intent, "6", "Decision", "`APPROVED`")
        intent = set_field(intent, "6", "Human Notes", notes)
        intent = set_field(intent, "6", "Approved At", f"`{ts}`")
        with open(intent_path, "w", encoding="utf-8") as fh:
            fh.write(intent)

    # compute digest and write into both digest lines
    digest = spec_digest(spec_path)
    write_spec_digests(spec_path, digest)
    # verify: recompute digest after writing; the masked text is unchanged by
    # writing the digest into the masked lines, so the digest should be stable.
    verify_digest = spec_digest(spec_path)
    if verify_digest != digest:
        die(
            "approve-spec: spec digest verification failed (digest changed after writing).",
            EXIT_TAMPER,
        )

    state["spec_hash"] = digest
    state["bolt"] = 1
    state["stage"] = "BUILD"
    state["awaiting_human"] = False
    save_state(ws, state)
    audit(ws, "SPEC_HASH", digest=digest)
    audit(ws, "TRANSITION", event="approve-spec", to="BUILD", bolt=1)
    print(f"SPEC_APPROVAL -> BUILD (spec_hash={digest[:12]}...)")


def cmd_advance(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, ADVANCE_STAGES, "advance")
    require_breaker_clear(state, "advance")
    stage = state["stage"]
    loop = state["loop"]

    if stage == "SCAN":
        ok, msg = validate_artifact(ws, "01_sinais.md", loop)
        if not ok:
            die(msg, EXIT_FAIL)
        state["stage"] = "CHOOSE_SCOPE"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="CHOOSE_SCOPE")
        print("SCAN -> CHOOSE_SCOPE")

    elif stage == "PROTOTYPE":
        ok, msg = validate_artifact(ws, "02_prototype_log.md", loop, require_files=True)
        if not ok:
            die(msg, EXIT_FAIL)
        state["stage"] = "PROTO_CHECK"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="PROTO_CHECK")
        print("PROTOTYPE -> PROTO_CHECK")

    elif stage == "SPEC":
        ok1, m1 = validate_artifact(ws, "03_intent.md", loop)
        ok2, m2 = validate_artifact(ws, "04_spec.md", loop)
        if not ok1:
            die(m1, EXIT_FAIL)
        if not ok2:
            die(m2, EXIT_FAIL)
        state["stage"] = "SPEC_APPROVAL"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="SPEC_APPROVAL")
        print("SPEC -> SPEC_APPROVAL")

    elif stage == "BUILD":
        ok, msg = validate_artifact(ws, "BOLT", loop, bolt=state["bolt"])
        if not ok:
            die(msg, EXIT_FAIL)
        state["stage"] = "GATE"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="GATE")
        print("BUILD -> GATE")

    elif stage == "REVIEW":
        review_path = ws.artifact("06_review.md")
        if not review_path.exists():
            die("06_review.md not found", EXIT_FAIL)
        with open(review_path, "r", encoding="utf-8") as fh:
            first = fh.readline().strip()
        if first.startswith("STATUS: APPROVED"):
            state["retries"] = 0
            le = ws.artifact("last_error.txt")
            if le.exists():
                le.unlink()
            state["stage"] = "BOLT_CHECK"
            state["awaiting_human"] = True
            save_state(ws, state)
            audit(ws, "TRANSITION", event="advance", to="BOLT_CHECK", review="APPROVED")
            print("REVIEW -> BOLT_CHECK (APPROVED)")
        elif first.startswith("STATUS: BLOCKED"):
            with open(review_path, "r", encoding="utf-8") as fh:
                review_text = fh.read()
            with open(ws.artifact("last_error.txt"), "w", encoding="utf-8") as fh:
                fh.write(review_text)
            _handle_failure(ws, state, "REVIEW blocked", EXIT_FAIL, advance=True)
        else:
            die(f"advance: 06_review.md line 1 must be 'STATUS: APPROVED' or 'STATUS: BLOCKED', got: {first!r}", EXIT_FAIL)

    elif stage == "PUBLISH":
        ok, msg = validate_artifact(ws, "07_release.md", loop)
        if not ok:
            die(msg, EXIT_FAIL)
        state["stage"] = "DEPLOY_CONFIRM"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="DEPLOY_CONFIRM")
        print("PUBLISH -> DEPLOY_CONFIRM")

    elif stage == "MEASURE":
        ok1, m1 = validate_artifact(ws, "08_medicoes.md", loop)
        ok2, m2 = validate_artifact(ws, "09_next_loop.md", loop)
        if not ok1:
            die(m1, EXIT_FAIL)
        if not ok2:
            die(m2, EXIT_FAIL)
        state["stage"] = "CLOSE_LOOP"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="CLOSE_LOOP")
        print("MEASURE -> CLOSE_LOOP")


def _handle_failure(ws, state, reason, exit_code, advance=False):
    """Increment retries or trip the breaker. Mutates state and writes last_error."""
    cfg = load_config(ws)
    state["retries"] += 1
    if state["retries"] > cfg["max_retries"]:
        state["circuit_broken"] = True
        state["stage"] = "BUILD"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "CIRCUIT_BREAKER", reason=reason, retries=state["retries"])
        print(f"CIRCUIT_BREAKER tripped after {state['retries']} failures ({reason})")
    else:
        state["stage"] = "BUILD"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="fail", to="BUILD", retries=state["retries"], reason=reason)
        print(f"Routed to BUILD (retries={state['retries']}/{cfg['max_retries']})")
    if not advance:
        sys.exit(exit_code)


def cmd_gate(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"GATE"}, "gate")
    cfg = load_config(ws)
    loop = state["loop"]
    bolt = state["bolt"]

    # 1. Hash check first
    spec_path = ws.artifact("04_spec.md")
    if not spec_path.exists():
        die("04_spec.md not found", EXIT_FAIL)
    stored = state.get("spec_hash", "")
    if not stored:
        die("gate: spec_hash not set in state.json. Run 'approve-spec' first.", EXIT_FAIL)
    actual = spec_digest(spec_path)
    if actual != stored:
        with open(ws.artifact("last_error.txt"), "w", encoding="utf-8") as fh:
            fh.write(
                "SPEC_TAMPER: 04_spec.md digest mismatch.\n"
                f"  expected: {stored}\n"
                f"  actual:   {actual}\n"
            )
        audit(ws, "SPEC_TAMPER", expected=stored, actual=actual)
        # write a fresh evidence report even on tamper
        _write_evidence(ws, state, cfg, tamper=True, gate_results=[], plugin_results=[],
                        verdict="FAIL", reason="SPEC_TAMPER")
        sys.stderr.write(f"error: SPEC_TAMPER: 04_spec.md digest mismatch.\n")
        sys.exit(EXIT_TAMPER)

    # 2. Check bolt file exists
    bolt_path = ws.bolt_path(bolt)
    bolt_exists = bolt_path.exists()

    # 3. Prototype isolation check (informational WARN; does NOT fail the gate)
    isolation = "SKIPPED"
    if (ws.repo_root / ".git").exists():
        try:
            r = subprocess.run(
                "git grep -l -F --untracked '.loops/prototypes/' -- . "
                "':(exclude).loops' ':(exclude)*.md' ':(exclude).gitignore'",
                shell=True, cwd=ws.repo_root, capture_output=True, text=True,
            )
            if r.returncode == 0 and r.stdout.strip():
                isolation = "WARN: " + r.stdout.strip()
            else:
                isolation = "PASS"
        except Exception:
            isolation = "SKIPPED"

    # 4. Run gates
    gate_results = []
    failed = None
    for g in cfg["gates"]:
        started = _dt.datetime.now(_dt.timezone.utc)
        r = subprocess.run(
            g["cmd"], shell=True, cwd=ws.repo_root, capture_output=True, text=True,
            env=_gate_env(ws, state),
        )
        duration = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()
        out = (r.stdout + r.stderr)[-2000:]
        gate_results.append({
            "name": g["name"], "cmd": g["cmd"], "exit": r.returncode,
            "duration": duration, "output": out,
        })
        audit(ws, "GATE", name=g["name"], exit=r.returncode, duration=f"{duration:.2f}s")
        if r.returncode != 0:
            failed = gate_results[-1]
            break

    # 5. Plugins (only if all gates passed)
    plugin_results = []
    if failed is None:
        for p in cfg["plugins"]:
            if not p.get("enabled"):
                plugin_results.append({"name": p["name"], "cmd": p["cmd"], "enabled": False, "exit": 0, "output": "", "skipped": True})
                continue
            r = subprocess.run(
                p["cmd"], shell=True, cwd=ws.repo_root, capture_output=True, text=True,
                env=_gate_env(ws, state),
            )
            out = (r.stdout + r.stderr)[-2000:]
            plugin_results.append({"name": p["name"], "cmd": p["cmd"], "enabled": True, "exit": r.returncode, "output": out})
            audit(ws, "PLUGIN", name=p["name"], exit=r.returncode)
            if r.returncode != 0:
                failed = plugin_results[-1]
                break

    verdict = "PASS" if failed is None else "FAIL"
    _write_evidence(ws, state, cfg, tamper=False, gate_results=gate_results,
                    plugin_results=plugin_results, verdict=verdict,
                    reason=None if failed is None else failed["name"],
                    bolt_exists=bolt_exists, isolation=isolation)

    if failed is None:
        # PASS
        le = ws.artifact("last_error.txt")
        if le.exists():
            le.unlink()
        state["retries"] = 0
        reset_review(ws, loop)
        state["stage"] = "REVIEW"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="gate-pass", to="REVIEW")
        print("GATE -> REVIEW (PASS)")
        return

    # FAIL
    with open(ws.artifact("last_error.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"Gate/plugin failure: {failed['name']}\n")
        fh.write(f"Exit code: {failed['exit']}\n")
        fh.write("--- output (last 2000 chars) ---\n")
        fh.write(failed.get("output", ""))
    _handle_failure(ws, state, f"gate {failed['name']}", EXIT_FAIL)


def _gate_env(ws, state):
    env = dict(os.environ)
    env["LOOPS_LOOP"] = f"{state['loop']:02d}"
    env["LOOPS_BOLT"] = f"{state['bolt']:02d}"
    return env


def _parse_acceptance_criteria(ws):
    """Parse AC rows from 04_spec.md Section 3. Returns list of (id, method)."""
    spec_path = ws.artifact("04_spec.md")
    if not spec_path.exists():
        return []
    with open(spec_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    lines = text.split("\n")
    # find Section 3
    start = None
    for idx, ln in enumerate(lines):
        if ln.startswith("## 3."):
            start = idx + 1
            break
    if start is None:
        return []
    end = len(lines)
    for idx in range(start, len(lines)):
        if lines[idx].startswith("## "):
            end = idx
            break
    acs = []
    pat = re.compile(r"^\|\s*`(AC-[0-9]+)`\s*\|.*\|\s*`([A-Z_]+)`\s*\|\s*[^|]*\|\s*$")
    for ln in lines[start:end]:
        m = pat.match(ln)
        if m:
            acs.append((m.group(1), m.group(2)))
    return acs


def _write_evidence(ws, state, cfg, tamper, gate_results, plugin_results,
                    verdict, reason=None, bolt_exists=False, isolation="SKIPPED"):
    """Write 05_evidence.md fresh every run, including on FAIL/tamper."""
    loop = state["loop"]
    bolt = state["bolt"]
    ts = now_iso()
    stored = state.get("spec_hash", "")
    actual = spec_digest(ws.artifact("04_spec.md")) if ws.artifact("04_spec.md").exists() else ""

    lines = []
    lines.append("# Gate Evidence Report — Deterministic Verification")
    lines.append("")
    lines.append(f"- **Loop:** `loop_{loop:02d}`")
    lines.append(f"- **Bolt:** `bolt_{bolt:02d}`")
    lines.append("- **Generated By:** `loops.py gate` (Deterministic Runner)")
    lines.append(f"- **Executed At:** `{ts}`")
    lines.append("- **Spec Reference:** `.loops/artifacts/04_spec.md`")
    lines.append(f"- **Frozen Spec SHA-256:** `{stored}`")
    lines.append(f"- **Actual Spec SHA-256:** `{actual}`")
    lines.append(f"- **Attempt:** `{state['retries'] + 1}`")
    lines.append(f"- **Overall Gate Verdict:** `{verdict}`")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 1. Spec Integrity & Sandbox Boundary Checks")
    lines.append("")
    lines.append("| Security Check | Expected | Actual | Status |")
    lines.append("| :--- | :--- | :--- | :--- |")
    match_status = "MATCH" if (not tamper and stored == actual) else "MISMATCH"
    lines.append(f"| `04_spec.md` SHA-256 Digest | `{stored}` | `{actual}` | `{match_status}` |")
    bolt_status = "PASS" if bolt_exists else "FAIL"
    lines.append(f"| `bolts/bolt_{bolt:02d}.md` Presence | Exists | {'Exists' if bolt_exists else 'Missing'} | `{bolt_status}` |")
    if isolation == "PASS":
        iso_status = "PASS"
    elif isolation == "SKIPPED":
        iso_status = "SKIPPED"
    else:
        iso_status = "WARN"
    lines.append(f"| Prototype Isolation (`src/` imports) | `0` references to `.loops/prototypes/` | `{isolation}` | `{iso_status}` |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. Configured Gate Commands (`.loops/config.json`)")
    lines.append("")
    lines.append("| # | Gate Name | Command | Exit Code | Duration | Status |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
    for i, g in enumerate(gate_results, 1):
        status = "PASS" if g["exit"] == 0 else "FAIL"
        lines.append(f"| `{i}` | {g['name']} | `{g['cmd']}` | `{g['exit']}` | `{g['duration']:.2f}s` | `{status}` |")
    lines.append("")
    lines.append("### Command Output Logs (Last 2,000 Chars per Step)")
    lines.append("")
    for i, g in enumerate(gate_results, 1):
        status = "EXIT 0" if g["exit"] == 0 else f"EXIT {g['exit']}"
        lines.append(f"#### Gate {i} — {g['name']} (`{status}`)")
        lines.append("```text")
        lines.append(g["output"])
        lines.append("```")
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 3. Active Plugins & Runtime Proof")
    lines.append("")
    lines.append("| Plugin | Enabled | Command | Exit Code | Status |")
    lines.append("| :--- | :--- | :--- | :--- | :--- |")
    for p in plugin_results:
        if p.get("skipped"):
            lines.append(f"| `{p['name']}` | `false` | `{p.get('cmd', '<plugin command or SKIPPED>')}` | `0` | `SKIPPED` |")
        else:
            status = "PASS" if p["exit"] == 0 else "FAIL"
            lines.append(f"| `{p['name']}` | `true` | `{p.get('cmd', '<plugin command>')}` | `{p['exit']}` | `{status}` |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Acceptance Criteria Gate Mapping (`04_spec.md`)")
    lines.append("")
    lines.append("| Criterion ID | Verification Method | Gate Result | Notes |")
    lines.append("| :--- | :--- | :--- | :--- |")
    acs = _parse_acceptance_criteria(ws)
    if not acs:
        lines.append("| _none_ | _none_ | `PENDING_REVIEW` | No ACs found in 04_spec.md Section 3 |")
    else:
        visual_status = "SKIPPED"
        for p in plugin_results:
            if p["name"] == "visual_proof" and not p.get("skipped"):
                visual_status = "PASS" if p["exit"] == 0 else "FAIL"
        for ac_id, method in acs:
            if method in ("UNIT_TEST", "GATE_CMD"):
                result = verdict
            elif method == "VISUAL_PROOF":
                result = visual_status
            else:
                result = "PENDING_REVIEW"
            lines.append(f"| `{ac_id}` | `{method}` | `{result}` | Verified in REVIEW |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 5. State Machine Transition")
    lines.append("")
    if tamper:
        lines.append("- **Next Stage:** `GATE` (unchanged; restore 04_spec.md or re-run approval)")
        lines.append("- **Failure Dump Path:** `.loops/artifacts/last_error.txt`")
    elif verdict == "PASS":
        lines.append("- **Next Stage:** `REVIEW`")
        lines.append("- **Failure Dump Path:** `None`")
    else:
        if state.get("circuit_broken") or state["retries"] + 1 > cfg["max_retries"]:
            lines.append("- **Next Stage:** `CIRCUIT_BREAKER`")
        else:
            lines.append("- **Next Stage:** `BUILD`")
        lines.append("- **Failure Dump Path:** `.loops/artifacts/last_error.txt`")
    lines.append(f"- **Retries Used:** `{state['retries']} / {cfg['max_retries']}`")
    lines.append("")

    with open(ws.artifact("05_evidence.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def cmd_next_bolt(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"BOLT_CHECK"}, "next-bolt")
    bolt = state["bolt"]
    # fill in Section 6 of bolts/bolt_XX.md
    bp = ws.bolt_path(bolt)
    if bp.exists():
        with open(bp, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = set_field(text, "6", "Decision", "`NEXT_BOLT`")
        text = set_field(text, "6", "Human Steering Notes", "")
        text = set_field(text, "6", "Recorded At", f"`{now_iso()}`")
        with open(bp, "w", encoding="utf-8") as fh:
            fh.write(text)
    state["bolt"] += 1
    fb = ws.artifact("human_feedback.md")
    if fb.exists():
        fb.unlink()
    state["stage"] = "BUILD"
    state["awaiting_human"] = False
    save_state(ws, state)
    audit(ws, "TRANSITION", event="next-bolt", to="BUILD", bolt=state["bolt"])
    print(f"BOLT_CHECK -> BUILD (bolt {state['bolt']})")


def cmd_steer(ws, args):
    check_worker_guard()
    state = load_state(ws)
    # steer works in BOLT_CHECK or while breaker is tripped
    if state["stage"] not in {"BOLT_CHECK"} and not state.get("circuit_broken"):
        die(
            f"command 'steer' is invalid in stage {state['stage']}. "
            f"Expected stage BOLT_CHECK or circuit_broken.",
            EXIT_FAIL,
        )
    feedback = args.feedback or ""
    with open(ws.artifact("human_feedback.md"), "w", encoding="utf-8") as fh:
        fh.write(feedback + "\n")
    # record the decision in bolts/bolt_XX.md Section 6 (like next-bolt/finish-build)
    bolt = state["bolt"]
    bp = ws.bolt_path(bolt)
    if bp.exists():
        with open(bp, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = set_field(text, "6", "Decision", "`STEER`")
        text = set_field(text, "6", "Human Steering Notes", feedback or "`NOT PROVIDED`")
        text = set_field(text, "6", "Recorded At", f"`{now_iso()}`")
        with open(bp, "w", encoding="utf-8") as fh:
            fh.write(text)
    # if breaker tripped, clear it
    breaker_was_tripped = state.get("circuit_broken", False)
    state["circuit_broken"] = False
    state["retries"] = 0
    state["stage"] = "BUILD"
    state["awaiting_human"] = False
    save_state(ws, state)
    audit(ws, "TRANSITION", event="steer", to="BUILD", breaker_cleared=breaker_was_tripped)
    print("steer -> BUILD (human_feedback.md written)")


def cmd_finish_build(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"BOLT_CHECK"}, "finish-build")
    bolt = state["bolt"]
    bp = ws.bolt_path(bolt)
    if bp.exists():
        with open(bp, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = set_field(text, "6", "Decision", "`FINISH_BUILD`")
        text = set_field(text, "6", "Human Steering Notes", "")
        text = set_field(text, "6", "Recorded At", f"`{now_iso()}`")
        with open(bp, "w", encoding="utf-8") as fh:
            fh.write(text)
    fb = ws.artifact("human_feedback.md")
    if fb.exists():
        fb.unlink()
    state["stage"] = "PUBLISH"
    state["awaiting_human"] = False
    save_state(ws, state)
    audit(ws, "TRANSITION", event="finish-build", to="PUBLISH")
    print("BOLT_CHECK -> PUBLISH")


def cmd_reset_breaker(ws, args):
    check_worker_guard()
    state = load_state(ws)
    if not state.get("circuit_broken"):
        die("reset-breaker: circuit breaker is not tripped.", EXIT_FAIL)
    state["circuit_broken"] = False
    state["retries"] = 0
    state["stage"] = "BUILD"
    state["awaiting_human"] = False
    # keep last_error.txt
    save_state(ws, state)
    audit(ws, "TRANSITION", event="reset-breaker", to="BUILD")
    print("reset-breaker -> BUILD (last_error.txt kept)")


def cmd_confirm_deploy(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"DEPLOY_CONFIRM"}, "confirm-deploy")
    ts = now_iso()
    rel_path = ws.artifact("07_release.md")
    if not rel_path.exists():
        die("07_release.md not found", EXIT_FAIL)
    with open(rel_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    text = set_field(text, None, "Release Status", "`DEPLOYED`")
    text = set_field(text, None, "Target Version / Tag", f"`{args.tag or 'NOT PROVIDED'}`")
    text = set_field(text, "4", "Decision", "`DEPLOYED`")
    text = set_field(text, "4", "Release Tag / Commit SHA", f"`{args.tag or 'NOT PROVIDED'}`")
    text = set_field(text, "4", "Live URL / Artifact Location", f"`{args.url or 'NOT PROVIDED'}`")
    text = set_field(text, "4", "Human Notes", args.notes or "`NOT PROVIDED`")
    text = set_field(text, "4", "Confirmed At", f"`{ts}`")
    with open(rel_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    state["stage"] = "MEASURE"
    state["awaiting_human"] = False
    save_state(ws, state)
    audit(ws, "TRANSITION", event="confirm-deploy", to="MEASURE")
    print("DEPLOY_CONFIRM -> MEASURE")


def cmd_close_loop(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_stage(state, {"CLOSE_LOOP"}, "close-loop")
    loop = state["loop"]
    ts = now_iso()

    # 1. Refuse if history/loop_XX already exists (BEFORE editing anything)
    hist = ws.history_loop_dir(loop)
    if hist.exists():
        die(f"close-loop: {hist.relative_to(ws.repo_root)} already exists.", EXIT_FAIL)
    hist.mkdir(parents=True, exist_ok=True)

    # 2. Fill in Section 4 and Closure Status of 09
    nl_path = ws.artifact("09_next_loop.md")
    if nl_path.exists():
        with open(nl_path, "r", encoding="utf-8") as fh:
            text = fh.read()
        decision = "ARCHIVE_AND_STOP" if not args.next else "START_NEXT_LOOP"
        text = set_field(text, "4", "Closure Decision", f"`{decision}`")
        text = set_field(text, "4", "Selected Candidate for `loop_%02d`" % (loop + 1),
                         f"`{args.candidate or 'NONE'}`")
        text = set_field(text, "4", "Archive Path", f"`.loops/history/loop_{loop:02d}/`")
        text = set_field(text, "4", "Human Notes for Next `00_seed.md`", args.notes or "`NOT PROVIDED`")
        text = set_field(text, "4", "Closed At", f"`{ts}`")
        text = set_field(text, None, "Closure Status", f"`{decision}`")
        with open(nl_path, "w", encoding="utf-8") as fh:
            fh.write(text)

    # 3. Move artifacts/* to history/loop_XX/
    if ws.artifacts_dir.exists():
        for item in ws.artifacts_dir.iterdir():
            if item.name == "bolts":
                # move bolts dir contents into history/bolts/
                dest_bolts = hist / "bolts"
                dest_bolts.mkdir(parents=True, exist_ok=True)
                for b in item.iterdir():
                    shutil.move(str(b), str(dest_bolts / b.name))
                item.rmdir()
            elif item.name in ("last_error.txt", "human_feedback.md"):
                # carry these along too
                shutil.move(str(item), str(hist / item.name))
            else:
                shutil.move(str(item), str(hist / item.name))

    # move prototypes/loop_XX/ to history/loop_XX/prototypes/
    proto = ws.proto_dir(loop)
    if proto.exists() and any(proto.iterdir()):
        shutil.move(str(proto), str(hist / "prototypes"))
    else:
        (hist / "prototypes").mkdir(parents=True, exist_ok=True)

    # move prototypes/_pivots/loop_XX_* to history/loop_XX/pivots/
    pivots_root = ws.prototypes_dir / "_pivots"
    if pivots_root.exists():
        dest_pivots = hist / "pivots"
        dest_pivots.mkdir(parents=True, exist_ok=True)
        for d in pivots_root.iterdir():
            if d.name.startswith(f"loop_{loop:02d}_"):
                shutil.move(str(d), str(dest_pivots / d.name))

    # 4. Save state.json snapshot into archive
    with open(hist / "state.json", "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")

    if args.next:
        state["loop"] = loop + 1
        state["stage"] = "SEED"
        state["bolt"] = 1
        state["proto_round"] = 1
        state["retries"] = 0
        state["awaiting_human"] = True
        state["circuit_broken"] = False
        state["selected_scope"] = ""
        state["spec_hash"] = ""
        save_state(ws, state)
        # re-seed artifacts for the new loop
        seed_artifacts(ws, state["loop"])
        ws.proto_dir(state["loop"]).mkdir(parents=True, exist_ok=True)
        audit(ws, "TRANSITION", event="close-loop-next", to="SEED", loop=state["loop"])
        print(f"CLOSE_LOOP -> SEED (loop {state['loop']})")
    else:
        state["stage"] = "DONE"
        save_state(ws, state)
        audit(ws, "TRANSITION", event="close-loop", to="DONE")
        print("CLOSE_LOOP -> DONE")


# --------------------------------------------------------------------------- #
# Argument parser
# --------------------------------------------------------------------------- #

def build_parser():
    p = argparse.ArgumentParser(prog="loops.py", description="LOOPS harness CLI")
    p.add_argument("--root", help="Override the .loops workspace location.")
    sub = p.add_subparsers(dest="command")

    sub.add_parser("init", help="Initialize the .loops workspace.")
    s = sub.add_parser("status", help="Print current state summary.")
    sub.add_parser("next", help="Print the next orchestrator directive.")
    sub.add_parser("advance", help="Validate artifacts and transition state.")
    sub.add_parser("gate", help="Run spec hash check, gates, and plugins.")
    s = sub.add_parser("seed", help="SEED -> SCAN.")
    s = sub.add_parser("choose", help="CHOOSE_SCOPE -> PROTOTYPE.")
    s.add_argument("--option", required=True)
    s.add_argument("--notes", default="")
    s = sub.add_parser("proto", help="PROTO_CHECK steering.")
    s.add_argument("--action", required=True, choices=["refine", "pivot", "lock"])
    s.add_argument("--variant", default="")
    s.add_argument("--notes", default="")
    s = sub.add_parser("approve-spec", help="SPEC_APPROVAL -> BUILD.")
    s.add_argument("--notes", default="")
    sub.add_parser("next-bolt", help="BOLT_CHECK -> BUILD (bolt+1).")
    s = sub.add_parser("steer", help="Write human_feedback.md -> BUILD.")
    s.add_argument("--feedback", default="")
    sub.add_parser("finish-build", help="BOLT_CHECK -> PUBLISH.")
    s = sub.add_parser("confirm-deploy", help="DEPLOY_CONFIRM -> MEASURE.")
    s.add_argument("--tag", default="")
    s.add_argument("--url", default="")
    s.add_argument("--notes", default="")
    sub.add_parser("reset-breaker", help="Clear circuit breaker -> BUILD.")
    s = sub.add_parser("close-loop", help="Archive loop and reset.")
    s.add_argument("--next", action="store_true")
    s.add_argument("--candidate", default="")
    s.add_argument("--notes", default="")
    return p


COMMANDS = {
    "init": cmd_init,
    "status": cmd_status,
    "next": cmd_next,
    "advance": cmd_advance,
    "gate": cmd_gate,
    "seed": cmd_seed,
    "choose": cmd_choose,
    "proto": cmd_proto,
    "approve-spec": cmd_approve_spec,
    "next-bolt": cmd_next_bolt,
    "steer": cmd_steer,
    "finish-build": cmd_finish_build,
    "confirm-deploy": cmd_confirm_deploy,
    "reset-breaker": cmd_reset_breaker,
    "close-loop": cmd_close_loop,
}


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        sys.exit(EXIT_FAIL)
    ws = Workspace(args.root)
    COMMANDS[args.command](ws, args)


if __name__ == "__main__":
    main()
