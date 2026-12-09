#!/usr/bin/env python3
"""Prumo core: deterministic state machine, gates, and CLI.

Standard-library only. No third-party imports.
"""

import argparse
import contextlib
import datetime as _dt
import fnmatch
import hashlib
import html as _html
import http.server
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path, PurePosixPath

# --------------------------------------------------------------------------- #
# Constants and default configuration
# --------------------------------------------------------------------------- #

# Stages where `advance` is a valid command.
ADVANCE_STAGES = {"SPEC", "BUILD", "REVIEW"}

# The machine's full path, in order. Used by `status` to show where the human is.
STAGE_ORDER = [
    "SEED", "SPEC", "SPEC_APPROVAL", "BUILD", "GATE", "REVIEW", "CHECK", "DONE",
]

# Prumo 1.x stages. There is no migration path: encountering one means this
# workspace belongs to the old machine and must be reinitialized or upgraded.
REMOVED_STAGES = {
    "SCAN", "CHOOSE_SCOPE", "PROTOTYPE", "PROTO_CHECK", "BOLT_CHECK",
    "PUBLISH", "DEPLOY_CONFIRM", "MEASURE", "CLOSE_LOOP",
}

# Human-facing display names. The tokens (stage names, directives, state keys,
# artifact filenames, audit events) are the machine contract and never change;
# these labels are what humans read in text mode, status and the dashboard.
# "loop" displays as "run", "bolt" as "build pass", "retries" as attempts.
STAGE_LABELS = {
    "SEED": "Seed",
    "SPEC": "Spec",
    "SPEC_APPROVAL": "Spec approval",
    "BUILD": "Build",
    "GATE": "Gate",
    "REVIEW": "Review",
    "CHECK": "Check",
    "DONE": "Done",
}

DIRECTIVE_LABELS = {
    "WAIT_HUMAN": "Decision needed",
    "DISPATCH_WORKER": "Worker needed",
    "RUN_LOCAL": "Run locally",
    "CIRCUIT_BREAKER": "Circuit breaker tripped",
    "DONE": "Done",
}


def stage_label(stage):
    """The human-facing name of a stage token ('SPEC_APPROVAL' -> 'Spec approval')."""
    return STAGE_LABELS.get(stage, stage)


def directive_label(token):
    """The human-facing name of a directive token ('WAIT_HUMAN' -> 'Decision needed')."""
    return DIRECTIVE_LABELS.get(token, token)


def directive_display(token):
    """Friendly label with the machine token in parens when it adds information.

    The parens keep text output greppable and teach the mapping; they are
    dropped when the label already is the token ('Done (DONE)' helps nobody).
    """
    label = directive_label(token)
    if label.upper().replace(" ", "_").replace("—", "_") == token:
        return label
    return f"{label} ({token})"


def attempt_str(state, cfg):
    """'attempt 1 of 3' — retries count failures, but humans count tries."""
    return f"attempt {state.get('retries', 0) + 1} of {cfg.get('max_retries', 0) + 1}"


def _trans_str(frm, to, extra=""):
    """The human-readable rendering of a stage transition ('Spec approval -> Build')."""
    s = f"{stage_label(frm)} -> {stage_label(to)}"
    return f"{s} ({extra})" if extra else s

# What a human acting as the worker for a stage must produce. The text output
# of `next` uses this to tell a hand-driving user what to write, because the
# worker brief alone says "never run next/advance" and never names the role.
ROLE_OUTPUTS = {
    "SPEC": ("specifier", ".prumo/artifacts/01_spec.md"),
    "BUILD": ("builder",
              ".prumo/artifacts/bolts/bolt_XX.md, the production code, and its tests"),
    "REVIEW": ("reviewer", ".prumo/artifacts/03_review.md"),
}

DEFAULT_CONFIG = {
    "project_name": "target-project",
    "max_retries": 2,
    "gate_timeout_sec": 1800,
    "scope_check": True,
    "approvers": [],
    "gates": [
        {"name": "Lint", "cmd": ""},
        {"name": "Tests", "cmd": ""},
        {"name": "Build", "cmd": ""},
    ],
    "plugins": [
        {
            "name": "visual_proof",
            "enabled": False,
            "cmd": "{python} .prumo/plugins/web_visual.py --urls / --viewports 1440x900,390x844",
        }
    ],
    "worker_constraints": [
        "Never modify .prumo/artifacts/01_spec.md after human approval.",
        "Keep each Bolt focused on the files listed in 01_spec.md Section 4.",
    ],
    # Optional headless worker execution. "subagent" (the default) means the
    # orchestrator dispatches a sub-session, exactly as before; any other value
    # is a command template with the {prompt_file} placeholder, run by
    # `run-worker` (e.g. "claude -p {prompt_file}").
    "worker_runner": "subagent",
}

DEFAULT_STATE = {
    "loop": 1,
    "stage": "SEED",
    "bolt": 1,
    "retries": 0,
    "awaiting_human": True,
    "circuit_broken": False,
    "spec_hash": "",
    "updated_at": "",
    "bolt_base": "",
    "baseline": {},
    # Monotonic state versioning. state_version bumps on every save_state;
    # last_polled_version records the version the orchestrator last observed
    # (`next`, or a chained directive). A fresh workspace starts unpolled (0),
    # so the first `next` is required before anything may mutate state.
    "state_version": 1,
    "last_polled_version": 0,
    # Physical blind review: files moved into .prumo/.sealed/ while the state
    # machine sits in REVIEW. Each entry is
    #   {"path": "<repo-relative original>", "sealed": "<repo-relative sealed copy>",
    #    "sha256": "<digest of the file at seal time>"}
    # so unsealing restores each file to the exact path it came from and can
    # prove the bytes survived the round trip.
    "sealed_files": [],
}

ARTIFACT_FILES = ["00_seed.md", "01_spec.md", "02_evidence.md", "03_review.md"]

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_TAMPER = 2
EXIT_WORKER = 3
EXIT_NOT_RUN = 4
EXIT_APPROVAL = 5

MASK = "<MASKED>"

# The parsed CLI arguments of the running command (set by main()). emit_chained
# reads `--json` from here so every mutating command chains the next directive
# without threading a flag through thirteen signatures.
_ARGS = None

# Prose tropes that trigger a warning on `advance`. Hardcoded to match the
# "Words and patterns" section of templates/style_guide.md; a unit test
# asserts the two stay in sync.
PROSE_TROPES = [
    "delve", "leverage", "seamless", "seamlessly", "robust", "streamline",
    "empower", "unlock", "elevate", "tapestry", "testament", "pivotal",
    "game-changer", "cutting-edge", "revolutionary", "transformative",
    "holistic", "synergy", "paradigm", "landscape", "realm", "navigate the",
    "in today's", "it's worth noting", "it is worth noting", "needless to say",
    "at the end of the day", "quietly", "deeply", "truly", "arguably",
    "furthermore", "moreover", "ultimately", "not just", "more than just",
]

# B3: words that must not appear in a SPEC acceptance-criterion requirement.
# Matched case-insensitively with word boundaries; multi-word phrases match
# as phrases.
SUBJECTIVE_WORDS = [
    "fast", "faster", "quick", "quickly", "clean", "nice", "good", "better",
    "best", "intuitive", "user-friendly", "seamless", "seamlessly", "robust",
    "scalable", "simple", "simply", "easy", "easily", "modern", "beautiful",
    "elegant", "efficient", "efficiently", "appropriate", "appropriately",
    "properly", "reasonable", "adequate", "sufficient", "as needed",
    "as appropriate", "high-quality", "performant", "responsive",
]


# --------------------------------------------------------------------------- #
# Workspace discovery
# --------------------------------------------------------------------------- #

class Workspace:
    """Resolves the .prumo workspace and repo root from --root or cwd."""

    def __init__(self, root_override=None):
        if root_override:
            self.workspace = Path(root_override).resolve()
        else:
            here = Path(__file__).resolve().parent
            if here.name == ".prumo":
                self.workspace = here
            else:
                self.workspace = Path.cwd().resolve() / ".prumo"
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
    def core_md_path(self):
        return self.workspace / "core.md"

    @property
    def core_json_path(self):
        return self.workspace / "core.json"

    @property
    def core_schema_path(self):
        return self.workspace / "core.schema.json"

    @property
    def artifacts_dir(self):
        return self.workspace / "artifacts"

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

    @property
    def sealed_dir(self):
        return self.workspace / ".sealed"

    @property
    def tmp_dir(self):
        """Harness-owned scratch space (never a worker deliverable)."""
        return self.workspace / ".tmp"

    def artifact(self, name):
        return self.artifacts_dir / name

    def bolt_path(self, bolt):
        return self.bolts_dir / f"bolt_{bolt:02d}.md"

    def history_loop_dir(self, loop):
        return self.history_dir / f"loop_{loop:02d}"


# --------------------------------------------------------------------------- #
# Logging helpers
# --------------------------------------------------------------------------- #

def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def py_launcher():
    """Return 'python' if it's on PATH, else 'python3'. Used in command strings Prumo prints."""
    if shutil.which("python"):
        return "python"
    return "python3"


def expand_python(cmd):
    """Replace {python} in a gate/plugin command with the quoted sys.executable.

    Uses shlex.quote on POSIX, subprocess.list2cmdline on Windows.
    """
    if "{python}" not in cmd:
        return cmd
    exe = sys.executable
    if sys.platform == "win32":
        quoted = subprocess.list2cmdline([exe])
    else:
        quoted = shlex.quote(exe)
    return cmd.replace("{python}", quoted)


def prose_warnings(text):
    """Return list of (lineno, term) for prose tropes found outside HTML comments.

    lineno is 1-based. Lines inside HTML comments (<!-- ... -->) are skipped;
    a comment may span multiple lines.
    """
    results = []
    in_comment = False
    for idx, ln in enumerate(text.split("\n"), start=1):
        stripped = ln
        # handle multi-line comments: toggle on <!-- and off -->
        cursor = 0
        while cursor < len(stripped):
            if in_comment:
                end = stripped.find("-->", cursor)
                if end == -1:
                    stripped = ""  # whole line inside comment
                    break
                in_comment = False
                cursor = end + 3
            else:
                start = stripped.find("<!--", cursor)
                if start == -1:
                    break
                # check there's no --> before this <!-- on the same line
                in_comment = True
                cursor = start + 4
        if in_comment:
            # line fully inside a comment (or ended inside one)
            continue
        low = stripped.lower()
        for term in PROSE_TROPES:
            pat = r"(?<![\w-])" + re.escape(term) + r"(?![\w-])"
            if re.search(pat, low):
                results.append((idx, term))
    return results


def _run_prose_lint(ws, names):
    """Print prose warnings for the given artifact names. Never changes exit code."""
    for name in names:
        path = ws.artifact(name)
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for lineno, term in prose_warnings(text):
            sys.stderr.write(
                f"warning: prose: {name}:{lineno}: '{term}'\n"
            )


def _strip_html_comments(text):
    """Remove all <!-- ... --> comments (including multi-line)."""
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def _find_section_lines(text, heading_prefix):
    """Return (start_idx, end_idx) of the first section whose heading line
    starts with heading_prefix (e.g. '## 3.'). end_idx is the index of the
    next ## heading at the same or shallower level, or len(lines)."""
    lines = text.split("\n")
    start = None
    for i, ln in enumerate(lines):
        if ln.startswith(heading_prefix):
            start = i
            break
    if start is None:
        return None, None
    # find the next ## heading (not ###)
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## ") and not lines[j].startswith("### "):
            end = j
            break
    return start, end



def lint_spec(text):
    """Lint the v2 build contract in 01_spec.md.

    The machine checks the parts that make the contract executable: concrete
    objective/baseline/constraints, binary acceptance criteria, a bolt plan
    with file scopes, and no unresolved template placeholders in the bolt plan.
    Returns a list of error strings (empty means valid).
    """
    errors = []
    body = _strip_html_comments(text)
    lines = body.split("\n")

    def section_lines(prefix):
        start, end = _find_section_lines(body, prefix)
        if start is None:
            return []
        return lines[start:end if end is not None else len(lines)]

    def field_value(sec_lines, label):
        pat = re.compile(r"^- \*\*" + re.escape(label) + r":\*\*[ \t]*(.*)$")
        for ln in sec_lines:
            m = pat.match(ln)
            if m:
                return m.group(1).strip().strip("`")
        return ""

    def unresolved(value):
        value = value.strip()
        if not value:
            return True
        if re.fullmatch(r"\([^)]*\)", value):
            return True
        if re.fullmatch(r"(?:`?<[^`>]+>`?\s*)+", value):
            return True
        return False

    # Sections 1 and 2 carry the minimum context a builder/reviewer needs.
    s1 = section_lines("## 1.")
    if not s1:
        errors.append("Section 1 (Objective, Repo Baseline & Success Signal) is missing")
    else:
        for label in (
            "Objective",
            "Target User & Context",
            "Repo Baseline",
            "Success Signal / Measurement Anchor",
        ):
            if unresolved(field_value(s1, label)):
                errors.append(f"Section 1 field '{label}' is empty or still a template placeholder")

    s2 = section_lines("## 2.")
    if not s2:
        errors.append("Section 2 (Constraints & Explicit Exclusions) is missing")
    else:
        for label in ("Hard Constraints", "Forbidden Approaches"):
            if unresolved(field_value(s2, label)):
                errors.append(f"Section 2 field '{label}' is empty or still a template placeholder")
        exclusion_rows = []
        for ln in s2:
            m = re.match(r"^\s*\d+\.\s+\*\*Exclusion\s+\d+:\*\*\s*(.*)$", ln)
            if m:
                exclusion_rows.append(m.group(1).strip())
        explicit_none = any(
            re.match(r"none\s*[—–-]\s*\S+", ln.strip(), re.I)
            for ln in s2
        )
        filled_rows = [
            row for row in exclusion_rows
            if row and not re.fullmatch(r"[—–-]?\s*\*?Reason:\*?\s*", row)
            and not re.search(r"<[^>]+>", row) and "path/to/" not in row
        ]
        if not explicit_none and not filled_rows:
            errors.append(
                "Section 2 must name at least one exclusion with a reason, or explicitly "
                "write 'None — <reason>'"
            )
        for row in exclusion_rows:
            if re.search(r"<[^>]+>", row) or "path/to/" in row:
                errors.append("Section 2 exclusions contain template placeholders")
                break

    # --- Section 3: Acceptance Criteria ---
    s3_start, s3_end = _find_section_lines(body, "## 3.")
    if s3_start is None:
        errors.append("Section 3 (Acceptance Criteria) is missing")
        s3_lines = []
    else:
        s3_lines = lines[s3_start:s3_end]

    ac_rows = []
    in_table = False
    for ln in s3_lines:
        if re.match(r"^\|\s*`AC-\d+`", ln):
            in_table = True
            ac_rows.append(ln)
        elif in_table and ln.startswith("|") and not re.match(r"^\|[\s:|-]+\|?\s*$", ln):
            continue
        elif in_table and not ln.startswith("|"):
            in_table = False
    if not ac_rows:
        errors.append("Section 3 must have at least 1 acceptance-criterion row (e.g. `AC-01`)")

    valid_methods = {"UNIT_TEST", "GATE_CMD", "VISUAL_PROOF", "DIFF_AUDIT"}
    s4_start, s4_end = _find_section_lines(body, "## 4.")
    bolt_headings = set()
    if s4_start is not None:
        for ln in lines[s4_start:s4_end]:
            m = re.match(r"^###\s+`?Bolt\s+0*(\d+)`?", ln)
            if m:
                bolt_headings.add(int(m.group(1)))

    for row in ac_rows:
        cells = [c.strip() for c in row.split("|")]
        cells = [c for c in cells if c != ""]
        if len(cells) < 4:
            errors.append(f"AC row has too few columns: {row.strip()}")
            continue
        ac_id = cells[0].strip("`")
        requirement = cells[1]
        method = cells[2].strip("` ")
        target = cells[3]
        low_req = requirement.lower()
        for term in SUBJECTIVE_WORDS:
            pat = r"(?<![\w-])" + re.escape(term) + r"(?![\w-])"
            if re.search(pat, low_req):
                errors.append(f"{ac_id}: requirement contains subjective word '{term}': {requirement.strip()}")
        if "path/to/" in requirement:
            errors.append(f"{ac_id}: requirement contains 'path/to/' placeholder")
        if re.search(r"<[^>]+>", requirement):
            errors.append(f"{ac_id}: requirement contains a <...> placeholder")
        if method not in valid_methods:
            errors.append(f"{ac_id}: method must be one of {sorted(valid_methods)}, got '{method}'")
        targets = [t.strip().strip("`") for t in target.split(",") if t.strip()]
        if not targets:
            errors.append(f"{ac_id}: Target Bolt is empty")
        for t in targets:
            if t == "All Bolts":
                continue
            m = re.fullmatch(r"Bolt\s+0*(\d+)", t)
            if not m:
                errors.append(f"{ac_id}: invalid Target Bolt '{t}' (expected 'All Bolts' or 'Bolt N')")
            elif int(m.group(1)) not in bolt_headings:
                errors.append(f"{ac_id}: Target Bolt 'Bolt {int(m.group(1))}' has no heading in Section 4")

    # --- Section 4: Bolt Execution Plan ---
    if s4_start is None:
        errors.append("Section 4 (Bolt Execution Plan) is missing")
    else:
        s4_lines = lines[s4_start:s4_end]
        bolt_heading_re = re.compile(r"^###\s+`?Bolt\s+0*(\d+)`?")
        bolt_starts = [i for i, ln in enumerate(s4_lines) if bolt_heading_re.match(ln)]
        if not bolt_starts:
            errors.append("Section 4 must have at least 1 bolt heading")
        else:
            bolt_numbers = [
                int(bolt_heading_re.match(ln).group(1))
                for ln in s4_lines
                if bolt_heading_re.match(ln)
            ]
            if bolt_numbers != list(range(1, len(bolt_numbers) + 1)):
                errors.append(
                    "Section 4 bolt headings must be numbered sequentially "
                    "starting at Bolt 01"
                )
            for bi, start in enumerate(bolt_starts):
                end = bolt_starts[bi + 1] if bi + 1 < len(bolt_starts) else len(s4_lines)
                block = s4_lines[start:end]
                has_files = False
                has_bullet = False
                for ln in block:
                    if "Files Allowed to Create/Modify" in ln:
                        has_files = True
                        continue
                    if has_files and re.match(r"^\s+-\s+", ln):
                        entry = ln.split("-", 1)[1].strip().strip("`")
                        if entry and "path/to/" not in entry and not re.search(r"<[^>]+>", entry):
                            has_bullet = True
                            break
                if not has_files:
                    errors.append("Section 4 bolt is missing 'Files Allowed to Create/Modify'")
                elif not has_bullet:
                    errors.append("Section 4 bolt has no real allowed-file bullets")
        sec4_text = "\n".join(s4_lines)
        if "path/to/" in sec4_text:
            errors.append("Section 4 contains 'path/to/' placeholder")
        # In v2 the bolt plan is executable input, so placeholders are invalid
        # even when the author wrapped them in backticks.
        if re.search(r"<[^>]+>", sec4_text):
            errors.append("Section 4 contains a <...> placeholder")

    if s3_start is not None:
        sec3_text = "\n".join(lines[s3_start:s3_end if s3_end is not None else len(lines)])
        if "path/to/" in sec3_text:
            errors.append("Section 3 contains 'path/to/' placeholder")
        plain = re.sub(r"`[^`]*`", "", sec3_text)
        if re.search(r"<[^>]+>", plain):
            errors.append("Section 3 contains a <...> placeholder")
    return errors


def _seed_references(text):
    """Parse the §4 `- **Reference N:** <target> — *why:* <rationale>` rows.

    Shared by seed_missing_fields (validation) and build_north_star_block (the
    injected North Star). Returns a list of dicts in document order:
        {"n": "<N>", "target": str, "rationale": str, "none_escape": bool}
    Rules: a parenthetical-only side counts as empty; a row whose target is
    empty (including a why-only row) is an unfilled template row and is
    dropped; a target starting with 'None' is an escape whose reason is the
    remainder. The caller decides what an empty rationale or a reasonless
    'None' means.
    """
    out = []

    def parenthetical_only(value):
        return bool(re.fullmatch(r"\([^)]*\)", value.strip()))

    why_marker_re = re.compile(r"[*]*why[*]*:", re.I)
    reference_re = re.compile(r"^- \*\*Reference (\d+):\*\*[ \t]*(.*)$", re.M)
    for m in reference_re.finditer(text):
        ref_n = m.group(1)
        raw_value = m.group(2).strip()
        why_match = why_marker_re.search(raw_value)
        if why_match:
            raw_target = raw_value[:why_match.start()]
            # The template separates target and rationale with a dash before
            # '*why:'. Strip that delimiter (and surrounding whitespace) from
            # the end of the target side.
            target = re.sub(r"[—–\-\s]+$", "", raw_target).strip()
            # Markdown often writes the label as '*why:*' (the closing '*'
            # follows the colon). The lenient separator regex stops at the
            # colon, so consume any immediately following asterisks as part of
            # the separator rather than treating them as rationale text.
            rationale_start = why_match.end()
            while rationale_start < len(raw_value) and raw_value[rationale_start] == "*":
                rationale_start += 1
            rationale = raw_value[rationale_start:].strip()
        else:
            target = raw_value.strip()
            rationale = ""

        if parenthetical_only(target):
            target = ""
        if parenthetical_only(rationale):
            rationale = ""

        # Both-empty rows are unfilled template rows. A row with the why
        # filled but no target is likewise unfilled, not a valid reference.
        if not target:
            continue

        none_match = re.match(r"none\b", target, re.I)
        if none_match:
            remainder = target[none_match.end():]
            reason = re.sub(r"^[\s—–\-:,]+", "", remainder).strip()
            out.append({
                "n": ref_n,
                "target": target,
                "rationale": reason,
                "none_escape": True,
            })
            continue

        out.append({
            "n": ref_n,
            "target": target,
            "rationale": rationale,
            "none_escape": False,
        })
    return out


def seed_missing_fields(text):
    """C4: return list of missing/invalid required entries from 00_seed.md.

    Required scalar fields: 'How this loop serves the core' (§1),
    'Core Problem / Goal' (§2), 'Primary User' (§3), and
    'Observable Outcome' (§7). A value that is just a parenthetical '( ... )'
    hint counts as empty; the §1 core link also treats a value made only of
    '<...>' placeholder tokens as empty.

    §4 references must carry their why: a non-empty target with an empty
    rationale is decoration, while a valid 'None — <reason>' escape satisfies
    the references requirement by itself.
    """
    missing = []

    def parenthetical_only(value):
        return bool(re.fullmatch(r"\([^)]*\)", value.strip()))

    def scalar_value(label):
        m = re.search(r"^- \*\*" + re.escape(label) + r":\*\*[ \t]*(.*)$", text, re.M)
        if not m:
            return None
        return m.group(1).strip()

    def scalar_missing(label, display, angle_tokens_empty=False):
        val = scalar_value(label)
        if val is None or not val or parenthetical_only(val):
            missing.append(display)
            return
        if angle_tokens_empty and _core_placeholder(val):
            missing.append(display)

    # Sections 1-3, in seed order.
    scalar_missing(
        "How this loop serves the core",
        "How this loop serves the core (§1)",
        angle_tokens_empty=True,
    )
    scalar_missing("Core Problem / Goal", "Core Problem / Goal (§2)")
    scalar_missing("Primary User", "Primary User (§3)")

    # Section 4: references with the why. Unfilled template rows (both sides
    # empty) count as absent rather than as malformed references.
    reference_errors = []
    has_valid_reference = False
    has_valid_none_escape = False
    for ref in _seed_references(text):
        if ref["none_escape"]:
            if ref["rationale"]:
                has_valid_none_escape = True
            else:
                reference_errors.append(
                    "References (§4): 'None' needs a reason — e.g. 'None — greenfield loop'"
                )
            continue

        if not ref["rationale"]:
            reference_errors.append(
                f"References (§4): Reference {ref['n']} has a target but no why — "
                "a reference without its why is decoration"
            )
        else:
            has_valid_reference = True

    missing.extend(reference_errors)
    if not has_valid_none_escape and not has_valid_reference:
        missing.append(
            "References (§4): no references with their why — add one, or write "
            "'None — greenfield loop' if this loop truly stands alone"
        )

    # Section 7 comes after the reference entries in seed order.
    scalar_missing("Observable Outcome", "Observable Outcome (§7)")
    return missing


def _count_open_questions(text, section_heading_prefix):
    """Count non-empty numbered items under '### Open Questions for Human'
    within the section starting at section_heading_prefix. Returns -1 if the
    subsection is absent (so callers can warn, not error)."""
    body = _strip_html_comments(text)
    lines = body.split("\n")
    # find the section
    sec_start = None
    for i, ln in enumerate(lines):
        if ln.startswith(section_heading_prefix):
            sec_start = i
            break
    if sec_start is None:
        return -1
    # find the next ## heading (end of section)
    sec_end = len(lines)
    for j in range(sec_start + 1, len(lines)):
        if lines[j].startswith("## ") and not lines[j].startswith("### "):
            sec_end = j
            break
    sec_lines = lines[sec_start:sec_end]
    # find '### Open Questions for Human'
    oq_start = None
    for i, ln in enumerate(sec_lines):
        if ln.strip() == "### Open Questions for Human":
            oq_start = i + 1
            break
    if oq_start is None:
        return -1
    count = 0
    for ln in sec_lines[oq_start:]:
        if ln.startswith("### ") or ln.startswith("## "):
            break
        m = re.match(r"^\s*\d+\.\s+(.+)$", ln)
        if m and m.group(1).strip():
            count += 1
    return count


def lint_spec_open_questions(text):
    """C3 checks for SPEC advance (01_spec.md). Returns (errors, warnings)."""
    errors = []
    warnings = []
    n = _count_open_questions(text, "## 7.")
    if n == -1:
        warnings.append("Section 7 (Open Questions) is absent (warning)")
    elif n > 5:
        errors.append(f"Section 7 'Open Questions for Human' has {n} items; at most 5 allowed")
    return errors, warnings


def _audit_format_value(v):
    """Values containing whitespace or '|' are written with json.dumps."""
    if isinstance(v, str) and (" " in v or "\t" in v or "|" in v or "\n" in v):
        return json.dumps(v)
    return str(v)


def _read_last_hash(path):
    """Return the h= value of the last line, or '' if none/missing."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return ""
    if not lines:
        return ""
    last = lines[-1]
    m = re.search(r"\| h=([0-9a-f]+)\s*$", last)
    if m:
        return m.group(1)
    return ""


def audit(ws, evt, **kv):
    path = ws.audit_path
    prev_h = _read_last_hash(path)
    body = f"{now_iso()} | {evt}"
    if kv:
        body += " | " + " | ".join(f"{k}={_audit_format_value(v)}" for k, v in kv.items())
    h = hashlib.sha256((prev_h + body).encode()).hexdigest()[:16]
    line = body + f" | h={h}\n"
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def verify_audit(path):
    """Return (status, detail). status is PASS, WARN or FAIL."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return "FAIL", f"cannot read {path}"
    if not lines:
        return "PASS", "empty audit log"
    prev_h = ""
    status = "PASS"
    detail = ""
    for i, ln in enumerate(lines, start=1):
        m = re.search(r"\| h=([0-9a-f]+)\s*$", ln)
        if not m:
            # legacy line without a hash -> WARN
            if status != "FAIL":
                status = "WARN"
                detail = f"line {i}: legacy entry without h="
            continue
        h = m.group(1)
        body = ln[: m.start()]  # everything before " | h=..."
        # the line format is "<body> | h=<hash>"; ln[:m.start()] is "<body> "
        # (with the trailing space that precedes "| h="). Strip it.
        body = body.rstrip()
        expected = hashlib.sha256((prev_h + body).encode()).hexdigest()[:16]
        if h != expected:
            return "FAIL", f"line {i}: hash mismatch (expected {expected}, got {h})"
        prev_h = h
    return status, detail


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
            state = json.load(fh)
    except FileNotFoundError:
        die(f"state.json not found at {ws.state_path}. Run 'init' first.", EXIT_FAIL)
    except json.JSONDecodeError as exc:
        die(f"state.json is corrupt: {exc}", EXIT_FAIL)
    if not isinstance(state, dict):
        die("state.json: top-level value must be an object.", EXIT_FAIL)
    stage = state.get("stage")
    if stage in REMOVED_STAGES:
        die(
            f"workspace uses removed Prumo 1.x stage '{stage}'. Prumo 2.0 has no "
            "migration path for the 16-stage machine; reinitialize the workspace "
            "or upgrade with an explicit migration before continuing.",
            EXIT_FAIL,
        )
    if stage not in STAGE_ORDER:
        die(
            f"state.json has unknown stage '{stage}'. Restore a valid Prumo 2.0 "
            "state or reinitialize the workspace.",
            EXIT_FAIL,
        )
    # Backward compatibility: a workspace written before state versioning has
    # no version fields. Detect that BEFORE the DEFAULT_STATE fill below — once
    # the fill has run, a legacy file is indistinguishable from a fresh one.
    # A legacy workspace initializes both to 1 (equal, so upgrading never
    # punishes a live session with a stale-state refusal); a fresh `init` keeps
    # last_polled_version 0 from DEFAULT_STATE, so its first `next` is required.
    legacy = "last_polled_version" not in state
    # Migration: fill missing keys from DEFAULT_STATE (B9).
    changed = False
    for k, v in DEFAULT_STATE.items():
        if k not in state:
            state[k] = v
            changed = True
    # A field that is present but unusable (truncated by an editor, say) is
    # repaired the same way as an absent one: the pair is meaningless unless
    # both are integers, and a corrupt pair must never wedge every command.
    if not isinstance(state.get("state_version"), int) or not isinstance(
        state.get("last_polled_version"), int
    ):
        legacy = True
    if legacy:
        state["state_version"] = 1
        state["last_polled_version"] = 1
        changed = True
    if changed:
        # The migration is not a transition: write the file directly so the
        # version counter is never bumped by filling in missing keys.
        _persist_state(ws, state)
    return state


def _persist_state(ws, state):
    """Write state.json without bumping state_version.

    Used where a save must not count as a state transition: the load-time
    migration, and recording `last_polled_version` after a chained directive.
    """
    state["updated_at"] = now_iso()
    tmp = ws.state_path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, ws.state_path)


def save_state(ws, state):
    """Persist a state mutation and advance the monotonic state_version.

    Every command that mutates state saves exactly once, so one command is
    exactly one increment.
    """
    state["state_version"] = state.get("state_version", 0) + 1
    _persist_state(ws, state)


def mark_polled(ws, state):
    """Record that the orchestrator has observed the current state.

    Persists without bumping state_version: observing is not a transition.
    """
    state["last_polled_version"] = state.get("state_version", 1)
    _persist_state(ws, state)


def require_fresh_poll(ws, state):
    """Refuse to mutate state the orchestrator has not observed.

    `next` (and a chained directive) records last_polled_version; a plain
    mutating command does not. So two transitions back-to-back — or a step
    invented after a failure — are refused until the orchestrator polls again.
    """
    version = state.get("state_version", 1)
    polled = state.get("last_polled_version", 0)
    if polled != version:
        die(
            f"STALE_STATE: state_version is {version} (last polled {polled}). "
            "Run 'python .prumo/prumo.py next --json' before mutating state.",
            EXIT_FAIL,
        )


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


def _config_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate_config(cfg):
    if not isinstance(cfg, dict):
        die("config.json: top-level value must be an object.")
    for field in ("project_name", "max_retries", "gates", "plugins", "worker_constraints"):
        if field not in cfg:
            die(f"config.json: missing required field '{field}'.")
    if not isinstance(cfg["project_name"], str):
        die("config.json: 'project_name' must be a string.")
    if not _config_int(cfg["max_retries"]) or cfg["max_retries"] < 0:
        die("config.json: 'max_retries' must be an integer >= 0.")
    # Optional: gate_timeout_sec
    if "gate_timeout_sec" in cfg:
        if not _config_int(cfg["gate_timeout_sec"]) or cfg["gate_timeout_sec"] <= 0:
            die("config.json: 'gate_timeout_sec' must be a positive integer.")
    # Optional: scope_check
    if "scope_check" in cfg and not isinstance(cfg["scope_check"], bool):
        die("config.json: 'scope_check' must be a boolean true/false, not a string or number.")
    # Optional: approvers
    if "approvers" in cfg:
        if not isinstance(cfg["approvers"], list) or not all(
            isinstance(x, str) for x in cfg["approvers"]
        ):
            die("config.json: 'approvers' must be a list of strings.")
    if not isinstance(cfg["gates"], list):
        die("config.json: 'gates' must be a list.")
    for i, g in enumerate(cfg["gates"]):
        if not isinstance(g, dict) or "name" not in g or "cmd" not in g:
            die(f"config.json: gates[{i}] must have 'name' and 'cmd'.")
        if not isinstance(g["name"], str) or not isinstance(g["cmd"], str):
            die(f"config.json: gates[{i}].name and .cmd must be strings.")
        if "timeout_sec" in g:
            if not _config_int(g["timeout_sec"]) or g["timeout_sec"] <= 0:
                die(f"config.json: gates[{i}].timeout_sec must be a positive integer.")
    if not isinstance(cfg["plugins"], list):
        die("config.json: 'plugins' must be a list.")
    for i, p in enumerate(cfg["plugins"]):
        if not isinstance(p, dict):
            die(f"config.json: plugins[{i}] must be an object.")
        for k in ("name", "enabled", "cmd"):
            if k not in p:
                die(f"config.json: plugins[{i}] missing '{k}'.")
        if not isinstance(p["name"], str) or not isinstance(p["cmd"], str):
            die(f"config.json: plugins[{i}].name and .cmd must be strings.")
        if not isinstance(p["enabled"], bool):
            die(f"config.json: plugins[{i}].enabled must be a bool.")
        if "timeout_sec" in p:
            if not _config_int(p["timeout_sec"]) or p["timeout_sec"] <= 0:
                die(f"config.json: plugins[{i}].timeout_sec must be a positive integer.")
    if not isinstance(cfg["worker_constraints"], list) or not all(
        isinstance(x, str) for x in cfg["worker_constraints"]
    ):
        die("config.json: 'worker_constraints' must be a list of strings.")
    # Optional: worker_runner. "subagent" (or absent) is the default: nothing
    # changes. Anything else is a command template that must carry the
    # {prompt_file} placeholder, or run-worker would have nothing to point the
    # child at. A blank string is treated as absent.
    if "worker_runner" in cfg:
        runner = cfg["worker_runner"]
        if not isinstance(runner, str):
            die("config.json: 'worker_runner' must be a string.")
        if runner.strip() and runner.strip() != "subagent" and "{prompt_file}" not in runner:
            die(
                "config.json: 'worker_runner' is a command template and must contain "
                "the '{prompt_file}' placeholder (e.g. \"claude -p {prompt_file}\")."
            )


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
    """Blank the lines the CLI itself writes, so the digest covers the contract.

    The digest lines are written after the digest is computed; the amendment
    trail is written *before* it (an amendment must be recorded inside the
    contract it produced) and grows on every amendment. Masking both keeps
    the digest a fingerprint of the contract's content rather than of the
    bookkeeping around it.
    """
    return re.sub(
        r"^(- \*\*(?:Frozen SHA-256|Spec SHA-256 Digest|Amendments|Last Amendment):\*\*).*$",
        r"\1 <MASKED>",
        text,
        flags=re.MULTILINE,
    )


def spec_digest_text(text):
    """The digest of spec *text*, identical to what spec_digest would return
    once that text is on disk. Lets a command check a candidate contract
    before committing it to a file."""
    return hashlib.sha256(_mask_spec_text(text).encode("utf-8")).hexdigest()


def spec_digest(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    return spec_digest_text(text)


def write_spec_digests(path, digest):
    """Write the digest into both digest lines of 01_spec.md, wrapped in backticks."""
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
            if name == "03_review.md":
                stub = "STATUS: PENDING\n\n# Blind Code Review\n\nLoop %02d\n" % loop
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(stub)


def reset_review(ws, loop):
    """Reset 03_review.md from its template (so an old APPROVED can't carry over)."""
    src = ws.artifact_templates_dir / "03_review.md"
    dest = ws.artifact("03_review.md")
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
    if name == "BOLT":
        raw = pristine_template_text(ws, "bolt_template.md", loop)
        if raw is not None and content == raw:
            return False, f"artifact is an unsubstituted bolt-template copy: {label}"
    return True, ""


# --------------------------------------------------------------------------- #
# Project core (R3/R5)
#
# R3: core.json is the source of truth; core.md is its deterministic render.
# Drift means "differs from the render" — exact string equality, not fuzzy
# name-matching. R5: core.schema.json is documentation/reference only; the
# validation below is hand-rolled stdlib code — no jsonschema import.
# --------------------------------------------------------------------------- #

# The exact fix command cited in every core validation error that --render-md
# repairs. Kept literal (not py_launcher()) so render_core_md stays a pure
# function of its input data.
CORE_RENDER_FIX = 'python .prumo/prumo.py core --render-md --approved-by "<Name>"'

CORE_INTERVIEW_HINT = (
    "the core interview must happen: ask the human what the project is about, "
    "what it solves, what survives the stripping test, and which references "
    "guide it (with the why)"
)

# Interview guidance appended to each required-string error so an orchestrator
# can run the core interview straight from the diagnostics.
CORE_REQUIRED_STRINGS = [
    ("project", "what is this project called?"),
    ("written_at", f"when was the core first written (YYYY-MM-DD)? Stamp it with: {CORE_RENDER_FIX}"),
    ("approved_by", f"who approved the core? Stamp it with: {CORE_RENDER_FIX}"),
    ("last_revised", f"when was the core last revised? Stamp it with: {CORE_RENDER_FIX}"),
    ("about", "what is this project — identity, not a feature list?"),
    ("solves", "what pain justifies this project, and for whom?"),
    ("innermost_core", "what survives every cut of the stripping test?"),
]

CORE_INSPIRATION_FIELDS = [
    ("name", "what is this reference called?"),
    ("what", "what is it, in one line?"),
    ("why", "why does this reference matter to the project?"),
    ("take", "what does the project take from it?"),
    ("leave", "what does the project leave behind?"),
]

CORE_ANTI_FIELDS = [
    ("refuses", "what does the project refuse to become?"),
    ("because", "why does it refuse that?"),
]

CORE_INSPIRATIONS_GUIDANCE = (
    "name at least one reference that inspires the project, with the why — "
    "a reference without its why is decoration"
)

CORE_ANTI_GUIDANCE = (
    "name at least one thing this project refuses to become, and why — "
    "negative space is design"
)


def _core_placeholder(value):
    """True if a stripped string consists entirely of <...> tokens.

    Values that merely contain angle brackets inside real prose do not count.
    """
    return bool(re.fullmatch(r"(<[^>]*>\s*)+", value.strip()))


def render_core_md(data):
    """Deterministic render of core.md from parsed core.json data (R3).

    core.json is the source of truth; core.md is valid exactly when it equals
    this render byte-for-byte. Pure: same input -> byte-identical output,
    ending in exactly one trailing newline. Expects validated data.
    """
    lines = []
    lines.append("# Project Core — The Innermost Ring")
    lines.append("")
    lines.append(f"- **Project:** `{data['project'].strip()}`")
    lines.append(f"- **Written At:** `{data['written_at'].strip()}`")
    lines.append(f"- **Approved By:** `{data['approved_by'].strip()}`")
    lines.append(f"- **Last Revised:** `{data['last_revised'].strip()}`")
    lines.append("")
    lines.append(
        "<!-- This file is the project's innermost ring. It is written once, "
        "revised rarely, and read by every agent — the single exception to "
        "stage input isolation. The human owns it."
    )
    lines.append("")
    lines.append(
        "This file is a deterministic render of `.prumo/core.json` — do not "
        "edit it by hand: hand edits fail validation. Edit the JSON instead "
        f"and re-render with `{CORE_RENDER_FIX}`. -->"
    )
    lines.append("")
    lines.append("## 1. What This Project Is About")
    lines.append("")
    lines.append(data["about"].strip())
    lines.append("")
    lines.append("## 2. What It Solves")
    lines.append("")
    lines.append(data["solves"].strip())
    lines.append("")
    lines.append("## 3. The Innermost Core")
    lines.append("")
    lines.append("**What survives every cut:**")
    lines.append("")
    lines.append(data["innermost_core"].strip())
    lines.append("")
    lines.append("## 4. Inspirations — With the Why")
    lines.append("")
    for i, entry in enumerate(data["inspirations"], 1):
        lines.append(f"### Inspiration {i}: `{entry['name'].strip()}`")
        lines.append(f"- **What it is:** {entry['what'].strip()}")
        lines.append(f"- **Why it inspires:** {entry['why'].strip()}")
        lines.append(f"- **What to take:** {entry['take'].strip()}")
        lines.append(f"- **What to leave behind:** {entry['leave'].strip()}")
        lines.append("")
    lines.append("## 5. Anti-Inspirations")
    lines.append("")
    for entry in data["anti_inspirations"]:
        lines.append(
            f"- **Refuses:** {entry['refuses'].strip()}"
            f" — *because:* {entry['because'].strip()}"
        )
    return "\n".join(lines).rstrip("\n") + "\n"


def _core_field_error(errors, data, key, guidance, path):
    """Append one error if data[key] is missing, not a string, empty, or an
    unresolved <...> placeholder. Never raises."""
    if key not in data:
        errors.append(f"core.json: {path} is missing — {guidance}")
        return
    val = data[key]
    if not isinstance(val, str):
        errors.append(f"core.json: {path} must be a string, got {type(val).__name__} — {guidance}")
        return
    if not val.strip():
        errors.append(f"core.json: {path} is empty — {guidance}")
        return
    if _core_placeholder(val):
        errors.append(f"core.json: {path} is an unresolved placeholder — {guidance}")


def validate_core_data(data, errors):
    """Append field-level errors for parsed core.json data (a dict). Never raises."""
    for key, guidance in CORE_REQUIRED_STRINGS:
        _core_field_error(errors, data, key, guidance, key)
    # inspirations: list of >= 1 objects with five non-empty strings each
    if "inspirations" not in data:
        errors.append(f"core.json: inspirations is missing — {CORE_INSPIRATIONS_GUIDANCE}")
    elif not isinstance(data["inspirations"], list):
        errors.append(
            f"core.json: inspirations must be a list, got {type(data['inspirations']).__name__}"
            f" — {CORE_INSPIRATIONS_GUIDANCE}"
        )
    elif not data["inspirations"]:
        errors.append(f"core.json: inspirations is empty — {CORE_INSPIRATIONS_GUIDANCE}")
    else:
        for i, entry in enumerate(data["inspirations"]):
            if not isinstance(entry, dict):
                errors.append(
                    f"core.json: inspirations[{i}] must be an object, got {type(entry).__name__}"
                    f" — {CORE_INSPIRATIONS_GUIDANCE}"
                )
                continue
            for key, guidance in CORE_INSPIRATION_FIELDS:
                _core_field_error(errors, entry, key, guidance, f"inspirations[{i}].{key}")
    # anti_inspirations: list of >= 1 objects with refuses/because
    if "anti_inspirations" not in data:
        errors.append(f"core.json: anti_inspirations is missing — {CORE_ANTI_GUIDANCE}")
    elif not isinstance(data["anti_inspirations"], list):
        errors.append(
            f"core.json: anti_inspirations must be a list, got {type(data['anti_inspirations']).__name__}"
            f" — {CORE_ANTI_GUIDANCE}"
        )
    elif not data["anti_inspirations"]:
        errors.append(f"core.json: anti_inspirations is empty — {CORE_ANTI_GUIDANCE}")
    else:
        for i, entry in enumerate(data["anti_inspirations"]):
            if not isinstance(entry, dict):
                errors.append(
                    f"core.json: anti_inspirations[{i}] must be an object, got {type(entry).__name__}"
                    f" — {CORE_ANTI_GUIDANCE}"
                )
                continue
            for key, guidance in CORE_ANTI_FIELDS:
                _core_field_error(errors, entry, key, guidance, f"anti_inspirations[{i}].{key}")


def validate_core(ws):
    """Validate .prumo/core.json and .prumo/core.md. Never raises.

    Returns (ok, errors). Errors are actionable and ordered logically:
    missing files first, then core.json fields, then the R3 drift check
    (core.md must equal render_core_md(core.json data) byte-for-byte).
    """
    errors = []
    data = None
    md_text = None

    # --- core.json exists, is non-empty, parses ---
    json_text = None
    if not ws.core_json_path.exists():
        errors.append(f"core.json: missing — {CORE_INTERVIEW_HINT}")
    else:
        try:
            json_text = ws.core_json_path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"core.json: cannot read ({exc}) — {CORE_INTERVIEW_HINT}")
        except UnicodeDecodeError as exc:
            errors.append(f"core.json: not valid UTF-8 ({exc}) — rewrite it as UTF-8 JSON")
    if json_text is not None:
        if not json_text.strip():
            errors.append(f"core.json: file is empty — {CORE_INTERVIEW_HINT}")
        else:
            try:
                data = json.loads(json_text)
            except json.JSONDecodeError as exc:
                errors.append(
                    f"core.json: invalid JSON ({exc.msg} at line {exc.lineno} column {exc.colno})"
                    " — fix the syntax so the core interview answers can live here"
                )
            else:
                if not isinstance(data, dict):
                    errors.append(
                        f"core.json: top-level value must be an object, got {type(data).__name__}"
                        f" — {CORE_INTERVIEW_HINT}"
                    )
                    data = None

    # --- core.md exists and is non-empty ---
    if not ws.core_md_path.exists():
        errors.append(f"core.md: missing — render it from core.json with: {CORE_RENDER_FIX}")
    else:
        try:
            md_text = ws.core_md_path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"core.md: cannot read ({exc})")
        except UnicodeDecodeError as exc:
            errors.append(f"core.md: not valid UTF-8 ({exc}) — rewrite it as UTF-8 markdown")
        if md_text is not None and not md_text.strip():
            errors.append(f"core.md: file is empty — render it from core.json with: {CORE_RENDER_FIX}")
            md_text = None

    # --- core.json fields ---
    if data is not None:
        validate_core_data(data, errors)

    # --- R3 drift check: exact equality with the deterministic render ---
    if data is not None and not errors and md_text is not None:
        if md_text != render_core_md(data):
            errors.append(
                "core.md: differs from the deterministic render of core.json — "
                f"do not edit core.md by hand; fix with: {CORE_RENDER_FIX}"
            )

    return (not errors, errors)


# --------------------------------------------------------------------------- #
# Worker guard
# --------------------------------------------------------------------------- #

def check_worker_guard():
    if os.environ.get("PRUMO_MODE") == "worker":
        sys.stderr.write(
            "error: PRUMO_MODE=worker refuses this command (anti-recursion guard).\n"
        )
        sys.exit(EXIT_WORKER)


# --------------------------------------------------------------------------- #
# Optional headless worker runner
#
# OFF BY DEFAULT. `worker_runner` is "subagent" unless the human sets it to a
# command template containing {prompt_file}; only then does `next` offer
# `run-worker` instead of a sub-session dispatch.
# --------------------------------------------------------------------------- #

# Stages where a worker is dispatched (the stages `run-worker` may serve).
WORKER_STAGES = {"SPEC", "BUILD", "REVIEW"}

WORKER_RUNNER_SUBAGENT = "subagent"
WORKER_RUNNER_PLACEHOLDER = "{prompt_file}"


def worker_runner_template(cfg):
    """The configured worker_runner command template, or "" for none.

    "subagent" (and absent/blank) mean no headless runner: the orchestrator
    dispatches a sub-session exactly as it always has.
    """
    runner = cfg.get("worker_runner", WORKER_RUNNER_SUBAGENT)
    if not isinstance(runner, str):
        return ""
    runner = runner.strip()
    if not runner or runner == WORKER_RUNNER_SUBAGENT:
        return ""
    return runner


def worker_runner_configured(cfg):
    return bool(worker_runner_template(cfg))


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
# Stage baselines (A1)
# --------------------------------------------------------------------------- #

STAGE_OUTPUTS = {
    "SPEC": ["01_spec.md"],
    "BUILD": ["bolts/bolt_XX.md"],
    "REVIEW": ["03_review.md"],
}


def enter_stage(ws, state, stage):
    """Transition into a worker stage: set stage, awaiting_human=False, and
    record the baseline sha256 (or "") for each of the stage's outputs."""
    state["stage"] = stage
    state["awaiting_human"] = False
    bolt = state["bolt"]
    baseline = {}
    for rel in STAGE_OUTPUTS.get(stage, []):
        rel_path = rel.replace("XX", f"{bolt:02d}")
        p = ws.artifacts_dir / rel_path
        if p.exists():
            baseline[rel_path] = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            baseline[rel_path] = ""
    state["baseline"] = baseline


def check_baseline_changed(ws, state, stage):
    """A1: at least ONE of the stage's outputs must differ from its baseline.
    A baseline value of "" counts as changed if the file now exists.
    Returns (ok, [unchanged_rels])."""
    bolt = state["bolt"]
    baseline = state.get("baseline", {})
    unchanged = []
    any_changed = False
    for rel in STAGE_OUTPUTS.get(stage, []):
        rel_path = rel.replace("XX", f"{bolt:02d}")
        p = ws.artifacts_dir / rel_path
        base = baseline.get(rel_path, "")
        if p.exists():
            cur = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            cur = ""
        if base == "":
            # "" counts as changed if the file now exists
            if p.exists():
                any_changed = True
            else:
                unchanged.append(rel_path)
        else:
            if cur == base:
                unchanged.append(rel_path)
            else:
                any_changed = True
    return any_changed, unchanged


# --------------------------------------------------------------------------- #
# Physical blind review (sealing)
#
# Blind review used to be instruction-only: the reviewer prompt said "Inspect
# ONLY the diff and 01_spec.md", and nothing on disk stopped the gate evidence
# or the builder's own bolt report from leaking into the review. On a passing
# GATE the machine now moves both files into .prumo/.sealed/ (blocked in every
# mode by the devin_guard hook) and records each move in state["sealed_files"],
# so the reviewer physically cannot read them. Every path that leaves REVIEW
# restores them byte-for-byte at their original location.
# --------------------------------------------------------------------------- #

def _rel_to_root(ws, path):
    """Repo-relative POSIX path for `path` (falls back to an absolute string)."""
    try:
        return Path(path).resolve().relative_to(ws.repo_root).as_posix()
    except (ValueError, OSError):
        return str(path)


def _resolve_rel(ws, rel):
    """Inverse of _rel_to_root: repo-relative (or absolute) string -> Path."""
    p = Path(rel)
    return p if p.is_absolute() else ws.repo_root / p


def review_seal_targets(ws, bolt):
    """The files sealed for blind review, as (original_path, sealed_name)."""
    return [
        (ws.artifact("02_evidence.md"), "02_evidence.md"),
        (ws.bolt_path(bolt), f"bolt_{bolt:02d}.md"),
    ]


def seal_review_inputs(ws, state):
    """Move the gate evidence and the bolt report into .prumo/.sealed/.

    Policy — all-or-nothing: the state machine moves to REVIEW only if every
    file that exists was sealed. A missing file is simply not sealed (and not
    recorded), but any move that fails raises OSError *after* rolling back the
    files already moved, so the caller can fail the gate loudly instead of
    leaving a half-sealed REVIEW that silently breaks the guarantee.

    Returns the number of files sealed.
    """
    pending = [(src, name) for src, name in review_seal_targets(ws, state["bolt"])
               if src.exists()]
    if not pending:
        state["sealed_files"] = []
        return 0
    if ws.sealed_dir.exists() and not ws.sealed_dir.is_dir():
        raise OSError(f"{_rel_to_root(ws, ws.sealed_dir)} exists and is not a directory")
    ws.sealed_dir.mkdir(parents=True, exist_ok=True)
    moved = []
    entries = []
    try:
        for src, name in pending:
            dest = ws.sealed_dir / name
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            shutil.move(str(src), str(dest))
            moved.append((src, dest))
            entries.append({
                "path": _rel_to_root(ws, src),
                "sealed": _rel_to_root(ws, dest),
                "sha256": digest,
            })
    except OSError:
        for src, dest in moved:
            try:
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dest), str(src))
            except OSError:
                pass
        state["sealed_files"] = []
        raise
    state["sealed_files"] = entries
    return len(entries)


def unseal_review_inputs(ws, state):
    """Restore every sealed file to its original path and clear the record.

    Total and idempotent: no sealed files is a no-op, and a file already back
    in place (a previous partial restore) is not moved again. A restore that
    fails leaves its entry in state["sealed_files"] so a later command retries
    it, warns on stderr, and never deletes the sealed copy — an unrestored
    sealed file is the only copy there is.

    Returns (restored_count, remaining_count).
    """
    entries = state.get("sealed_files") or []
    if not entries:
        if ws.sealed_dir.is_dir():
            try:
                next(ws.sealed_dir.iterdir())
            except StopIteration:
                try:
                    ws.sealed_dir.rmdir()
                except OSError:
                    pass
            except OSError:
                pass
        return 0, 0
    restored = 0
    remaining = []
    for entry in entries:
        original = _resolve_rel(ws, entry.get("path", ""))
        sealed = _resolve_rel(ws, entry.get("sealed", ""))
        try:
            if sealed.exists():
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(sealed), str(original))
                restored += 1
            elif not original.exists():
                # Neither copy is present: nothing to restore and nothing to
                # delete. Drop the stale entry rather than wedge the machine.
                warn(f"sealed file vanished before it could be restored: {entry.get('path')}")
                continue
            expected = entry.get("sha256", "")
            if expected and original.exists():
                actual = hashlib.sha256(original.read_bytes()).hexdigest()
                if actual != expected:
                    warn(f"restored {entry.get('path')} but its sha256 changed "
                         f"(sealed {expected[:12]}, now {actual[:12]})")
        except OSError as exc:
            warn(f"could not restore sealed file {entry.get('path')}: {exc}")
            remaining.append(entry)
    state["sealed_files"] = remaining
    if not remaining:
        try:
            ws.sealed_dir.rmdir()
        except OSError:
            pass  # not empty (unknown files) or already gone: leave it alone
    return restored, len(remaining)


def unseal_on_exit(ws, state):
    """Unseal before a transition that leaves REVIEW. Never raises.

    A restore problem must not block the human's decision (a review that came
    back BLOCKED has to reach BUILD); it is reported on stderr and the entry
    stays recorded for the next command to retry.
    """
    try:
        unseal_review_inputs(ws, state)
    except Exception as exc:  # defensive: an exit path must never traceback here
        warn(f"could not unseal review files: {exc}")


# --------------------------------------------------------------------------- #
# Approvals (B8)
# --------------------------------------------------------------------------- #

AI_APPROVER_RE = re.compile(
    r"(?i)(chatgpt|openai|anthropic|\b(devin|claude|gpt|codex|gemini|copilot|cursor|ai|agent|bot|assistant|llm|model|orchestrator|worker)\b)"
)

# SIGNOFF_FIELDS: every (artifact_template_name, section_or_None, label) the
# code writes via set_field for an approval. A unit test asserts each exists in
# templates/artifacts.
SIGNOFF_FIELDS = [
    ("00_seed.md", None, "Approved By"),
    ("01_spec.md", "6", "Approved By"),
    ("bolt_template.md", "6", "Approved By"),
]


def validate_approver(name, cfg):
    """Return (ok, msg)."""
    if not name or not name.strip():
        return False, "approver name is empty"
    name_stripped = name.strip()
    if AI_APPROVER_RE.search(name_stripped):
        return False, f"approver name looks like an AI: '{name_stripped}'"
    approvers = cfg.get("approvers", [])
    if approvers:
        norm = [a.strip().lower() for a in approvers]
        if name_stripped.lower() not in norm:
            return False, f"approver '{name_stripped}' is not in the approvers allowlist"
    return True, ""


def resolve_approver(args, cfg):
    """Resolve the approver name from --approved-by or PRUMO_APPROVER.
    Returns (name_or_None, cfg). Caller validates."""
    name = getattr(args, "approved_by", None) or os.environ.get("PRUMO_APPROVER", "")
    return name


def require_approver(ws, args, cfg):
    """Validate the approver right after the worker guard and stage check.
    Exits 5 on rejection. Returns the approved name."""
    name = resolve_approver(args, cfg)
    ok, msg = validate_approver(name, cfg)
    if not ok:
        die(f"approval rejected: {msg}", EXIT_APPROVAL)
    return name


# --------------------------------------------------------------------------- #
# Worker prompt builders
# --------------------------------------------------------------------------- #

def worker_constraints_block(cfg):
    lines = ["", "Worker Constraints (from .prumo/config.json):"]
    for c in cfg.get("worker_constraints", []):
        lines.append(f"- {c}")
    return "\n".join(lines)


NORTH_STAR_HEADER = "## Project North Star (read this before anything else)"


def _north_star_seed_text(ws):
    """The current loop's 00_seed.md text, or "" when it cannot be read."""
    try:
        p = ws.artifact("00_seed.md")
        if not p.exists():
            return ""
        return p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _seed_scalar(text, section, label):
    """read_field, except a parenthetical-only hint counts as empty."""
    val = read_field(text, section, label)
    if re.fullmatch(r"\([^)]*\)", val.strip()):
        return ""
    return val.strip()


def build_north_star_block(ws):
    """The project core, injected into every worker prompt.

    Deterministic: the same core.json + 00_seed.md always render the same
    string. Returns "" when the core is missing or invalid (R4: a workspace
    installed mid-loop has no core and must not get a half-block) and never
    raises — an unforeseen shape degrades to "" rather than breaking `next`.

    The block is injected context, not a file-access grant: it widens no
    stage's allowed inputs.
    """
    try:
        ok, _errors = validate_core(ws)
        if not ok:
            return ""
        data = json.loads(ws.core_json_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return ""

        lines = [
            NORTH_STAR_HEADER,
            "",
            f"**What we are building:** {data['about'].strip()}",
            f"**Problem it solves:** {data['solves'].strip()}",
            f"**The innermost core (what survives every cut):** "
            f"{data['innermost_core'].strip()}",
            "",
            "**References and why they matter:**",
        ]
        for entry in data["inspirations"]:
            lines.append(f"- **{entry['name'].strip()}** — {entry['why'].strip()}")
            lines.append(
                f"  Take: {entry['take'].strip()} | Leave: {entry['leave'].strip()}"
            )
        lines.append("")
        lines.append("**What we refuse to become:**")
        for entry in data["anti_inspirations"]:
            lines.append(
                f"- {entry['refuses'].strip()} — because {entry['because'].strip()}"
            )

        # Seed fields are optional: an absent seed or an empty field omits
        # its line rather than printing an empty label.
        seed_text = _north_star_seed_text(ws)
        loop_goal = _seed_scalar(seed_text, "2", "Core Problem / Goal") if seed_text else ""
        loop_serves = (
            _seed_scalar(seed_text, "1", "How this loop serves the core")
            if seed_text else ""
        )
        loop_outcome = _seed_scalar(seed_text, "7", "Observable Outcome") if seed_text else ""
        seed_lines = []
        if loop_goal:
            seed_lines.append(f"**This loop's goal:** {loop_goal}")
        if loop_serves:
            seed_lines.append(f"**How this loop serves the core:** {loop_serves}")
        if loop_outcome:
            seed_lines.append(f"**Expected observable outcome:** {loop_outcome}")

        ref_lines = []
        if seed_text:
            for ref in _seed_references(seed_text):
                if not ref["rationale"]:
                    continue
                if ref["none_escape"]:
                    ref_lines.append(f"- None — {ref['rationale']}")
                else:
                    ref_lines.append(f"- {ref['target']} — {ref['rationale']}")
        if ref_lines:
            seed_lines.append("**Loop references and why:**")
            seed_lines.extend(ref_lines)
        if seed_lines:
            lines.append("")
            lines.extend(seed_lines)
        return "\n".join(lines)
    except Exception:
        # R4: never break next/dispatch_prompt over the core.
        return ""



def dispatch_prompt(stage, state, cfg, ws):
    """The verbatim worker brief for one of the three v2 worker roles."""
    loop = state["loop"]
    bolt = state["bolt"]
    loop_s = f"loop_{loop:02d}"
    bolt_s = f"bolt_{bolt:02d}"
    parts = [f"DISPATCH_WORKER [{stage}]", ""]
    north_star = build_north_star_block(ws)
    if north_star:
        parts += [north_star, ""]
    if stage == "SPEC":
        parts += [
            "Role: specifier",
            f"Loop: {loop_s}",
            "Allowed inputs: .prumo/artifacts/00_seed.md + the existing repository + "
            "external references explicitly named in the seed",
            "Required outputs: .prumo/artifacts/01_spec.md",
            "Write the single frozen-candidate build contract using the canonical seven sections. "
            "Inspect the repository before filling Repo Baseline; replace every template placeholder "
            "with concrete content or an explicit 'None — <reason>'.",
            "Worker laws: zero recursion; never spawn sub-agents; never run prumo.py next/advance; "
            "do not mark the spec approved or frozen.",
        ]
    elif stage == "BUILD":
        parts += [
            "Role: builder",
            f"Loop: {loop_s} | Bolt: {bolt_s} | Attempt: {state['retries'] + 1}",
            "Allowed inputs: .prumo/artifacts/01_spec.md + last_error.txt (if present) + "
            "human_feedback.md (if present)",
            "Required outputs: production code + tests + .prumo/artifacts/bolts/bolt_XX.md",
            f"Copy .prumo/templates/bolt_template.md to .prumo/artifacts/bolts/bolt_{bolt:02d}.md and fill it in.",
            "Worker laws: keep this Bolt within the files listed in 01_spec.md Section 4; "
            "never modify 01_spec.md or any frozen artifact.",
        ]
        le = ws.artifact("last_error.txt")
        if le.exists():
            parts.append("")
            parts.append("Last error / reviewer findings (fix on this pass):")
            parts.append(le.read_text(encoding="utf-8"))
        fb = ws.artifact("human_feedback.md")
        if fb.exists():
            parts.append("")
            parts.append("Human feedback (steer):")
            parts.append(fb.read_text(encoding="utf-8"))
    elif stage == "REVIEW":
        bolt_base = state.get("bolt_base", "")
        diff_cmd = f"git diff {bolt_base}" if bolt_base else "git diff"
        parts += [
            "Role: reviewer",
            f"Loop: {loop_s} | Bolt: {bolt_s}",
            f"Inspect ONLY: {diff_cmd} (committed + uncommitted changes since this bolt started), "
            "git ls-files --others --exclude-standard, and .prumo/artifacts/01_spec.md",
            "Required outputs: .prumo/artifacts/03_review.md",
            "Worker laws: do not read build logs, gate evidence, the bolt report, commit messages, "
            "or prior session history; audit the diff strictly against 01_spec.md.",
            "Line 1 of 03_review.md MUST be 'STATUS: APPROVED' or 'STATUS: BLOCKED'.",
            "Note: 02_evidence.md and bolts/bolt_XX.md are sealed in .prumo/.sealed/ for this "
            "review and are restored automatically afterwards; their absence is expected.",
        ]
    else:
        raise ValueError(f"no worker prompt exists for stage {stage}")

    if stage == "SPEC":
        fb = ws.artifact("human_feedback.md")
        if fb.exists():
            parts.append("")
            parts.append("Human feedback (rework):")
            parts.append(fb.read_text(encoding="utf-8"))
    parts.append(worker_constraints_block(cfg))
    if stage == "SPEC":
        sg = ws.templates_dir / "style_guide.md"
        if sg.exists():
            parts.append(
                "\n\nWriting style: follow .prumo/templates/style_guide.md "
                "(read it before writing; it is short)."
            )
    return "\n".join(parts)


def cmd_init(ws, args):
    """Create whatever is missing. Never overwrite anything."""
    check_worker_guard()
    ws.workspace.mkdir(parents=True, exist_ok=True)
    ws.artifacts_dir.mkdir(parents=True, exist_ok=True)
    ws.bolts_dir.mkdir(parents=True, exist_ok=True)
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

    audit(ws, "INIT")
    print(f"Initialized Prumo workspace at {ws.workspace}")


def cmd_status(ws, args):
    # status is allowed even in worker mode (read-only)
    state = load_state(ws)
    cfg = load_config(ws)
    short_hash = state.get("spec_hash", "")[:12] or "none"
    pending = _one_line_directive(ws, state, cfg)
    stage = state["stage"]
    path = " -> ".join(
        f"[{stage_label(s)}]" if s == stage else stage_label(s) for s in STAGE_ORDER
    )
    planned = frozen_planned_bolt_count(ws, state)
    bolt_display = (f"{state['bolt']:02d} of {planned:02d}" if planned
                    else f"{state['bolt']:02d}")
    rows = [
        ("Run", f"{state['loop']:02d}"),
        ("Stage", f"{stage_label(stage)} ({stage})" if stage_label(stage) != stage else stage),
        ("Path", path),
        ("Build pass", bolt_display),
        ("Attempt", f"{state['retries'] + 1} of {cfg.get('max_retries', 0) + 1}"),
        ("Breaker", "TRIPPED" if state["circuit_broken"] else "ok"),
        ("Spec hash", short_hash),
        ("Pending", pending),
        ("Track live", f"{py_launcher()} .prumo/prumo.py dashboard"),
    ]
    width = max(len(k) for k, _v in rows) + 1
    for key, value in rows:
        print(f"{(key + ':'):<{width}} {value}")


def _suggest_gates(root):
    """Detect the repo's stack and return ([(name, cmd)], stack_label).

    Read-only and best-effort: a stack that cannot be detected returns blank
    commands, and a blank gate is "not configured" (exit 4), never a pass.
    """
    pkg = root / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            scripts = data.get("scripts") if isinstance(data, dict) else {}
            scripts = scripts if isinstance(scripts, dict) else {}
        except (OSError, json.JSONDecodeError):
            scripts = {}
        return [
            ("Lint", "npm run lint" if "lint" in scripts else ""),
            ("Tests", "npm test" if "test" in scripts else ""),
            ("Build", "npm run build" if "build" in scripts else ""),
        ], "Node (package.json)"
    if (root / "go.mod").exists():
        return [
            ("Lint", "go vet ./..."),
            ("Tests", "go test ./..."),
            ("Build", "go build ./..."),
        ], "Go (go.mod)"
    if (root / "Cargo.toml").exists():
        return [
            ("Lint", "cargo clippy -- -D warnings"),
            ("Tests", "cargo test"),
            ("Build", "cargo build"),
        ], "Rust (Cargo.toml)"
    pyproject = root / "pyproject.toml"
    py_files = [root / n for n in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")]
    if any(p.exists() for p in py_files) or (root / "tests").is_dir():
        try:
            text = pyproject.read_text(encoding="utf-8") if pyproject.exists() else ""
        except OSError:
            text = ""
        lint = "ruff check ." if "ruff" in text else "{python} -m compileall -q ."
        if "pytest" in text:
            tests = "{python} -m pytest -q"
        elif (root / "tests").is_dir():
            tests = "{python} -m unittest discover -s tests"
        else:
            tests = ""
        return [("Lint", lint), ("Tests", tests), ("Build", "{python} -m compileall -q .")], "Python"
    makefile = root / "Makefile"
    if makefile.exists():
        try:
            text = makefile.read_text(encoding="utf-8")
        except OSError:
            text = ""

        def target(name):
            return f"make {name}" if re.search(rf"^{name}\s*:", text, re.M) else ""

        return [
            ("Lint", target("lint")),
            ("Tests", target("test") or target("tests")),
            ("Build", target("build")),
        ], "Make (Makefile)"
    return [("Lint", ""), ("Tests", ""), ("Build", "")], "no known stack"


def cmd_gates(ws, args):
    # read-only, like status and doctor: allowed in worker mode
    suggestions, stack = _suggest_gates(ws.repo_root)
    print(f"Suggested gates for {stack}:")
    for name, cmd in suggestions:
        print(f'  {{"name": "{name}", "cmd": "{cmd}"}}')
    print("")
    print('Paste into .prumo/config.json under "gates". Nothing was written.')
    print('A blank cmd is "not configured": gate exits 4 and no retry is consumed.')


def cmd_doctor(ws, args):
    # doctor is allowed in worker mode (read-only)
    fails = []
    warns = []
    repo_root = ws.repo_root

    def line(status, check, detail):
        print(f"{status}  {check}: {detail}")

    # 1. Python >= 3.10
    if sys.version_info >= (3, 10):
        line("PASS", "python", f"{sys.version.split()[0]} >= 3.10")
    else:
        line("FAIL", "python", f"{sys.version.split()[0]} < 3.10")
        fails.append("python")

    # 2. state.json loads
    try:
        state = load_state(ws)
        line("PASS", "state", "state.json loads")
    except Exception as e:
        line("FAIL", "state", f"cannot load state.json: {e}")
        fails.append("state")
        state = None

    # 3. config valid
    try:
        cfg = load_config(ws)
        try:
            validate_config(cfg)
            line("PASS", "config", "config.json valid")
        except SystemExit as e:
            line("FAIL", "config", f"invalid: validate_config exited (code {e.code})")
            fails.append("config")
    except Exception as e:
        line("FAIL", "config", f"cannot load config.json: {e}")
        fails.append("config")
        cfg = None

    # 4. Gates configured
    if cfg is not None:
        blank = _unconfigured_gates(cfg)
        if not cfg.get("gates"):
            line("FAIL", "gates", "gates list is empty")
            fails.append("gates")
        elif blank:
            named = ", ".join(f"'{n}'" for n in blank)
            line("FAIL", "gates", f"gates {named} have no command")
            fails.append("gates")
        else:
            line("PASS", "gates", "all gates configured")

    # 4b. Plugins configured
    if cfg is not None:
        blank = _unconfigured_plugins(cfg)
        enabled = [p["name"] for p in cfg.get("plugins", []) if p.get("enabled")]
        if blank:
            named = ", ".join(f"'{n}'" for n in blank)
            line("FAIL", "plugins", f"plugins {named} have no command")
            fails.append("plugins")
        elif enabled:
            line("PASS", "plugins", "all enabled plugins configured")
        else:
            line("PASS", "plugins", "no plugins enabled")

    # 5. scope_check: git repo with a commit
    if cfg is not None and cfg.get("scope_check", False):
        head = _git_head(ws)
        if head:
            line("PASS", "scope_check", f"git repo with commit {head[:8]}")
        else:
            line("FAIL", "scope_check", "no git repo / no commit")
            fails.append("scope_check")

    # 6. templates present
    tpl_dir = ws.templates_dir if hasattr(ws, "templates_dir") else (ws.workspace / "templates")
    artifacts_dir = tpl_dir / "artifacts"
    required_artifacts = list(ARTIFACT_FILES)
    missing_artifacts = [a for a in required_artifacts if not (artifacts_dir / a).exists()]
    if missing_artifacts:
        line("FAIL", "templates", f"missing: {', '.join(missing_artifacts)}")
        fails.append("templates")
    else:
        line("PASS", "templates", "all artifact templates present")
    if not (tpl_dir / "bolt_template.md").exists():
        line("FAIL", "templates", "missing bolt_template.md")
        fails.append("templates")
    else:
        line("PASS", "templates", "bolt_template.md present")
    if not (tpl_dir / "style_guide.md").exists():
        line("WARN", "style_guide", "style_guide.md missing")
        warns.append("style_guide")
    else:
        line("PASS", "style_guide", "style_guide.md present")

    # 7. AGENTS.md contains the Prumo markers
    agents_path = repo_root / "AGENTS.md"
    if agents_path.exists():
        agents_text = agents_path.read_text(encoding="utf-8")
        if "<!-- PRUMO:BEGIN -->" in agents_text and "<!-- PRUMO:END -->" in agents_text:
            line("PASS", "agents", "AGENTS.md contains Prumo markers")
        else:
            line("WARN", "agents", "AGENTS.md missing PRUMO:BEGIN/END markers")
            warns.append("agents")
    else:
        line("WARN", "agents", "AGENTS.md not found")
        warns.append("agents")

    # 8. audit chain
    if ws.audit_path.exists():
        if ws.audit_path.stat().st_size == 0:
            if state is not None and state.get("state_version", 1) > 1:
                line("FAIL", "audit", "audit log is empty although state has advanced")
                fails.append("audit")
            else:
                line("WARN", "audit", "audit log is empty")
                warns.append("audit")
        else:
            st, det = verify_audit(ws.audit_path)
            line(st, "audit", det or "chain ok")
            if st == "FAIL":
                fails.append("audit")
            elif st == "WARN":
                warns.append("audit")
    else:
        if state is not None and state.get("state_version", 1) > 1:
            line("FAIL", "audit", "audit log is missing although state has advanced")
            fails.append("audit")
        else:
            line("PASS", "audit", "no audit log yet")

    # 9. spec_hash matches digest while a contract is live; terminal DONE has
    # none because close-loop deliberately clears the frozen-contract state.
    if state is not None and state.get("spec_hash"):
        spec_path = ws.artifact("01_spec.md")
        if spec_path.exists():
            actual = spec_digest(spec_path)
            if actual == state["spec_hash"]:
                line("PASS", "spec_hash", "digest matches state")
            else:
                line("FAIL", "spec_hash", f"digest mismatch: state={state['spec_hash'][:12]} actual={actual[:12]}")
                fails.append("spec_hash")
        else:
            line("FAIL", "spec_hash", "01_spec.md not found")
            fails.append("spec_hash")
    elif state is not None and state.get("stage") == "DONE":
        line("PASS", "spec_hash", "cleared for terminal DONE")

    # 10. approvers are non-AI-looking
    if cfg is not None:
        approvers = cfg.get("approvers", [])
        if not approvers:
            line("PASS", "approvers", "no allowlist (any non-AI name accepted)")
        else:
            bad = []
            for name in approvers:
                ok_n, _ = validate_approver(name, cfg)
                if not ok_n:
                    bad.append(name)
            if bad:
                line("FAIL", "approvers", f"AI-looking names in allowlist: {', '.join(bad)}")
                fails.append("approvers")
            else:
                line("PASS", "approvers", f"{len(approvers)} approver(s), all non-AI")

    # 11. project core (R3): complete, and core.md matches the render
    try:
        have_core = ws.core_md_path.exists() or ws.core_json_path.exists()
        core_ok, core_errors = validate_core(ws)
        if not have_core:
            line("WARN", "core", "not defined yet — run the core interview (python .prumo/prumo.py next)")
            warns.append("core")
        elif core_ok:
            line("PASS", "core", "valid — core.json complete, core.md matches the render")
        else:
            line(
                "FAIL",
                "core",
                f"{len(core_errors)} problem(s): {core_errors[0]}",
            )
            fails.append("core")
    except Exception as exc:
        line("FAIL", "core", f"could not be checked: {exc}")
        fails.append("core")

    # 12. blind-review sealing (Session 10)
    # Sealed files are a legitimate state, never a failure: during REVIEW the
    # gate evidence and the bolt report are *supposed* to be hidden. What is
    # wrong is a record that outlived its review (files still hidden outside
    # REVIEW) or a sealed copy that went missing — both are reported, neither
    # is fatal to the check itself.
    if state is not None:
        sealed = state.get("sealed_files") or []
        in_review = state.get("stage") == "REVIEW"
        if not sealed and not ws.sealed_dir.is_dir():
            line("PASS", "seal", "no files sealed")
        elif in_review:
            missing = [
                e.get("path") for e in sealed
                if not _resolve_rel(ws, e.get("sealed", "")).exists()
            ]
            if missing:
                line("WARN", "seal", f"sealed copy missing for: {', '.join(missing)}")
                warns.append("seal")
            else:
                line(
                    "PASS", "seal",
                    f"{len(sealed)} file(s) sealed for blind review "
                    "(restored when REVIEW ends)",
                )
        else:
            line(
                "WARN", "seal",
                f"{len(sealed)} file(s) still sealed in stage {state.get('stage')} — "
                "the next command that leaves the review restores them",
            )
            warns.append("seal")

    # 13. the checkpoint question is a real gate
    # A question with only one answer is already responded, so a question
    # that is not a real fork is a bug in the state machine, not a
    # checkpoint. Surfaced here, never a silent fallback recommendation.
    if state is not None and state.get("stage") in WAIT_HUMAN_STAGES and cfg is not None:
        try:
            core_ok, _core_errors = validate_core(ws)
            q, _artifacts = compute_question(ws, state, cfg)
            violations = _check_question_gate(q, purpose_required=core_ok)
            if violations:
                line("FAIL", "question",
                     f"not a real gate at {state['stage']}: " + "; ".join(violations))
                fails.append("question")
            else:
                kind = ("a defect report with one remedy" if q.get("defect")
                        else f"a real fork ({len(q.get('options') or [])} options)")
                line("PASS", "question", f"{kind} at {state['stage']}")
        except Exception as exc:
            line("FAIL", "question", f"could not be checked: {exc}")
            fails.append("question")

    if fails:
        sys.exit(EXIT_FAIL)


def _core_questions():
    """The questions the human answers in core.json, one line each."""
    return [
        ("project", "what is this project called?"),
        ("about", "what is this project — identity, not a feature list?"),
        ("solves", "what pain justifies this project, and for whom?"),
        ("innermost_core", "what survives every cut of the stripping test?"),
        ("inspirations[0]",
         "name / what / why / take / leave — one reference that inspires it, with the why"),
        ("anti_inspirations[0]",
         "refuses / because — what it refuses to become, and why"),
    ]


def cmd_core(ws, args):
    """Validate the project core, or stamp core.json and render core.md from it."""
    if getattr(args, "init", False):
        # --init writes the human-owned core file: refused in worker mode.
        check_worker_guard()
        if ws.core_json_path.exists():
            die(
                "core --init: .prumo/core.json already exists — edit it, or run "
                "core --render-md when it is complete.",
                EXIT_FAIL,
            )
        template = ws.templates_dir / "core.json"
        if not template.exists():
            die(
                "core --init: .prumo/templates/core.json is missing — reinstall the tooling.",
                EXIT_FAIL,
            )
        shutil.copyfile(str(template), str(ws.core_json_path))
        audit(ws, "CORE_INIT")
        print("core: created .prumo/core.json from the template. Answer these, then render:")
        for key, question in _core_questions():
            print(f"  {key:<20} {question}")
        print("  written_at, approved_by, last_revised are stamped by the render command.")
        print(f'Then run: {py_launcher()} .prumo/prumo.py core --render-md --approved-by "<your name>"')
        return

    if getattr(args, "render_md", False):
        # --render-md writes the human-owned core files: refused in worker mode.
        check_worker_guard()
        # No fresh-poll requirement here on purpose: the core is the human's
        # file, not machine state. The stale-state rule exists so the machine
        # never acts on state the orchestrator has not seen; it must not gate
        # a human editing their own core before the first `next`.
        cfg = load_config(ws)
        approver = require_approver(ws, args, cfg)
        if not ws.core_json_path.exists():
            die(f"core: core.json is missing — {CORE_INTERVIEW_HINT}", EXIT_FAIL)
        try:
            json_text = ws.core_json_path.read_text(encoding="utf-8")
        except OSError as exc:
            die(f"core: cannot read core.json ({exc})", EXIT_FAIL)
        except UnicodeDecodeError as exc:
            die(f"core: core.json is not valid UTF-8 ({exc}) — rewrite it as UTF-8 JSON", EXIT_FAIL)
        if not json_text.strip():
            die(f"core: core.json is empty — {CORE_INTERVIEW_HINT}", EXIT_FAIL)
        try:
            data = json.loads(json_text)
        except json.JSONDecodeError as exc:
            die(
                f"core: core.json is invalid JSON ({exc.msg} at line {exc.lineno} column {exc.colno})"
                " — fix the syntax before rendering",
                EXIT_FAIL,
            )
        if not isinstance(data, dict):
            die(f"core: core.json top-level value must be an object, got {type(data).__name__}", EXIT_FAIL)

        # Stamp the approval metadata. written_at is filled only when empty or
        # an unresolved placeholder — an existing written_at is never overwritten.
        today = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
        data["approved_by"] = approver
        data["last_revised"] = today
        written_at = data.get("written_at")
        if written_at is None or (
            isinstance(written_at, str)
            and (not written_at.strip() or _core_placeholder(written_at))
        ):
            data["written_at"] = today

        # Validate the stamped data in memory (every field check except the
        # core.md drift check). Invalid -> print the errors, write nothing.
        errors = []
        validate_core_data(data, errors)
        if errors:
            for e in errors:
                sys.stderr.write(f"error: {e}\n")
            sys.exit(EXIT_FAIL)

        tmp = ws.core_json_path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, ws.core_json_path)
        tmp_md = ws.core_md_path.with_suffix(".md.tmp")
        with open(tmp_md, "w", encoding="utf-8") as fh:
            fh.write(render_core_md(data))
        os.replace(tmp_md, ws.core_md_path)
        audit(ws, "CORE_UPDATED", approved_by=approver)
        print(f"core: core.json stamped (approved_by={approver}, last_revised={today}); core.md rendered")
        # The core render is the last human decision before SEED, so chain the
        # directive — but only when asked for JSON: the text form of `core`
        # keeps its exact one-line output contract.
        if getattr(args, "json", False):
            emit_chained(ws, None, cfg, "core rendered")
        return

    # bare `core` / `core --check`: read-only, allowed in worker mode
    ok, errors = validate_core(ws)
    if ok:
        print("core: valid — core.json complete, core.md matches the deterministic render")
        return
    for e in errors:
        sys.stderr.write(f"error: {e}\n")
    sys.exit(EXIT_FAIL)


# --------------------------------------------------------------------------- #
# next --json: artifact parsing and question building
# --------------------------------------------------------------------------- #

def read_field(text, section, label):
    """Inverse of set_field: read `- **{label}:** value` in the given section scope.

    Returns the raw value with backticks and trailing <!-- --> comments stripped,
    or "" if not found."""
    lines = text.split("\n")
    if section is None:
        start, end = 0, len(lines)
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
            return ""
        end = len(lines)
        for idx in range(start, len(lines)):
            if lines[idx].startswith("## "):
                end = idx
                break
    target = f"- **{label}:**"
    for idx in range(start, end):
        ln = lines[idx]
        if ln.lstrip().startswith(target):
            val = ln.lstrip()[len(target):].strip()
            val = re.sub(r"\s*<!--.*?-->\s*$", "", val).strip()
            return val.strip("`").strip()
    return ""


def count_bolt_headings(text):
    """Count `### Bolt NN` headings in 01_spec.md §4."""
    body = _strip_html_comments(text)
    lines = body.split("\n")
    start, end = _find_section_lines(body, "## 4.")
    if start is None:
        return 0
    sec = lines[start:end if end is not None else len(lines)]
    return sum(1 for ln in sec if re.match(r"^###\s+`?Bolt\s+0*\d+", ln))


def planned_bolt_count(ws):
    """The number of planned bolt headings in the live frozen spec, or 0."""
    spec_path = ws.artifact("01_spec.md")
    try:
        text = spec_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return 0
    return count_bolt_headings(text)


def frozen_planned_bolt_count(ws, state):
    """Planned bolt count when a contract is frozen, else 0."""
    if not state.get("spec_hash"):
        return 0
    return planned_bolt_count(ws)


def _planned_contract_problem(ws, state):
    """Return (problem, planned_bolts) for the frozen bolt execution contract."""
    spec_path = ws.artifact("01_spec.md")
    if not spec_path.exists():
        return "01_spec.md not found, so the planned build contract cannot be verified", 0
    try:
        text = spec_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"01_spec.md cannot be read ({exc}), so the planned build contract cannot be verified", 0
    stored = state.get("spec_hash", "")
    if not stored:
        return "state.json has no frozen spec_hash, so the planned build contract cannot be verified", 0
    actual = spec_digest_text(text)
    if actual != stored:
        return (
            "01_spec.md digest mismatch "
            f"(state={stored[:12]}..., actual={actual[:12]}...); "
            "restore the frozen bytes or correct the contract through amend-spec",
            0,
        )
    planned = count_bolt_headings(text)
    if planned < 1:
        return "01_spec.md has no bolt headings in Section 4, so there is no planned build contract", 0
    return "", planned


def _require_planned_contract(ws, state, command):
    """Validate the frozen planned contract for a CHECK lifecycle command."""
    problem, planned = _planned_contract_problem(ws, state)
    if problem:
        die(f"{command}: {problem}", EXIT_FAIL)
    return planned


def _cmd_str(sub, extra=""):
    """Build a full command string with py_launcher and the {approver} placeholder."""
    base = f"{py_launcher()} .prumo/prumo.py {sub}"
    return base + extra


def _opt(label, recommended, description, command):
    return {"label": label, "recommended": bool(recommended),
            "description": description, "command": command}


def _section_first_line(text, section):
    """The first non-empty prose line of a `## N.` section, '' when absent.

    Used when a question needs to quote an artifact's own framing back to the
    human, so the question names the stake in the artifact's words, not the
    machine's.
    """
    lines = text.split("\n")
    prefix = f"## {section}."
    start = None
    for idx, ln in enumerate(lines):
        if ln.startswith(prefix):
            start = idx + 1
            break
    if start is None:
        return ""
    for ln in lines[start:]:
        s = ln.strip()
        if s.startswith("## "):
            break
        if not s or s.startswith("<!--"):
            continue
        return s
    return ""


def _question_purpose(ws, state):
    """The why under every human question: what this loop is for.

    Deterministic and best-effort, like the North Star block: a missing or
    unreadable core/seed degrades to "" (the question still prints), and a
    valid core always yields a non-empty purpose because innermost_core is
    required for validity. Workers get this context injected into every
    prompt; the human making the decision gets it in the question.
    """
    seed_text = _north_star_seed_text(ws)
    goal = _seed_scalar(seed_text, "2", "Core Problem / Goal") if seed_text else ""
    serves = _seed_scalar(seed_text, "1", "How this loop serves the core") if seed_text else ""
    core_line = ""
    try:
        if ws.core_json_path.exists():
            data = json.loads(ws.core_json_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                core_line = str(data.get("innermost_core", "")).strip()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        core_line = ""
    parts = []
    if goal:
        parts.append(f"run {state['loop']:02d} cuts toward: {goal}")
    if serves:
        parts.append(f"it serves the core: {serves}")
    elif core_line:
        parts.append(f"the core: {core_line}")
    return " — ".join(parts)


def _check_question_gate(q, purpose_required=False):
    """Violations that make a question not a real gate.

    The rule: a question with only one answer is already responded, so the
    machine never asks it. A question that is not a real fork — fewer than
    two options, no single recommendation, an option without substance,
    the same outcome twice — is a bug in the state machine, not a
    checkpoint. A defect report (q['defect']) is the honest exception: it
    carries exactly one remedy, because the answer is already responded.
    """
    if not q:
        return ["no question was built for this checkpoint"]
    violations = []
    if not (q.get("text") or "").strip():
        violations.append("empty question text")
    opts = q.get("options") or []
    rec = [o for o in opts if o.get("recommended")]
    if q.get("defect"):
        if len(opts) != 1:
            violations.append(
                f"a defect report must carry exactly one remedy, got {len(opts)}"
            )
        if len(rec) != 1:
            violations.append("the remedy must be the recommended option")
    else:
        if len(opts) < 2:
            violations.append(
                f"{len(opts)} option(s): a question with only one answer is "
                "already responded — collapse the checkpoint, do not ask it"
            )
        if len(opts) > 4:
            violations.append(
                f"{len(opts)} options: a human checkpoint may offer at most 4"
            )
        if len(rec) != 1:
            violations.append(f"{len(rec)} recommended options (expected exactly 1)")
    for o in opts:
        if not (o.get("description") or "").strip():
            violations.append(f"option '{o.get('label', '?')}' has no description")
        if q.get("defect") and not (o.get("command") or "").strip():
            violations.append(f"a defect remedy must carry a command: '{o.get('label', '?')}'")
    seen = {}
    for o in opts:
        key = (o.get("command") or "", (o.get("description") or "").strip())
        if key in seen:
            violations.append(
                f"options '{seen[key]}' and '{o.get('label', '?')}' are the same outcome twice"
            )
        else:
            seen[key] = o.get("label", "?")
    if purpose_required and not (q.get("purpose") or "").strip():
        violations.append("no purpose: the question does not say what it serves")
    return violations



def compute_question(ws, state, cfg):
    """Compute the WAIT_HUMAN question payload for a v2 checkpoint."""
    stage = state["stage"]
    artifacts = []

    def art(name):
        artifacts.append(f".prumo/artifacts/{name}")

    if stage == "SEED":
        try:
            core_ok, core_errors = validate_core(ws)
        except Exception as exc:
            core_ok = False
            core_errors = [
                f"core validation could not complete ({type(exc).__name__}: {exc}) — "
                "rewrite the core through the core interview"
            ]
        if not core_ok:
            artifacts.extend([".prumo/core.md", ".prumo/core.json"])
            opts = [
                _opt("Interview me for the core now", True,
                     "Phase A: define what the project is, what it solves, what survives "
                     "the stripping test, and which references guide it with the why.", None),
                _opt("Not yet", False, "Leave the project core undefined for now.", None),
            ]
            opts.sort(key=lambda o: not o["recommended"])
            return {
                "phase": "CORE_INTERVIEW",
                "missing_core_fields": core_errors,
                "text": "Define the project core first: what are you building, what does it solve, "
                        "what survives the stripping test, and which references guide it (with the why)?",
                "purpose": "the core is the innermost ring: every loop, worker and question serves it",
                "options": opts,
                "notes_flag": "",
            }, artifacts

        art("00_seed.md")
        missing = []
        path = ws.artifact("00_seed.md")
        if path.exists():
            missing = seed_missing_fields(path.read_text(encoding="utf-8"))
        ready = not missing
        goal = _seed_scalar(_north_star_seed_text(ws), "2", "Core Problem / Goal")
        text = (f"run {state['loop']:02d} exists to: {goal}. Is the seed ready to specify?"
                if goal else "Is 00_seed.md filled in and ready to specify?")
        opts = [
            _opt("00_seed.md is ready", ready, "Start the Spec stage.",
                 _cmd_str("seed --approved-by {approver}")),
            _opt("Not yet", not ready, "Keep filling in 00_seed.md.", None),
        ]
        opts.sort(key=lambda o: not o["recommended"])
        return {
            "phase": "SEED_INTERVIEW",
            "text": text,
            "purpose": _question_purpose(ws, state),
            "options": opts,
            "notes_flag": "",
            "missing_fields": missing,
        }, artifacts

    if stage == "SPEC_APPROVAL":
        art("01_spec.md")
        spec_path = ws.artifact("01_spec.md")
        objective = ""
        if spec_path.exists():
            objective = read_field(spec_path.read_text(encoding="utf-8"), "1", "Objective")
        text = (f"Approving freezes the build contract for: {objective}. Approve the spec?"
                if objective else "Approve the spec?")
        return {"text": text,
                "purpose": _question_purpose(ws, state),
                "options": [
                    _opt("Approve and freeze the spec", True, "Start the build (build pass 01).",
                         _cmd_str("approve-spec --approved-by {approver}")),
                    _opt("Send back for rework", False, "Return to the specifier with feedback.",
                         _cmd_str("rework --feedback \"{feedback}\" --approved-by {approver}")),
                ],
                "notes_flag": "--notes"}, artifacts

    if stage == "CHECK":
        art("01_spec.md")
        art("02_evidence.md")
        art("03_review.md")
        problem, planned = _planned_contract_problem(ws, state)
        if problem:
            return {
                "text": "The planned build contract cannot be verified: "
                        f"{problem}. Repair it before advancing or closing.",
                "purpose": _question_purpose(ws, state),
                "defect": problem,
                "options": [
                    _opt("Repair the frozen contract", True,
                         "Restore the frozen 01_spec.md bytes, or correct the contract "
                         "and re-freeze it with amend-spec.",
                         _cmd_str("amend-spec --reason \"{feedback}\" --approved-by {approver}")),
                ],
                "notes_flag": "--feedback",
            }, artifacts

        more = state["bolt"] < planned
        if more:
            remaining = planned - state["bolt"]
            text = (f"Build pass {state['bolt']:02d} passed gate and review; "
                    f"{remaining} planned build pass(es) remain. What next?")
            opts = [
                _opt("Next build pass", True, f"Move to planned build pass {state['bolt'] + 1:02d}.",
                     _cmd_str("next-bolt --approved-by {approver}")),
                _opt("Steer with feedback", False, "Send the same build pass back with steering notes.",
                     _cmd_str("steer --feedback \"{feedback}\" --approved-by {approver}")),
                _opt("Amend the spec", False,
                     "Correct the frozen contract before the next build pass commits to it.",
                     _cmd_str("amend-spec --reason \"{feedback}\" --approved-by {approver}")),
                _opt("Drop and start the next run", False,
                     "Archive this run as dropped and reseed the next loop; product files stay untouched unless --revert is explicitly added.",
                     _cmd_str("drop --next --reason \"{feedback}\" --approved-by {approver}")),
            ]
        else:
            text = (f"Build pass {state['bolt']:02d} passed gate and review; "
                    "the planned build contract is complete. Close the run?")
            opts = [
                _opt("Close and start the next run", True,
                     "Archive this run and reseed the next loop.",
                     _cmd_str("close-loop --next --approved-by {approver}")),
                _opt("Close and stop", False, "Archive this run and finish at DONE.",
                     _cmd_str("close-loop --approved-by {approver}")),
                _opt("Steer with feedback", False, "Send the same build pass back with steering notes.",
                     _cmd_str("steer --feedback \"{feedback}\" --approved-by {approver}")),
                _opt("Drop and start the next run", False,
                     "Archive this run as dropped and reseed the next loop; product files stay untouched unless --revert is explicitly added.",
                     _cmd_str("drop --next --reason \"{feedback}\" --approved-by {approver}")),
            ]
        opts.sort(key=lambda o: not o["recommended"])
        return {"text": text,
                "purpose": _question_purpose(ws, state),
                "options": opts,
                "notes_flag": "--feedback"}, artifacts

    if stage == "BUILD":
        art("01_spec.md")
        return {"text": f"Build pass {state['bolt']:02d} is being built. If the frozen contract itself "
                        "is wrong, amend it before the pass continues.",
                "purpose": _question_purpose(ws, state),
                "options": [
                    _opt("Amend the spec", False,
                         "Only when the build pass proved the contract wrong. Edit 01_spec.md first; "
                         "this re-freezes it, audits the reason, and sends the pass back to the builder.",
                         _cmd_str("amend-spec --reason \"{feedback}\" --approved-by {approver}")),
                ],
                "notes_flag": "--feedback"}, artifacts

    return None, artifacts


def _payload_context(ws, state, cfg):
    """The bearings an orchestrator needs before relaying a directive.

    Everything here is derived from state.json, config.json and the audit
    log — read-only, deterministic, never raising: a missing file simply
    yields empty values. This is what lets an agent give the human context
    without pasting artifact contents back at them.
    """
    stage = state.get("stage", "")
    try:
        stage_index = STAGE_ORDER.index(stage) + 1
    except ValueError:
        stage_index = 0
    events = []
    try:
        lines = ws.audit_path.read_text(encoding="utf-8").splitlines()
        events = [ln for ln in lines if ln.strip()][-5:]
    except (OSError, UnicodeDecodeError):
        events = []
    return {
        "loop": state.get("loop"),
        "stage": stage,
        "stage_index": stage_index,
        "stage_total": len(STAGE_ORDER),
        "bolt": state.get("bolt"),
        "planned_bolts": frozen_planned_bolt_count(ws, state),
        "retries": state.get("retries"),
        "max_retries": cfg.get("max_retries"),
        "circuit_broken": bool(state.get("circuit_broken")),
        "updated_at": state.get("updated_at", ""),
        "recent_events": events,
        # The bearings line exactly as text mode prints it, so an orchestrator
        # can relay human-readable context without re-composing it (or
        # re-inventing the display aliases) itself.
        "context_line": _context_line(state, cfg),
    }


def _breaker_question(ws, state):
    """The intervention question shown while the circuit breaker is tripped."""
    return {
        "text": "The circuit breaker tripped. How do you want to intervene?",
        "purpose": _question_purpose(ws, state),
        "options": [
            _opt("Steer with feedback", True, "Clear the breaker and send the build pass back.",
                 _cmd_str("steer --feedback \"{feedback}\" --approved-by {approver}")),
            _opt("Reset the breaker", False, "Reset the failure count and retry as-is.",
                 _cmd_str("reset-breaker --approved-by {approver}")),
        ],
        "notes_flag": "--feedback",
    }



def build_next_json(ws, state, cfg, text_msg):
    """Build the JSON payload for `next --json` mirroring cmd_next's branching."""
    stage = state["stage"]
    out = {"directive": "", "stage": stage, "loop": state["loop"],
           "bolt": state["bolt"], "message": text_msg,
           "context": _payload_context(ws, state, cfg),
           "dashboard": f"{py_launcher()} .prumo/prumo.py dashboard"}
    approvers = cfg.get("approvers", [])
    out["approver_hint"] = approvers[0] if len(approvers) == 1 else None

    if state.get("circuit_broken"):
        out["directive"] = "CIRCUIT_BREAKER"
        le = ws.artifact("last_error.txt")
        out["error_file"] = str(le.relative_to(ws.repo_root)) if le.exists() else None
        out["question"] = _breaker_question(ws, state)
        return out

    if stage in WAIT_HUMAN_STAGES:
        q, artifacts = compute_question(ws, state, cfg)
        out["directive"] = "WAIT_HUMAN"
        out["artifacts"] = artifacts
        out["question"] = q
        return out

    if stage == "GATE":
        blank_gates = _unconfigured_gates(cfg)
        blank_plugins = _unconfigured_plugins(cfg)
        if not cfg["gates"] or blank_gates or blank_plugins:
            out["directive"] = "WAIT_HUMAN"
            problems = []
            if not cfg["gates"]:
                problems.append("the gates list is empty")
            if blank_gates:
                problems.append("missing gate command(s): " + ", ".join(blank_gates))
            if blank_plugins:
                problems.append("missing enabled-plugin command(s): " + ", ".join(blank_plugins))
            out["question"] = {
                "text": "The deterministic gate cannot run until .prumo/config.json is configured: "
                        + "; ".join(problems) + ".",
                "purpose": "blank gates must never pass silently or consume a retry",
                "options": [
                    _opt("Configure the missing commands now", True,
                         "Edit .prumo/config.json with real lint/test/build commands, then run gate.", None),
                    _opt("Leave the run paused", False,
                         "Do nothing until the gate configuration is decided.", None),
                ],
                "notes_flag": "",
                "unconfigured_gates": blank_gates,
                "unconfigured_plugins": blank_plugins,
            }
            out["unconfigured_gates"] = blank_gates
            out["unconfigured_plugins"] = blank_plugins
            return out
        out["directive"] = "RUN_LOCAL"
        out["command"] = f"{py_launcher()} .prumo/prumo.py gate"
        return out

    if stage == "DONE":
        out["directive"] = "DONE"
        return out

    if stage in ROLE_OUTPUTS:
        role = ROLE_OUTPUTS[stage][0]
        if worker_runner_configured(cfg):
            out["directive"] = "RUN_LOCAL"
            out["command"] = f"{py_launcher()} .prumo/prumo.py run-worker"
            out["role"] = role
            out["subagent_profile"] = f"prumo-{role}"
            return out
        out["directive"] = "DISPATCH_WORKER"
        out["role"] = role
        out["subagent_profile"] = f"prumo-{role}"
        out["prompt"] = dispatch_prompt(stage, state, cfg, ws)
        if stage == "BUILD":
            q, artifacts = compute_question(ws, state, cfg)
            out["artifacts"] = artifacts
            opts = list((q or {}).get("options") or [])
            if opts:
                out["options"] = opts
        return out

    out["directive"] = "UNKNOWN"
    return out


WAIT_HUMAN_STAGES = {"SEED", "SPEC_APPROVAL", "CHECK"}


def _resolve_placeholders(cmd):
    """Fill the placeholders a human can fill from the shell, and mark the rest.

    `{approver}` resolves from PRUMO_APPROVER; everything else ({feedback},
    {tag}, {url}) is what the user is about to type, so it is shown as
    `<feedback>` rather than left as a brace the user must guess at.
    """
    if not cmd:
        return cmd
    name = os.environ.get("PRUMO_APPROVER", "").strip()
    cmd = cmd.replace("{approver}", f'"{name}"' if name else '"<your name>"')
    for key in ("feedback", "tag", "url"):
        cmd = cmd.replace("{" + key + "}", f"<{key}>")
    return cmd


def _format_question_text(q):
    """Render one WAIT_HUMAN question as the numbered text a human can act on."""
    lines = [f"{directive_display('WAIT_HUMAN')}: {q.get('text', '')}"]
    purpose = (q.get("purpose") or "").strip()
    if purpose:
        lines.append(f"  why: {purpose}")
    if q.get("defect"):
        lines.append("  This is not a choice: the only lawful path is below.")
    for i, opt in enumerate(q.get("options") or [], 1):
        label = opt.get("label", "")
        if opt.get("recommended"):
            label += " (recommended)"
        lines.append(f"  {i}. {label}")
        desc = opt.get("description") or ""
        if desc:
            lines.append(f"     {desc}")
        cmd = _resolve_placeholders(opt.get("command"))
        lines.append(f"     run: {cmd}" if cmd else "     no command: answer in conversation")
    missing = q.get("missing_fields") or []
    if missing:
        lines.append("  Still missing:")
        for entry in missing:
            lines.append(f"    - {entry}")
    lines.append("")
    lines.append(f"  watch it live: {py_launcher()} .prumo/prumo.py dashboard "
                 "(read-only page, with a glossary)")
    return "\n".join(lines)


def _human_brief(stage, state):
    """The 6 lines a hand-driving human needs before the worker brief.

    The worker brief forbids `next`/`advance` and names a role the human is
    not told to play. This block says the role, the file to write, and the
    command that returns them to the orchestrator.
    """
    role, outputs = ROLE_OUTPUTS[stage]
    outputs = (outputs
               .replace("loop_XX", f"loop_{state['loop']:02d}")
               .replace("bolt_XX", f"bolt_{state['bolt']:02d}"))
    return (
        f"{directive_display('DISPATCH_WORKER')} [{stage_label(stage)}] — you are the {role} for this step.\n"
        "\n"
        f"Write: {outputs}\n"
        f"Then run: {py_launcher()} .prumo/prumo.py advance\n"
        "\n"
        "You are driving Prumo by hand, so you play both roles: do the work as the\n"
        f"{role}, then return to the orchestrator to advance. The worker brief below is\n"
        "what a subagent would receive; its \"never run next/advance\" law binds the\n"
        "worker, not you."
    )


def _one_line_directive(ws, state, cfg):
    """A single line naming the next directive, for chained text and JSON `message`.

    This is the single source of truth for the text summary: `_next_text` uses
    the same branches, so a chained summary can never disagree with `next`.
    """
    stage = state["stage"]

    if state.get("circuit_broken"):
        le = ws.artifact("last_error.txt")
        target = str(le.relative_to(ws.repo_root)) if le.exists() else "last_error.txt"
        return f"{directive_display('CIRCUIT_BREAKER')} — see {target}"

    if stage == "DONE":
        return "Done — the run is complete and archived"

    if stage == "GATE":
        blank_gates = _unconfigured_gates(cfg)
        blank_plugins = _unconfigured_plugins(cfg)
        wh = directive_display("WAIT_HUMAN")
        if not cfg["gates"] or blank_gates or blank_plugins:
            if blank_gates:
                return (f"{wh} — Configure gates in .prumo/config.json "
                        f"(gate '{blank_gates[0]}' has no command)")
            if blank_plugins:
                return (f"{wh} — Configure plugins in .prumo/config.json "
                        f"(plugin '{blank_plugins[0]}' has no command)")
            return f"{wh} — Configure gates in .prumo/config.json (gates list is empty)"
        return f"{directive_display('RUN_LOCAL')}: {py_launcher()} .prumo/prumo.py gate"

    if stage in WAIT_HUMAN_STAGES:
        q, _artifacts = compute_question(ws, state, cfg)
        wh = directive_display("WAIT_HUMAN")
        if not q:
            return wh
        rec = next((o for o in q.get("options") or [] if o.get("recommended")), None)
        cmd = _resolve_placeholders((rec or {}).get("command"))
        text = q.get("text", "")
        return f"{wh} — {text} [recommended: {cmd}]" if cmd else f"{wh} — {text}"

    if stage in ROLE_OUTPUTS:
        if worker_runner_configured(cfg):
            return f"{directive_display('RUN_LOCAL')}: {py_launcher()} .prumo/prumo.py run-worker"
        return f"{directive_display('DISPATCH_WORKER')} [{stage_label(stage)}] — role {ROLE_OUTPUTS[stage][0]}"

    return stage


def _context_line(state, cfg):
    """One line of bearings above every WAIT_HUMAN question: where the human is."""
    stage = state.get("stage", "?")
    parts = [f"run {state.get('loop', 0):02d}"]
    if stage in STAGE_ORDER:
        parts.append(f"{stage_label(stage)} (stage {STAGE_ORDER.index(stage) + 1}/{len(STAGE_ORDER)})")
    else:
        parts.append(stage_label(stage))
    parts.append(f"build pass {state.get('bolt', 0):02d}")
    parts.append(attempt_str(state, cfg))
    if state.get("circuit_broken"):
        parts.append("breaker tripped")
    return " · ".join(parts)


def _next_text(ws, state, cfg):
    """The plain-text output of `next` (exactly what humans see)."""
    stage = state["stage"]

    if state.get("circuit_broken"):
        le = ws.artifact("last_error.txt")
        lines = [f"{directive_display('CIRCUIT_BREAKER')}: consecutive failure limit reached."]
        if le.exists():
            lines.append(f"See {le.relative_to(ws.repo_root)}.")
        q = _breaker_question(ws, state)
        lines.append("Intervention options:")
        for i, opt in enumerate(q.get("options") or [], 1):
            label = opt.get("label", "")
            if opt.get("recommended"):
                label += " (recommended)"
            lines.append(f"  {i}. {label} — {opt.get('description', '')}")
            cmd = _resolve_placeholders(opt.get("command"))
            if cmd:
                lines.append(f"     run: {cmd}")
        return "\n".join(lines)

    if stage == "SEED":
        # The core gates the seed. Text mode used to say "fill the seed and
        # seed", which the CLI then refused; ask the machine what is actually
        # missing so the first instruction is the true one.
        q, _artifacts = compute_question(ws, state, cfg)
        if q and q.get("phase") == "CORE_INTERVIEW":
            errors = q.get("missing_core_fields") or ["core.json and core.md are missing"]
            lines = [_context_line(state, cfg),
                    f"{directive_display('WAIT_HUMAN')}: Define the project core first (CORE_INTERVIEW)."]
            purpose = (q.get("purpose") or "").strip()
            if purpose:
                lines.append(f"  why: {purpose}")
            lines.extend(f"  {entry}" for entry in errors[:3])
            if len(errors) > 3:
                lines.append(
                    f"  ... and {len(errors) - 3} more (run `core --check` for the full list)"
                )
            lines += [""]
            if not ws.core_json_path.exists():
                lines += [
                    "  Start with:",
                    f"    {py_launcher()} .prumo/prumo.py core --init",
                ]
            lines += [
                "  Fill .prumo/core.json, then:",
                f'    {py_launcher()} .prumo/prumo.py core --render-md --approved-by "<your name>"',
            ]
            return "\n".join(lines)
        body = _format_question_text(q) if q else (
            f"{directive_display('WAIT_HUMAN')}: Fill .prumo/artifacts/00_seed.md and run 'seed'")
        return _context_line(state, cfg) + "\n" + body

    if stage in WAIT_HUMAN_STAGES:
        q, _artifacts = compute_question(ws, state, cfg)
        body = _format_question_text(q) if q else (
            f"{directive_display('WAIT_HUMAN')}: {stage_label(stage)}")
        return _context_line(state, cfg) + "\n" + body

    if stage == "GATE":
        return _one_line_directive(ws, state, cfg)

    if stage == "DONE":
        return "Done"

    if stage in ROLE_OUTPUTS:
        if worker_runner_configured(cfg):
            # Mirror build_next_json: a configured headless runner makes the
            # worker dispatch a local command, not a sub-session dispatch.
            return f"{directive_display('RUN_LOCAL')}: {py_launcher()} .prumo/prumo.py run-worker"
        return (_human_brief(stage, state)
                + "\n\n--- worker brief (verbatim) ---\n\n"
                + dispatch_prompt(stage, state, cfg, ws))
    return f"UNKNOWN stage: {stage}"


def cmd_next(ws, args):
    check_worker_guard()
    state = load_state(ws)
    cfg = load_config(ws)
    if getattr(args, "json", False):
        # `message` is a one-line summary; `prompt` carries the verbatim worker
        # brief. Sending the human brief to an orchestrator would only confuse it.
        payload = build_next_json(ws, state, cfg, _one_line_directive(ws, state, cfg))
        # The orchestrator has now observed this exact state: re-arm mutation.
        # Persisted without a bump (observing is not a transition) and after the
        # payload is built, so the payload never reflects the bookkeeping.
        mark_polled(ws, state)
        print(json.dumps(payload, indent=2))
        return
    mark_polled(ws, state)
    print(_next_text(ws, state, cfg))


def _chained_summary(ws, state, cfg):
    """One plain-language line naming what the next directive is.

    Shares `_one_line_directive` with `_next_text`, so the chained summary can
    never disagree with what `next` would print.
    """
    return _one_line_directive(ws, state, cfg)


def emit_chained(ws, state, cfg, text_msg):
    """Print the next directive after a successful transition, JSON or text.

    Call this only after the transition has been saved and audited, with the
    already-saved `state` (it never saves again). With `--json` the directive
    goes to stdout as one JSON object, identical in shape to `next --json`.
    Without it, a short human-readable summary follows the command's own
    confirmation line.

    Pass `state=None` for a command that mutated workspace files without a
    machine transition (e.g. `core --render-md`): the state is then loaded
    here, and a missing or corrupt state.json simply yields no directive.

    Total by design: the transition already happened and was persisted, so a
    failure while building the directive prints nothing extra and returns —
    a reporting bug must never turn a saved success into an error.
    """
    try:
        if state is None:
            with contextlib.redirect_stderr(io.StringIO()):
                state = load_state(ws)
        as_json = bool(getattr(_ARGS, "json", False))
        if as_json:
            payload = build_next_json(ws, state, cfg, text_msg)
            print(json.dumps(payload, indent=2))
        else:
            summary = _chained_summary(ws, state, cfg)
            if summary:
                print("")
                print(f"Next: {summary}")
    except (Exception, SystemExit):
        return
    # The directive was printed, so the human (or orchestrator) has observed
    # the current state: record the poll WITHOUT bumping state_version
    # (observing is not a transition). This is what keeps chaining usable —
    # without it the very next command is refused as stale, which is exactly
    # what a human following the printed "Next:" line hit. Written after the
    # directive is printed so a printing failure never records a poll for a
    # directive nobody saw.
    if state is not None:
        try:
            mark_polled(ws, state)
        except (Exception, SystemExit):
            return



def cmd_seed(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, {"SEED"}, "seed")
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    core_ok, core_errors = validate_core(ws)
    if not core_ok:
        die(
            "seed: the project core is missing or invalid; complete the core interview first:\n  "
            + "\n  ".join(core_errors),
            EXIT_FAIL,
        )
    ok, msg = validate_artifact(ws, "00_seed.md", state["loop"])
    if not ok:
        die(msg, EXIT_FAIL)
    seed_path = ws.artifact("00_seed.md")
    text = seed_path.read_text(encoding="utf-8")
    missing = seed_missing_fields(text)
    if missing:
        die("seed: required fields are empty or missing:\n  " + "\n  ".join(missing), EXIT_FAIL)
    ts = now_iso()
    text = set_field(text, None, "Status", "`READY`")
    text = set_field(text, None, "Approved By", f"`{approver}`")
    text = set_field(text, None, "Approved At", f"`{ts}`")
    seed_path.write_text(text, encoding="utf-8")
    fb = ws.artifact("human_feedback.md")
    if fb.exists():
        fb.unlink()
    enter_stage(ws, state, "SPEC")
    save_state(ws, state)
    audit(ws, "TRANSITION", event="seed", to="SPEC", approved_by=approver)
    print(_trans_str("SEED", "SPEC"))
    emit_chained(ws, state, cfg, _trans_str("SEED", "SPEC"))


def cmd_approve_spec(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, {"SPEC_APPROVAL"}, "approve-spec")
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    spec_path = ws.artifact("01_spec.md")
    if not spec_path.exists():
        die("01_spec.md not found", EXIT_FAIL)
    spec = spec_path.read_text(encoding="utf-8")
    spec_errors = lint_spec(spec) + lint_spec_open_questions(spec)[0]
    if spec_errors:
        die("approve-spec: spec validation failed:\n  " + "\n  ".join(spec_errors), EXIT_FAIL)
    ts = now_iso()
    notes = args.notes or "`NOT PROVIDED`"
    spec = set_field(spec, None, "Contract Status", "`FROZEN`")
    spec = set_field(spec, "6", "Decision", "`FROZEN`")
    spec = set_field(spec, "6", "Human Notes", notes)
    spec = set_field(spec, "6", "Approved By", f"`{approver}`")
    spec = set_field(spec, "6", "Frozen At", f"`{ts}`")
    spec_path.write_text(spec, encoding="utf-8")
    digest = spec_digest(spec_path)
    write_spec_digests(spec_path, digest)
    verify_digest = spec_digest(spec_path)
    if verify_digest != digest:
        die("approve-spec: spec digest verification failed (digest changed after writing).", EXIT_TAMPER)
    bolt_base = _git_head(ws)
    if cfg.get("scope_check", False) and not bolt_base:
        die(
            'approve-spec: scope_check is enabled but this is not a git repo with a commit; '
            'create the initial commit or set "scope_check": false',
            EXIT_NOT_RUN,
        )
    state["spec_hash"] = digest
    state["bolt"] = 1
    state["bolt_base"] = bolt_base
    state["retries"] = 0
    fb = ws.artifact("human_feedback.md")
    if fb.exists():
        fb.unlink()
    enter_stage(ws, state, "BUILD")
    save_state(ws, state)
    audit(ws, "SPEC_HASH", digest=digest)
    audit(ws, "TRANSITION", event="approve-spec", to="BUILD", bolt=1, approved_by=approver)
    print(_trans_str("SPEC_APPROVAL", "BUILD", f"spec_hash={digest[:12]}..."))
    emit_chained(ws, state, cfg, _trans_str("SPEC_APPROVAL", "BUILD", f"spec_hash={digest[:12]}..."))


AMEND_SPEC_STAGES = {"BUILD", "CHECK", "GATE"}


def cmd_amend_spec(ws, args):
    """Controlled mid-build amendment of the frozen spec.

    The spec is frozen by SHA-256 for a reason: a contract that can be edited
    silently is not a contract. This is the one deliberate escape hatch, so it
    is also the most tightly validated path in the CLI — every check runs
    before a single byte is written, and the freeze it produces is the same
    freeze `approve-spec` produces (the gate still refuses any edit that did
    not come through here).
    """
    # 1. A worker never touches the contract.
    check_worker_guard()
    state = load_state(ws)
    # 2. State the orchestrator has not observed is not a basis for a contract.
    require_fresh_poll(ws, state)
    # 3. Only while a bolt is under way (BUILD), at the deterministic gate
    #    (GATE, the SPEC_TAMPER recovery path), or right after one was accepted
    #    (CHECK, where the amendment binds the *next* bolt).
    require_stage(state, AMEND_SPEC_STAGES, "amend-spec")
    cfg = load_config(ws)
    # 4. A human decision, recorded under a human name (exit 5 otherwise).
    approver = require_approver(ws, args, cfg)
    # 5. The why is the point: an unexplained amendment is scope creep.
    reason = (getattr(args, "reason", "") or "").strip()
    if not reason:
        die("amend-spec: --reason is required (state why the frozen contract must change)", EXIT_FAIL)

    loop = state["loop"]
    bolt = state["bolt"]
    stage = state["stage"]
    spec_path = ws.artifact("01_spec.md")
    # 6. There must be a frozen contract to amend; otherwise `approve-spec`
    #    (or `advance`) is the right command, not this one.
    if not spec_path.exists():
        die("amend-spec: 01_spec.md not found — there is no frozen spec to amend. "
            "Run 'approve-spec' first.", EXIT_FAIL)
    old_hash = state.get("spec_hash", "")
    if not old_hash:
        die("amend-spec: no frozen spec_hash in state.json — the spec is not frozen yet, "
            "so there is nothing to amend. Run 'approve-spec' instead.", EXIT_FAIL)

    with open(spec_path, "r", encoding="utf-8") as fh:
        spec = fh.read()
    # 7. The amendment is a contract too: it must pass the same lint the
    #    specifier's version had to pass (objective ACs, a usable bolt plan).
    #    This runs on the CURRENT text — the human's edit is what gets frozen.
    spec_errors = lint_spec(spec)
    if spec_errors:
        die(
            "amend-spec: the amended 01_spec.md does not pass spec lint; nothing was "
            "written and the frozen hash is unchanged:\n  " + "\n  ".join(spec_errors),
            EXIT_FAIL,
        )

    ts = now_iso()
    # Compute the digest of the amended contract BEFORE stamping the record,
    # so a no-op (a reason with no contract change) can be refused without
    # having written anything at all. The stamp is masked, so the digest is
    # identical before and after it.
    pre_stamp_digest = spec_digest_text(spec)
    if pre_stamp_digest == old_hash:
        # Nothing but the masked trail would change: the contract is
        # byte-identical to the frozen one. Say so instead of pretending.
        audit(ws, "SPEC_AMEND_NOOP", loop=loop, bolt=bolt, approved_by=approver,
              reason=reason, old_hash=old_hash, new_hash=pre_stamp_digest)
        die("amend-spec: 01_spec.md is unchanged — the digest is identical to the frozen one "
            f"({old_hash[:12]}...). Edit the contract first, then amend.", EXIT_FAIL)
    # Stamp the amendment trail BEFORE writing, so the record is part of the
    # contract the digest covers — next to the approval, never in place of it.
    spec = _record_amendment(spec, ts, approver, reason)
    with open(spec_path, "w", encoding="utf-8") as fh:
        fh.write(spec)

    # Atomic re-freeze: same sequence, same verification as `approve-spec`.
    digest = spec_digest(spec_path)
    write_spec_digests(spec_path, digest)
    verify_digest = spec_digest(spec_path)
    if verify_digest != digest:
        die("amend-spec: spec digest verification failed (digest changed after writing).",
            EXIT_TAMPER)

    state["spec_hash"] = digest
    # bolt_base is untouched on purpose: it is a fact about which commit the
    # bolt started from, not a term of the contract.
    # retries persist on purpose: an amendment is a human correction of the
    # contract, not a successful attempt — resetting would hand a struggling
    # bolt a fresh failure budget.
    # human_feedback.md is cleared: it is the *worker's* channel from the last
    # human decision, and that instruction has already been delivered (or
    # abandoned); carrying it into the amended contract smuggles direction in.
    fb = ws.artifact("human_feedback.md")
    if fb.exists():
        fb.unlink()
    enter_stage(ws, state, "BUILD")
    save_state(ws, state)
    audit(ws, "SPEC_AMENDED", loop=loop, bolt=bolt, approved_by=approver, reason=reason,
          old_hash=old_hash, new_hash=digest, from_stage=stage)
    audit(ws, "SPEC_HASH", digest=digest)
    audit(ws, "TRANSITION", event="amend-spec", to="BUILD", bolt=bolt, approved_by=approver)
    print(f"amend-spec: spec_hash {old_hash[:12]}... -> {digest[:12]}... "
          "— back to the builder; the amended contract must pass the gate and blind review again")
    emit_chained(ws, state, cfg,
                 f"amend-spec -> BUILD (spec_hash {old_hash[:12]}... -> {digest[:12]}...)")


def _record_amendment(spec, ts, approver, reason):
    """Append one amendment record to 01_spec.md Section 6.

    Keeps a real trail instead of overwriting the approval: Section 6 gains a
    masked `Amendments` line listing every amendment (oldest first) and a
    masked `Last Amendment` line naming the current one. `Approved By` and
    `Frozen At` keep the name and moment the human first froze the contract —
    the amendment is recorded next to the approval, never in place of it.
    """
    spec = set_field(spec, "6", "Decision", "`FROZEN`")
    prior = read_field(spec, "6", "Amendments")
    if prior in ("PENDING", "NOT PROVIDED", ""):
        prior = ""
    entry = f"{ts} by {approver} — {reason}"
    history = f"{prior} | {entry}" if prior else entry
    spec = set_field(spec, "6", "Amendments", f"`{history}`")
    spec = set_field(spec, "6", "Last Amendment", f"`{entry}`")
    return spec


def cmd_advance(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, ADVANCE_STAGES, "advance")
    require_breaker_clear(state, "advance")
    advance_state(ws, state)



def advance_state(ws, state):
    """Validate the current worker stage's outputs and perform its transition."""
    stage = state["stage"]
    loop = state["loop"]
    cfg = load_config(ws)

    if stage == "SPEC":
        ok, msg = validate_artifact(ws, "01_spec.md", loop)
        if not ok:
            die(msg, EXIT_FAIL)
        changed, unchanged = check_baseline_changed(ws, state, "SPEC")
        if not changed:
            die(f"artifact unchanged since SPEC was entered: {', '.join(unchanged)}", EXIT_FAIL)
        _run_prose_lint(ws, ["01_spec.md"])
        spec_text = ws.artifact("01_spec.md").read_text(encoding="utf-8")
        oq_errors, oq_warns = lint_spec_open_questions(spec_text)
        for w in oq_warns:
            sys.stderr.write(f"warning: {w}\n")
        all_errs = lint_spec(spec_text) + oq_errors
        if all_errs:
            die("SPEC advance checks failed:\n  " + "\n  ".join(all_errs), EXIT_FAIL)
        state["stage"] = "SPEC_APPROVAL"
        state["awaiting_human"] = True
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="SPEC_APPROVAL")
        print(_trans_str("SPEC", "SPEC_APPROVAL"))
        emit_chained(ws, state, cfg, _trans_str("SPEC", "SPEC_APPROVAL"))
        return

    if stage == "BUILD":
        ok, msg = validate_artifact(ws, "BOLT", loop, bolt=state["bolt"])
        if not ok:
            die(msg, EXIT_FAIL)
        changed, unchanged = check_baseline_changed(ws, state, "BUILD")
        if not changed:
            die(f"artifact unchanged since BUILD was entered: {', '.join(unchanged)}", EXIT_FAIL)
        state["stage"] = "GATE"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "TRANSITION", event="advance", to="GATE")
        print(_trans_str("BUILD", "GATE"))
        emit_chained(ws, state, cfg, _trans_str("BUILD", "GATE"))
        return

    if stage == "REVIEW":
        review_path = ws.artifact("03_review.md")
        if not review_path.exists():
            die("03_review.md not found", EXIT_FAIL)
        first = review_path.read_text(encoding="utf-8").splitlines()[0].strip() if review_path.read_text(encoding="utf-8").splitlines() else ""
        if first.startswith("STATUS: APPROVED"):
            unseal_on_exit(ws, state)
            state["retries"] = 0
            le = ws.artifact("last_error.txt")
            if le.exists():
                le.unlink()
            state["stage"] = "CHECK"
            state["awaiting_human"] = True
            save_state(ws, state)
            audit(ws, "TRANSITION", event="advance", to="CHECK", review="APPROVED")
            print(_trans_str("REVIEW", "CHECK", "APPROVED"))
            emit_chained(ws, state, cfg, _trans_str("REVIEW", "CHECK", "APPROVED"))
        elif first.startswith("STATUS: BLOCKED"):
            unseal_on_exit(ws, state)
            review_text = review_path.read_text(encoding="utf-8")
            ws.artifact("last_error.txt").write_text(review_text, encoding="utf-8")
            _handle_failure(ws, state, "REVIEW blocked", EXIT_FAIL, advance=True)
        else:
            die("advance: 03_review.md line 1 must be 'STATUS: APPROVED' or "
                f"'STATUS: BLOCKED', got: {first!r}", EXIT_FAIL)
        return

    die(f"advance is invalid in stage {stage}", EXIT_FAIL)


def cmd_run_worker(ws, args):
    """Run the configured headless worker for the current stage (OPTIONAL).

    Off by default: it needs `worker_runner` in config.json to be a command
    template containing {prompt_file}. The prompt is written to
    .prumo/.tmp/worker_prompt_<stage>.md, the template is split with
    shlex.split and run WITHOUT a shell (so the prompt path is never
    interpreted by one), the child gets PRUMO_MODE=worker in its environment,
    and the temp prompt is deleted on every path. On exit 0 the machine
    advances through the real advance validation; on any failure it does not.
    """
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    stage = state["stage"]
    if stage not in WORKER_STAGES:
        die(
            f"command 'run-worker' is invalid in stage {stage}. "
            f"Expected stage(s): {', '.join(sorted(WORKER_STAGES))}.",
            EXIT_FAIL,
        )
    require_breaker_clear(state, "run-worker")
    cfg = load_config(ws)
    template = worker_runner_template(cfg)
    if not template:
        die(
            "no headless runner configured: config.json 'worker_runner' is "
            f"'{cfg.get('worker_runner', WORKER_RUNNER_SUBAGENT)}'. Dispatch a sub-session "
            "instead, or set worker_runner to a command template containing "
            f"{WORKER_RUNNER_PLACEHOLDER} (e.g. \"claude -p {WORKER_RUNNER_PLACEHOLDER}\").",
            EXIT_FAIL,
        )

    # Split first: a malformed template must fail before anything is written.
    try:
        argv = shlex.split(template)
    except ValueError as exc:
        audit(ws, "WORKER_RUN_FAIL", stage=stage, reason="bad_template", detail=str(exc))
        die(f"worker_runner is not a valid command template: {exc}", EXIT_FAIL)
    if not argv:
        audit(ws, "WORKER_RUN_FAIL", stage=stage, reason="bad_template")
        die("worker_runner is empty after parsing.", EXIT_FAIL)
    if not any(WORKER_RUNNER_PLACEHOLDER in arg for arg in argv):
        # validate_config already rejects this; belt and braces for a
        # config.json edited mid-flight.
        die(
            f"worker_runner must contain the {WORKER_RUNNER_PLACEHOLDER} placeholder.",
            EXIT_FAIL,
        )

    timeout = getattr(args, "timeout", None) or cfg.get("gate_timeout_sec", 1800)
    prompt = dispatch_prompt(stage, state, cfg, ws)
    ws.tmp_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = ws.tmp_dir / f"worker_prompt_{stage}.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    prompt_arg = str(prompt_file)
    resolved = [arg.replace(WORKER_RUNNER_PLACEHOLDER, prompt_arg) for arg in argv]
    rel_prompt = prompt_file.relative_to(ws.repo_root).as_posix()

    env = dict(os.environ)
    env["PRUMO_MODE"] = "worker"
    env["PRUMO_WORKER_STAGE"] = stage

    # The resolved command is the human's own configuration, so echoing it is
    # safe; the environment is never printed.
    print(f"run-worker [{stage}]: {' '.join(shlex.quote(a) for a in resolved)}")
    failure = None
    try:
        r = subprocess.run(
            resolved, cwd=ws.repo_root, env=env, timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        code = r.returncode
    except subprocess.TimeoutExpired:
        code = "TIMEOUT"
        failure = f"worker timed out after {timeout}s"
    except (OSError, ValueError) as exc:
        code = "ERROR"
        failure = f"worker could not start: {exc}"
    finally:
        # Always: success, non-zero exit, timeout, or a raised exception.
        try:
            prompt_file.unlink()
        except OSError:
            pass

    if failure is None and code != 0:
        failure = f"worker exited with code {code}"

    if failure is not None:
        audit(ws, "WORKER_RUN_FAIL", stage=stage, exit_code=code, reason=failure)
        _write_worker_error(
            ws,
            f"WORKER_RUN_FAIL: {failure}\n"
            f"  stage: {stage}\n"
            f"  command: {' '.join(resolved)}\n"
            f"  prompt: {rel_prompt} (deleted after the run)\n"
            "  The machine did not advance.\n",
        )
        sys.stderr.write(f"error: {failure}\n")
        sys.exit(EXIT_FAIL)

    audit(ws, "WORKER_RUN", stage=stage, exit_code=0)
    print(f"run-worker [{stage}]: worker exited 0")
    # The real advance: same validation, same transition, same audit, same
    # chained directive. A validation failure exits 1 with the machine intact.
    advance_state(ws, state)
    # Success clears the failure channel, exactly as REVIEW-APPROVED does after
    # a passing gate: a stale last_error.txt would otherwise ride along into the
    # next builder's prompt as if it described the current attempt. Cleared only
    # after the advance succeeded — a failed advance has its own error to report
    # (and advance's validation message is what the next worker must see).
    le = ws.artifact("last_error.txt")
    if le.exists():
        try:
            le.unlink()
        except OSError:
            pass


def _write_worker_error(ws, text):
    """Record a headless-worker failure honestly.

    last_error.txt is the established channel for what a failing worker must
    fix: append to it when it already exists (a REVIEW BLOCKED wrote the
    reviewer's findings there, and they must survive), otherwise write it.
    """
    path = ws.artifact("last_error.txt")
    if path.exists():
        try:
            prior = path.read_text(encoding="utf-8")
        except OSError:
            prior = ""
        text = prior + ("\n" if prior and not prior.endswith("\n") else "") + text
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass


def _handle_failure(ws, state, reason, exit_code, advance=False):
    """Increment retries or trip the breaker. Mutates state and writes last_error."""
    cfg = load_config(ws)
    state["retries"] += 1
    if state["retries"] > cfg["max_retries"]:
        state["circuit_broken"] = True
        # breaker trip uses enter_stage("BUILD") then sets awaiting_human=True
        enter_stage(ws, state, "BUILD")
        state["awaiting_human"] = True
        state["circuit_broken"] = True
        save_state(ws, state)
        audit(ws, "CIRCUIT_BREAKER", reason=reason, retries=state["retries"])
        print(f"Circuit breaker tripped after {state['retries']} failures ({reason})")
    else:
        enter_stage(ws, state, "BUILD")
        save_state(ws, state)
        audit(ws, "TRANSITION", event="fail", to="BUILD", retries=state["retries"], reason=reason)
        print(f"Routed back to the builder (attempt {state['retries'] + 1} of {cfg['max_retries'] + 1})")
    if not advance:
        sys.exit(exit_code)


def _unconfigured_gates(cfg):
    """Return list of gate names whose cmd is blank. Empty list if all configured."""
    return [g["name"] for g in cfg["gates"] if not g.get("cmd", "").strip()]


def _unconfigured_plugins(cfg):
    """Return list of plugin names that are enabled but have a blank cmd."""
    return [p["name"] for p in cfg["plugins"] if p.get("enabled") and not p.get("cmd", "").strip()]


def _git_head(ws):
    """Return the current git HEAD SHA, or '' if git is unavailable / no commits."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ws.repo_root, capture_output=True, text=True,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except OSError:
        pass
    return ""


def _git_dirty_non_prumo_paths(ws):
    """Tracked or untracked dirty paths outside .prumo/, or None when unknown."""
    if not _git_head(ws):
        return None
    try:
        r = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=ws.repo_root, capture_output=True, text=True,
        )
    except OSError:
        return None
    if r.returncode != 0:
        return None
    dirty = set()
    entries = r.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        paths = [entry[3:]]
        if "R" in xy or "C" in xy:
            if i < len(entries):
                paths.append(entries[i])
                i += 1
        for path in paths:
            if path and path != ".prumo" and not path.startswith(".prumo/"):
                dirty.add(path)
    return sorted(dirty)


def _git_changed_paths(ws, base):
    """Return list of changed paths (committed + uncommitted) since `base`,
    excluding paths starting with `.prumo/`. Uses list-arg git calls."""
    changed = set()
    if base:
        try:
            r = subprocess.run(
                ["git", "diff", "--name-only", base],
                cwd=ws.repo_root, capture_output=True, text=True,
            )
            if r.returncode != 0:
                return None  # git unavailable or base unknown: scope check cannot run
            for ln in r.stdout.splitlines():
                p = ln.strip()
                if p and not p.startswith(".prumo/"):
                    changed.add(p)
        except OSError:
            return None
        try:
            r = subprocess.run(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=ws.repo_root, capture_output=True, text=True,
            )
            if r.returncode == 0:
                for ln in r.stdout.splitlines():
                    p = ln.strip()
                    if p and not p.startswith(".prumo/"):
                        changed.add(p)
        except OSError:
            pass
    else:
        # no base: fall back to plain git diff (working tree vs index) + untracked
        try:
            r = subprocess.run(
                ["git", "diff", "--name-only"],
                cwd=ws.repo_root, capture_output=True, text=True,
            )
            if r.returncode == 0:
                for ln in r.stdout.splitlines():
                    p = ln.strip()
                    if p and not p.startswith(".prumo/"):
                        changed.add(p)
        except OSError:
            pass
        try:
            r = subprocess.run(
                ["git", "ls-files", "--others", "--exclude-standard"],
                cwd=ws.repo_root, capture_output=True, text=True,
            )
            if r.returncode == 0:
                for ln in r.stdout.splitlines():
                    p = ln.strip()
                    if p and not p.startswith(".prumo/"):
                        changed.add(p)
        except OSError:
            pass
    return sorted(changed)


def _parse_bolt_allowed_files(ws, bolt):
    r"""Parse the allowed-file list for `bolt` from 01_spec.md Section 4.

    The heading regex is ^###\s+`?Bolt\s+0*(\d+)`? and the block runs to the
    next `### `/`## `. In it, find the line containing 'Files Allowed to
    Create/Modify', then take the following indented bullet lines (^\s+-\s+).
    Strip backticks and a leading './'.
    """
    spec_path = ws.artifact("01_spec.md")
    if not spec_path.exists():
        return []
    with open(spec_path, "r", encoding="utf-8") as fh:
        text = fh.read()
    lines = text.split("\n")
    # find the bolt heading
    heading_re = re.compile(r"^###\s+`?Bolt\s+0*(\d+)`?")
    start = None
    for idx, ln in enumerate(lines):
        m = heading_re.match(ln)
        if m and int(m.group(1)) == bolt:
            start = idx + 1
            break
    if start is None:
        return []
    # block runs to the next ### or ##
    end = len(lines)
    for idx in range(start, len(lines)):
        if lines[idx].startswith("### ") or lines[idx].startswith("## "):
            end = idx
            break
    block = lines[start:end]
    # find the "Files Allowed to Create/Modify" line
    files_start = None
    for i, ln in enumerate(block):
        if "Files Allowed to Create/Modify" in ln:
            files_start = i + 1
            break
    if files_start is None:
        return []
    allowed = []
    for ln in block[files_start:]:
        m = re.match(r"^\s+-\s+(.*)$", ln)
        if not m:
            # stop at the first non-bullet non-blank line after we've started
            if ln.strip() and allowed:
                break
            continue
        entry = m.group(1).strip()
        entry = entry.strip("`")
        if entry.startswith("./"):
            entry = entry[2:]
        if entry:
            allowed.append(entry)
    return allowed


def _path_allowed(path, allowed):
    """A changed path is allowed if it equals an entry, fnmatch-matches one,
    or the entry ends with '/' and the path starts with it."""
    for entry in allowed:
        if entry == path:
            return True
        if entry.endswith("/") and path.startswith(entry):
            return True
        if fnmatch.fnmatch(path, entry):
            return True
    return False


def _run_scope_check(ws, state, cfg):
    """B2 scope check at gate time. Returns (status, out_of_scope, allowed).
    status is PASS, FAIL, NOT_RUN, or SKIPPED."""
    if not cfg.get("scope_check", False):
        return "SKIPPED", [], []
    base = state.get("bolt_base", "")
    if not base:
        return "NOT_RUN", [], []
    changed = _git_changed_paths(ws, base)
    if changed is None:
        return "NOT_RUN", [], []
    allowed = _parse_bolt_allowed_files(ws, state["bolt"])
    out_of_scope = [p for p in changed if not _path_allowed(p, allowed)]
    if out_of_scope:
        return "FAIL", out_of_scope, allowed
    return "PASS", [], allowed


def _slugify(name):
    """Make a filesystem-safe slug from a gate/plugin name."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("_")
    return s or "step"


def _next_attempt_dir(ws, bolt):
    """Return the per-attempt log dir for this bolt: evidence/bolt_XX/attempt_NN.

    NN is the next free attempt index for that bolt (1-based)."""
    base = ws.artifacts_dir / "evidence" / f"bolt_{bolt:02d}"
    base.mkdir(parents=True, exist_ok=True)
    existing = sorted(base.glob("attempt_*"))
    # find the max existing attempt number
    n = 0
    for d in existing:
        m = re.match(r"attempt_(\d+)$", d.name)
        if m:
            n = max(n, int(m.group(1)))
    attempt = n + 1
    d = base / f"attempt_{attempt:02d}"
    d.mkdir(parents=True, exist_ok=True)
    return d



def _captured_output(*chunks):
    """Combine subprocess captured stdout/stderr whether text or bytes."""
    out = []
    for chunk in chunks:
        if isinstance(chunk, bytes):
            out.append(chunk.decode("utf-8", errors="replace"))
        elif isinstance(chunk, str):
            out.append(chunk)
    return "".join(out)


def cmd_gate(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, {"GATE"}, "gate")
    cfg = load_config(ws)
    loop = state["loop"]
    bolt = state["bolt"]

    # 1. Hash check first
    spec_path = ws.artifact("01_spec.md")
    if not spec_path.exists():
        die("01_spec.md not found", EXIT_FAIL)
    stored = state.get("spec_hash", "")
    if not stored:
        die("gate: spec_hash not set in state.json. Run 'approve-spec' first.", EXIT_FAIL)
    actual = spec_digest(spec_path)
    if actual != stored:
        with open(ws.artifact("last_error.txt"), "w", encoding="utf-8") as fh:
            fh.write(
                "SPEC_TAMPER: 01_spec.md digest mismatch.\n"
                f"  expected: {stored}\n"
                f"  actual:   {actual}\n"
            )
        audit(ws, "SPEC_TAMPER", expected=stored, actual=actual)
        # write a fresh evidence report even on tamper
        _write_evidence(ws, state, cfg, tamper=True, gate_results=[], plugin_results=[],
                        verdict="FAIL", reason="SPEC_TAMPER")
        sys.stderr.write(f"error: SPEC_TAMPER: 01_spec.md digest mismatch.\n")
        sys.exit(EXIT_TAMPER)

    # 2. "configured" check: gates list non-empty, every gate cmd non-blank,
    #    and every ENABLED plugin cmd non-blank. No state change, no retry used.
    blank_gates = _unconfigured_gates(cfg)
    blank_plugins = _unconfigured_plugins(cfg)
    if not cfg["gates"] or blank_gates or blank_plugins:
        parts = []
        if not cfg["gates"]:
            parts.append("gates list is empty")
        if blank_gates:
            named = ", ".join(f"'{n}'" for n in blank_gates)
            parts.append(f"gate {named} has no command" if len(blank_gates) == 1
                         else f"gates {named} have no command")
        if blank_plugins:
            named = ", ".join(f"'{n}'" for n in blank_plugins)
            parts.append(f"plugin {named} has no command" if len(blank_plugins) == 1
                         else f"plugins {named} have no command")
        msg = "gates not configured: " + "; ".join(parts)
        audit(ws, "GATE_NOT_RUN", reason="unconfigured")
        die(msg, EXIT_NOT_RUN)

    # 3. Scope check (B2)
    scope_status, out_of_scope, allowed_files = _run_scope_check(ws, state, cfg)
    if scope_status == "NOT_RUN":
        audit(ws, "GATE_NOT_RUN", reason="scope_check_no_base")
        die(
            'scope_check is enabled but bolt_base is empty; '
            'run approve-spec/next-bolt in a git repo with a commit '
            '(or set "scope_check": false)',
            EXIT_NOT_RUN,
        )
    if scope_status == "FAIL":
        with open(ws.artifact("last_error.txt"), "w", encoding="utf-8") as fh:
            fh.write("BOLT_SCOPE: out-of-scope files touched by this bolt.\n")
            fh.write("  out-of-scope:\n")
            for p in out_of_scope:
                fh.write(f"    {p}\n")
            fh.write("  allowed:\n")
            for p in allowed_files:
                fh.write(f"    {p}\n")
        audit(ws, "BOLT_SCOPE", out_of_scope=",".join(out_of_scope))
        # write evidence with the scope failure (gates don't run)
        _write_evidence(ws, state, cfg, tamper=False, gate_results=[], plugin_results=[],
                        verdict="FAIL", reason="BOLT_SCOPE",
                        bolt_exists=ws.bolt_path(bolt).exists(),
                        scope_status=scope_status,
                        out_of_scope=out_of_scope, allowed_files=allowed_files)
        _handle_failure(ws, state, "bolt scope check", EXIT_FAIL)

    # 4. Check bolt file exists
    bolt_path = ws.bolt_path(bolt)
    bolt_exists = bolt_path.exists()

    # 5. Run gates (B5: timeouts + per-attempt log files)
    attempt_dir = _next_attempt_dir(ws, bolt)
    gate_results = []
    failed = None
    default_timeout = cfg.get("gate_timeout_sec", 1800)
    for i, g in enumerate(cfg["gates"], 1):
        started = _dt.datetime.now(_dt.timezone.utc)
        cmd = expand_python(g["cmd"])
        timeout = g.get("timeout_sec", default_timeout)
        try:
            r = subprocess.run(
                cmd, shell=True, cwd=ws.repo_root, capture_output=True, text=True,
                env=_gate_env(ws, state), timeout=timeout,
            )
            exit_code = r.returncode
            out = (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired as exc:
            exit_code = "TIMEOUT"
            out = _captured_output(exc.stdout, exc.stderr)
        duration = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()
        out_tail = out[-2000:]
        gate_results.append({
            "name": g["name"], "cmd": g["cmd"], "exit": exit_code,
            "duration": duration, "output": out_tail,
        })
        # save the full combined output to a per-step log file
        slug = _slugify(g["name"])
        log_path = attempt_dir / f"{i:02d}_{slug}.log"
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(out)
        gate_results[-1]["log_path"] = str(log_path.relative_to(ws.repo_root))
        audit(ws, "GATE", name=g["name"], exit=exit_code, duration=f"{duration:.2f}s")
        if exit_code != 0:
            failed = gate_results[-1]
            break

    # 7. Plugins (only if all gates passed; continue the same i numbering)
    plugin_results = []
    if failed is None:
        i = len(cfg["gates"]) + 1
        for p in cfg["plugins"]:
            if not p.get("enabled"):
                plugin_results.append({"name": p["name"], "cmd": p["cmd"], "enabled": False, "exit": 0, "output": "", "skipped": True})
                continue
            cmd = expand_python(p["cmd"])
            timeout = p.get("timeout_sec", default_timeout)
            started = _dt.datetime.now(_dt.timezone.utc)
            try:
                r = subprocess.run(
                    cmd, shell=True, cwd=ws.repo_root, capture_output=True, text=True,
                    env=_gate_env(ws, state), timeout=timeout,
                )
                exit_code = r.returncode
                out = (r.stdout or "") + (r.stderr or "")
            except subprocess.TimeoutExpired as exc:
                exit_code = "TIMEOUT"
                out = _captured_output(exc.stdout, exc.stderr)
            duration = (_dt.datetime.now(_dt.timezone.utc) - started).total_seconds()
            out_tail = out[-2000:]
            slug = _slugify(p["name"])
            log_path = attempt_dir / f"{i:02d}_{slug}.log"
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write(out)
            plugin_results.append({"name": p["name"], "cmd": p["cmd"], "enabled": True, "exit": exit_code, "output": out_tail,
                                   "log_path": str(log_path.relative_to(ws.repo_root))})
            audit(ws, "PLUGIN", name=p["name"], exit=exit_code)
            i += 1
            if exit_code != 0:
                failed = plugin_results[-1]
                break

    verdict = "PASS" if failed is None else "FAIL"
    _write_evidence(ws, state, cfg, tamper=False, gate_results=gate_results,
                    plugin_results=plugin_results, verdict=verdict,
                    reason=None if failed is None else failed["name"],
                    bolt_exists=bolt_exists,
                    scope_status=scope_status,
                    out_of_scope=out_of_scope, allowed_files=allowed_files)

    if failed is None:
        # PASS
        # Blind review is physical: the gate evidence and the builder's bolt
        # report go into .prumo/.sealed/ before the reviewer is ever dispatched.
        # All-or-nothing — a half-sealed REVIEW would silently break the
        # guarantee, so a failed move leaves the state machine in GATE (where a
        # re-run of `gate` retries cleanly) and fails loudly.
        try:
            sealed = seal_review_inputs(ws, state)
        except OSError as exc:
            audit(ws, "SEAL_FAIL", reason=str(exc))
            die(
                "gate: the gate passed but the review inputs could not be sealed "
                f"({exc}). Review stays blind only if they are hidden, so the "
                "state was left in GATE. Fix the permissions on "
                f"{_rel_to_root(ws, ws.sealed_dir)} and re-run gate.",
                EXIT_FAIL,
            )
        le = ws.artifact("last_error.txt")
        if le.exists():
            le.unlink()
        state["retries"] = 0
        reset_review(ws, loop)
        state["stage"] = "REVIEW"
        state["awaiting_human"] = False
        save_state(ws, state)
        audit(ws, "SEAL", files=",".join(e["path"] for e in state["sealed_files"]))
        audit(ws, "TRANSITION", event="gate-pass", to="REVIEW")
        print(_trans_str("GATE", "REVIEW", f"PASS, {sealed} file(s) sealed for blind review"))
        emit_chained(ws, state, cfg, _trans_str("GATE", "REVIEW", f"PASS, {sealed} file(s) sealed for blind review"))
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
    env["PRUMO_LOOP"] = f"{state['loop']:02d}"
    env["PRUMO_BOLT"] = f"{state['bolt']:02d}"
    return env



def _parse_acceptance_criteria(ws):
    """Parse AC rows from 01_spec.md Section 3. Returns list of (id, method)."""
    spec_path = ws.artifact("01_spec.md")
    if not spec_path.exists():
        return []
    text = spec_path.read_text(encoding="utf-8")
    lines = text.split("\n")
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
    for ln in lines[start:end]:
        if not re.match(r"^\|\s*`?AC-\d+`?\s*\|", ln):
            continue
        cells = [c.strip() for c in ln.split("|")]
        cells = [c for c in cells if c != ""]
        if len(cells) < 3:
            continue
        ac_id = cells[0].strip("` ")
        method = cells[2].strip("` ")
        if re.fullmatch(r"AC-\d+", ac_id) and re.fullmatch(r"[A-Z_]+", method):
            acs.append((ac_id, method))
    return acs


def _write_evidence(ws, state, cfg, tamper, gate_results, plugin_results,
                    verdict, reason=None, bolt_exists=False,
                    scope_status="SKIPPED", out_of_scope=None, allowed_files=None):
    """Write 02_evidence.md fresh every run, including on FAIL/tamper."""
    loop = state["loop"]
    bolt = state["bolt"]
    ts = now_iso()
    stored = state.get("spec_hash", "")
    actual = spec_digest(ws.artifact("01_spec.md")) if ws.artifact("01_spec.md").exists() else ""
    out_of_scope = out_of_scope or []
    allowed_files = allowed_files or []

    lines = []
    lines.append("# Gate Evidence Report — Deterministic Verification")
    lines.append("")
    lines.append(f"- **Loop:** `loop_{loop:02d}`")
    lines.append(f"- **Bolt:** `bolt_{bolt:02d}`")
    lines.append("- **Generated By:** `prumo.py gate` (Deterministic Runner)")
    lines.append(f"- **Executed At:** `{ts}`")
    lines.append("- **Spec Reference:** `.prumo/artifacts/01_spec.md`")
    lines.append(f"- **Frozen Spec SHA-256:** `{stored}`")
    lines.append(f"- **Actual Spec SHA-256:** `{actual}`")
    lines.append(f"- **Attempt:** `{state['retries'] + 1}`")
    lines.append(f"- **Overall Gate Verdict:** `{verdict}`")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 1. Spec Integrity & Bolt Boundary Checks")
    lines.append("")
    lines.append("| Security Check | Expected | Actual | Status |")
    lines.append("| :--- | :--- | :--- | :--- |")
    match_status = "MATCH" if (not tamper and stored == actual) else "MISMATCH"
    lines.append(f"| `01_spec.md` SHA-256 Digest | `{stored}` | `{actual}` | `{match_status}` |")
    bolt_status = "PASS" if bolt_exists else "FAIL"
    lines.append(f"| `bolts/bolt_{bolt:02d}.md` Presence | Exists | {'Exists' if bolt_exists else 'Missing'} | `{bolt_status}` |")
    # Bolt File Scope row (B2)
    if scope_status == "SKIPPED":
        lines.append(f"| Bolt File Scope | allowed list from 01_spec.md §4 | changed paths | `SKIPPED` |")
    elif scope_status == "NOT_RUN":
        lines.append(f"| Bolt File Scope | allowed list from 01_spec.md §4 | no bolt_base | `NOT_RUN` |")
    elif scope_status == "FAIL":
        lines.append(f"| Bolt File Scope | allowed list from 01_spec.md §4 | out-of-scope: {', '.join(out_of_scope)} | `FAIL` |")
    else:
        lines.append(f"| Bolt File Scope | allowed list from 01_spec.md §4 | all in scope | `PASS` |")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. Configured Gate Commands (`.prumo/config.json`)")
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
        log_path = g.get("log_path")
        if log_path:
            lines.append(f"Full log: `{log_path}`")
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
    # plugin log links
    for p in plugin_results:
        if p.get("skipped"):
            continue
        log_path = p.get("log_path")
        if log_path:
            lines.append("")
            lines.append(f"Plugin `{p['name']}` full log: `{log_path}`")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Acceptance Criteria Gate Mapping (`01_spec.md`)")
    lines.append("")
    lines.append("| Criterion ID | Verification Method | Gate Result | Notes |")
    lines.append("| :--- | :--- | :--- | :--- |")
    acs = _parse_acceptance_criteria(ws)
    if not acs:
        lines.append("| _none_ | _none_ | `PENDING_REVIEW` | No ACs found in 01_spec.md Section 3 |")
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
        lines.append("- **Next Stage:** `GATE` (unchanged; restore the frozen 01_spec.md bytes recorded by the digest)")
        lines.append("- **Failure Dump Path:** `.prumo/artifacts/last_error.txt`")
    elif verdict == "PASS":
        lines.append("- **Next Stage:** `REVIEW`")
        lines.append("- **Failure Dump Path:** `None`")
    else:
        if state.get("circuit_broken") or state["retries"] + 1 > cfg["max_retries"]:
            lines.append("- **Next Stage:** `CIRCUIT_BREAKER`")
        else:
            lines.append("- **Next Stage:** `BUILD`")
        lines.append("- **Failure Dump Path:** `.prumo/artifacts/last_error.txt`")
    lines.append(f"- **Retries Used:** `{state['retries']} / {cfg['max_retries']}`")
    lines.append("")

    with open(ws.artifact("02_evidence.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def cmd_next_bolt(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, {"CHECK"}, "next-bolt")
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    planned = _require_planned_contract(ws, state, "next-bolt")
    bolt = state["bolt"]
    if bolt >= planned:
        die(
            f"next-bolt: no planned build pass remains after build pass {bolt:02d} "
            f"({planned} planned). Use amend-spec if the contract needs more work, "
            "or close-loop when the completed contract is accepted.",
            EXIT_FAIL,
        )

    bolt_base = _git_head(ws)
    if cfg.get("scope_check", False) and not bolt_base:
        die(
            'scope_check requires a git repository with at least one commit; '
            'commit the current state first (or set "scope_check": false)',
            EXIT_FAIL,
        )
    dirty = _git_dirty_non_prumo_paths(ws)
    if dirty:
        shown = ", ".join(dirty[:8])
        if len(dirty) > 8:
            shown += f", and {len(dirty) - 8} more"
        warn(
            f"next-bolt: continuing with {len(dirty)} dirty non-.prumo "
            f"file(s) left after build pass {bolt:02d}: {shown}"
        )
        warn(
            "next-bolt: tracked and untracked uncommitted files will be "
            "attributed to the next pass in scope and blind-review evidence; "
            "in future, commit or discard bolt output before running next-bolt"
        )

    # Defensive: REVIEW always unseals before CHECK, but a workspace
    # written by an interrupted command must never carry sealed files into the
    # next bolt (the bolt report below has to exist at its real path).
    unseal_on_exit(ws, state)
    bp = ws.bolt_path(bolt)
    if bp.exists():
        with open(bp, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = set_field(text, "6", "Decision", "`NEXT_BOLT`")
        text = set_field(text, "6", "Human Steering Notes", "")
        text = set_field(text, "6", "Approved By", f"`{approver}`")
        text = set_field(text, "6", "Recorded At", f"`{now_iso()}`")
        with open(bp, "w", encoding="utf-8") as fh:
            fh.write(text)
    state["bolt"] += 1
    fb = ws.artifact("human_feedback.md")
    if fb.exists():
        fb.unlink()
    state["bolt_base"] = bolt_base
    enter_stage(ws, state, "BUILD")
    save_state(ws, state)
    audit(ws, "TRANSITION", event="next-bolt", to="BUILD", bolt=state["bolt"],
          planned_bolts=planned, approved_by=approver)
    print(_trans_str("CHECK", "BUILD", f"build pass {state['bolt']:02d}"))
    emit_chained(ws, state, cfg, _trans_str("CHECK", "BUILD", f"build pass {state['bolt']:02d}"))

def cmd_steer(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    if state["stage"] not in {"CHECK"} and not state.get("circuit_broken"):
        die(
            f"command 'steer' is invalid in stage {state['stage']}. "
            f"Expected stage CHECK or circuit_broken.",
            EXIT_FAIL,
        )
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    feedback = (args.feedback or "").strip()
    if not feedback:
        die("steer: --feedback is required and must not be empty. "
            "Say what must change; use reset-breaker to retry as-is.", EXIT_FAIL)
    # A steer can be issued from a breaker-tripped REVIEW: restore first so the
    # bolt report is written to its real path, not left in .prumo/.sealed/.
    unseal_on_exit(ws, state)
    with open(ws.artifact("human_feedback.md"), "w", encoding="utf-8") as fh:
        fh.write(feedback + "\n")
    bolt = state["bolt"]
    bp = ws.bolt_path(bolt)
    if bp.exists():
        with open(bp, "r", encoding="utf-8") as fh:
            text = fh.read()
        text = set_field(text, "6", "Decision", "`STEER`")
        text = set_field(text, "6", "Human Steering Notes", feedback or "`NOT PROVIDED`")
        text = set_field(text, "6", "Approved By", f"`{approver}`")
        text = set_field(text, "6", "Recorded At", f"`{now_iso()}`")
        with open(bp, "w", encoding="utf-8") as fh:
            fh.write(text)
    breaker_was_tripped = state.get("circuit_broken", False)
    state["circuit_broken"] = False
    state["retries"] = 0
    enter_stage(ws, state, "BUILD")
    save_state(ws, state)
    audit(ws, "TRANSITION", event="steer", to="BUILD", breaker_cleared=breaker_was_tripped, approved_by=approver)
    print("steer -> Build (human_feedback.md written)")
    emit_chained(ws, state, cfg, "steer -> Build (human_feedback.md written)")


def cmd_reset_breaker(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    if not state.get("circuit_broken"):
        die("reset-breaker: circuit breaker is not tripped.", EXIT_FAIL)
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    unseal_on_exit(ws, state)
    state["circuit_broken"] = False
    state["retries"] = 0
    enter_stage(ws, state, "BUILD")
    save_state(ws, state)
    audit(ws, "TRANSITION", event="reset-breaker", to="BUILD", approved_by=approver)
    print("reset-breaker -> Build (last_error.txt kept)")
    emit_chained(ws, state, cfg, "reset-breaker -> Build (last_error.txt kept)")


REWORK_ROUTES = {"SPEC_APPROVAL": "SPEC"}




def cmd_rework(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    stage = state["stage"]
    if stage not in REWORK_ROUTES:
        allowed = ", ".join(sorted(REWORK_ROUTES))
        die(f"command 'rework' is invalid in stage {stage}. Valid stages: {allowed}.", EXIT_FAIL)
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    feedback = (args.feedback or "").strip()
    if not feedback:
        die("rework: --feedback is required and must not be empty. "
            "Say what is wrong so the worker knows what to fix.", EXIT_FAIL)
    target = REWORK_ROUTES[stage]
    outputs = ROLE_OUTPUTS[target][1]
    # No rework route leaves REVIEW today, but the restore is unconditional and
    # idempotent: any future route that does must not strand sealed files.
    unseal_on_exit(ws, state)
    with open(ws.artifact("human_feedback.md"), "w", encoding="utf-8") as fh:
        fh.write(feedback + "\n")
    enter_stage(ws, state, target)
    save_state(ws, state)
    audit(ws, "TRANSITION", event="rework", to=target, approved_by=approver)
    print(f"{stage_label(stage)} -> {stage_label(target)} (rework: rewrite {outputs} incorporating human_feedback.md)")
    emit_chained(ws, state, cfg,
                 f"{stage_label(stage)} -> {stage_label(target)} (rework: rewrite {outputs} incorporating human_feedback.md)")


def _clear_archived_loop_state(state):
    state["spec_hash"] = ""
    state["bolt_base"] = ""
    state["baseline"] = {}
    state["sealed_files"] = []


def _archive_loop_contract_files(ws, hist, command):
    """Move the loop artifact set into history, leaving unknown files behind."""
    if ws.artifacts_dir.exists():
        for name in list(ARTIFACT_FILES) + ["last_error.txt", "human_feedback.md"]:
            src = ws.artifact(name)
            if src.exists():
                shutil.move(str(src), str(hist / name))
        for dirname in ("bolts", "evidence"):
            src = ws.artifacts_dir / dirname
            if src.exists():
                shutil.move(str(src), str(hist / dirname))
        if ws.artifacts_dir.exists():
            for item in ws.artifacts_dir.iterdir():
                warn(
                    f"{command}: leaving non-contract artifact "
                    f"{item.relative_to(ws.repo_root)} out of the archive"
                )


def _archive_core_copies(ws, hist, command):
    """Copy the governing core into a loop archive. The live core stays live."""
    for src in (ws.core_md_path, ws.core_json_path):
        try:
            if src.exists():
                shutil.copy2(str(src), str(hist / src.name))
        except OSError as exc:
            sys.stderr.write(f"warning: {command}: could not archive {src.name} ({exc})\n")


# --------------------------------------------------------------------------- #
# drop archive representation and opt-in revert
# --------------------------------------------------------------------------- #

def _git_inside_work_tree(ws):
    """True when the repo root is inside a usable git work tree."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=ws.repo_root, capture_output=True, text=True,
        )
        return r.returncode == 0 and r.stdout.strip() == "true"
    except OSError:
        return False


def _git_untracked_non_prumo_paths(ws):
    """Untracked, non-ignored product paths, or None when git cannot report them."""
    if not _git_inside_work_tree(ws):
        return None
    try:
        r = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=ws.repo_root, capture_output=True, text=True,
        )
    except OSError:
        return None
    if r.returncode != 0:
        return None
    return sorted(
        p for p in r.stdout.split("\0")
        if p and p != ".prumo" and not p.startswith(".prumo/")
    )


def _drop_change_facts(ws, state):
    """Collect the git facts drop needs for archiving and ownership checks."""
    in_git = _git_inside_work_tree(ws)
    base = state.get("bolt_base", "")
    head = _git_head(ws) if in_git else ""
    changed = None
    if in_git and base:
        changed = _git_changed_paths(ws, base)
    allowed = _parse_bolt_allowed_files(ws, state["bolt"])
    out_of_scope = []
    if isinstance(changed, list):
        out_of_scope = [p for p in changed if not _path_allowed(p, allowed)]
    return {
        "in_git": in_git,
        "bolt": state["bolt"],
        "bolt_base": base,
        "head": head,
        "changed": changed,
        "allowed": allowed,
        "out_of_scope": out_of_scope,
    }


def _validate_drop_revert(ws, cfg, facts, force):
    """Validate the destructive half of drop. Returns overridden ambiguities.

    --force makes ambiguity explicit; it does not create a git boundary where
    none exists. Without bolt_base the only defined fallback is the current
    HEAD, which can revert uncommitted work but can never undo committed work
    from an unknown bolt start.
    """
    fatal = []
    ambiguous = []
    if not facts["in_git"]:
        fatal.append("git is unavailable, so no reversible product diff can be established")
    if not facts["bolt_base"]:
        if facts["head"]:
            ambiguous.append(
                "state.json has no bolt_base; a forced revert can use only the current HEAD "
                "as its boundary and cannot undo bolt work that was already committed"
            )
        else:
            fatal.append("state.json has no bolt_base and the repository has no HEAD commit")
    elif facts["changed"] is None:
        fatal.append("git cannot enumerate changes since the recorded bolt_base")
    if not cfg.get("scope_check", False):
        ambiguous.append("scope_check is disabled")
    if facts["out_of_scope"]:
        shown = ", ".join(facts["out_of_scope"][:8])
        if len(facts["out_of_scope"]) > 8:
            shown += f", and {len(facts['out_of_scope']) - 8} more"
        if facts.get("bolt"):
            scope = f"build pass {facts['bolt']:02d}'s declared scope"
        else:
            scope = "the current build pass scope"
        ambiguous.append(
            f"{len(facts['out_of_scope'])} changed path(s) fall outside {scope}: {shown}"
        )
    if fatal:
        die(
            "drop --revert: cannot establish a safe revert boundary: "
            + "; ".join(fatal)
            + ". Omit --revert to archive without touching product files.",
            EXIT_FAIL,
        )
    if ambiguous and not force:
        die(
            "drop --revert: refusing ambiguous ownership: "
            + "; ".join(ambiguous)
            + ". Re-run with --force only if you accept reverting every archived "
            "non-.prumo change from the available boundary, or omit --revert.",
            EXIT_FAIL,
        )
    for msg in ambiguous:
        warn(f"drop --revert: --force overriding ambiguous ownership: {msg}")
    return ambiguous


def _safe_repo_relative_path(path):
    """True for the normalized relative paths git is expected to emit."""
    if not path:
        return False
    p = PurePosixPath(path)
    if p.is_absolute():
        return False
    return all(part not in ("", ".", "..") for part in p.parts)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_product_diff_patch(ws, diff_base, out_path):
    """Write the tracked product diff since diff_base, excluding .prumo/."""
    cmd = [
        "git", "diff", "--binary", "--full-index", "--no-ext-diff",
        diff_base, "--", ".", ":(exclude).prumo",
    ]
    try:
        with open(out_path, "wb") as out:
            r = subprocess.run(
                cmd, cwd=ws.repo_root, stdout=out, stderr=subprocess.PIPE,
            )
    except OSError as exc:
        return str(exc)
    if r.returncode != 0:
        detail = r.stderr.decode("utf-8", errors="replace").strip()
        return detail or f"git diff exited {r.returncode}"
    return ""


def _copy_drop_untracked_files(ws, untracked, staging):
    """Copy untracked product files into the archive staging area.

    Git patches do not represent untracked files. Copies plus manifest hashes
    make them recoverable instead of silently absent from the drop archive.
    """
    copies = []
    errors = []
    files_root = staging / "dropped_files"
    for rel in untracked or []:
        if not _safe_repo_relative_path(rel):
            errors.append(f"{rel}: unsafe repository-relative path")
            continue
        src = ws.repo_root / rel
        dest = files_root / rel
        archive_path = f"dropped_files/{rel}"
        try:
            if src.is_symlink():
                target = os.readlink(src)
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(target, dest)
                copies.append({
                    "path": rel,
                    "archive_path": archive_path,
                    "type": "symlink",
                    "target": target,
                })
            elif src.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest, follow_symlinks=False)
                copies.append({
                    "path": rel,
                    "archive_path": archive_path,
                    "type": "file",
                    "bytes": dest.stat().st_size,
                    "sha256": _sha256_file(dest),
                })
            else:
                errors.append(f"{rel}: not a regular file or symlink")
        except OSError as exc:
            errors.append(f"{rel}: {exc}")
    return copies, errors


def _prepare_drop_representation(ws, state, planned, reason, approver, args, facts, ambiguities, staging):
    """Write dropped.patch, untracked-file copies, and dropped_manifest.json."""
    patch_path = staging / "dropped.patch"
    base = facts["bolt_base"]
    head = facts["head"]
    diff_base = base or head
    diff_base_source = "bolt_base" if base else ("head_fallback" if head else "none")
    notes = []

    if facts["in_git"] and diff_base:
        patch_error = _write_product_diff_patch(ws, diff_base, patch_path)
        if patch_error:
            raise RuntimeError(f"could not write dropped.patch: {patch_error}")
        if not base and head:
            notes.append(
                "bolt_base was missing; dropped.patch represents the diff against the "
                "current HEAD, not the original build-pass boundary"
            )
            warn(
                "drop: bolt_base is missing; dropped.patch represents the diff against "
                "the current HEAD, not the original build-pass boundary"
            )
    else:
        patch_path.write_bytes(b"")
        if not facts["in_git"]:
            notes.append("git was unavailable, so dropped.patch is empty")
            warn("drop: git is unavailable; dropped.patch is empty and untracked product files cannot be scanned")
        else:
            notes.append("neither bolt_base nor a HEAD commit was available, so dropped.patch is empty")
            warn("drop: neither bolt_base nor a HEAD commit is available; dropped.patch is empty")

    untracked = _git_untracked_non_prumo_paths(ws) if facts["in_git"] else None
    copies = []
    if untracked:
        copies, copy_errors = _copy_drop_untracked_files(ws, untracked, staging)
        if copy_errors:
            shown = "; ".join(copy_errors[:4])
            if len(copy_errors) > 4:
                shown += f"; and {len(copy_errors) - 4} more"
            raise RuntimeError(f"could not archive untracked product file(s): {shown}")
    if untracked is None:
        notes.append("git could not scan untracked product files")
        warn("drop: git could not scan untracked product files; the manifest records the scan as unavailable")

    changed_scan = "ok" if isinstance(facts["changed"], list) else "unavailable"
    untracked_scan = "ok" if isinstance(untracked, list) else "unavailable"
    manifest = {
        "format_version": 1,
        "created_at": now_iso(),
        "event": "drop-next" if args.next else "drop",
        "loop": state["loop"],
        "bolt": state["bolt"],
        "planned_bolts": planned,
        "reason": reason,
        "approved_by": approver,
        "bolt_base": base,
        "diff_base": diff_base,
        "diff_base_source": diff_base_source,
        "patch_file": "dropped.patch",
        "patch_bytes": patch_path.stat().st_size,
        "patch_sha256": _sha256_file(patch_path),
        "changed_path_scan": changed_scan,
        "changed_paths_since_bolt_base": facts["changed"] if isinstance(facts["changed"], list) else [],
        "allowed_bolt_files": facts["allowed"],
        "out_of_scope_paths": facts["out_of_scope"],
        "untracked_scan": untracked_scan,
        "untracked_paths": untracked if isinstance(untracked, list) else [],
        "untracked_files": copies,
        "revert": {
            "requested": bool(args.revert),
            "forced": bool(args.force and args.revert),
            "ambiguity_overrides": ambiguities,
        },
        "notes": notes,
    }
    manifest_path = staging / "dropped_manifest.json"
    with open(manifest_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return {
        "patch_path": patch_path,
        "manifest_path": manifest_path,
        "files_root": staging / "dropped_files",
        "untracked": untracked if isinstance(untracked, list) else [],
        "untracked_scan": untracked_scan,
        "diff_base": diff_base,
        "diff_base_source": diff_base_source,
    }


def _git_apply_reverse(ws, patch_path, check=False):
    """Reverse-apply a drop patch. Returns '' on success or an error string."""
    cmd = ["git", "apply", "--reverse"]
    if check:
        cmd.append("--check")
    cmd.append(str(patch_path))
    try:
        r = subprocess.run(cmd, cwd=ws.repo_root, capture_output=True, text=True)
    except OSError as exc:
        return str(exc)
    if r.returncode != 0:
        return r.stderr.strip() or f"git apply exited {r.returncode}"
    return ""


def _preflight_drop_untracked_deletions(ws, untracked):
    """Catch undeletable or type-changed untracked paths before archiving."""
    errors = []
    for rel in untracked:
        if not _safe_repo_relative_path(rel):
            errors.append(f"{rel}: unsafe repository-relative path")
            continue
        path = ws.repo_root / rel
        if not path.exists() and not path.is_symlink():
            continue  # already gone: deletion is a no-op
        if not (path.is_symlink() or path.is_file()):
            errors.append(f"{rel}: expected a file or symlink, not a directory/other object")
            continue
        parent = path.parent
        if not os.access(parent, os.W_OK | os.X_OK):
            errors.append(f"{rel}: parent directory is not writable")
    return errors


def _delete_drop_untracked_files(ws, untracked):
    """Delete only the exact untracked product paths captured in the archive."""
    errors = []
    for rel in untracked:
        if not _safe_repo_relative_path(rel):
            errors.append(f"{rel}: unsafe repository-relative path")
            continue
        path = ws.repo_root / rel
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.exists():
                errors.append(f"{rel}: expected a file or symlink, not a directory/other object")
        except OSError as exc:
            errors.append(f"{rel}: {exc}")
    return errors


def _mark_drop_revert_completed(ws, hist):
    """Enrich the already-complete archive after a successful destructive revert."""
    updates = {"revert_used": True, "revert_completed_at": now_iso()}
    for name in ("state.json", "dropped_manifest.json"):
        path = hist / name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if name == "dropped_manifest.json":
                data.setdefault("revert", {})["used"] = True
                data["revert"]["completed_at"] = updates["revert_completed_at"]
            else:
                data.update(updates)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
                fh.write("\n")
        except (OSError, json.JSONDecodeError) as exc:
            warn(f"drop: could not record revert completion in {path.relative_to(ws.repo_root)} ({exc})")


def cmd_drop(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, {"CHECK"}, "drop")
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    reason = (args.reason or "").strip()
    if not reason:
        die("drop: --reason is required and must not be empty. "
            "Say why this run is being discarded.", EXIT_FAIL)
    loop = state["loop"]
    bolt = state["bolt"]
    ts = now_iso()

    hist = ws.history_loop_dir(loop)
    if hist.exists():
        die(f"drop: {hist.relative_to(ws.repo_root)} already exists.", EXIT_FAIL)

    planned = _require_planned_contract(ws, state, "drop")
    facts = _drop_change_facts(ws, state)
    ambiguities = []
    if args.revert:
        ambiguities = _validate_drop_revert(ws, cfg, facts, args.force)
    elif args.force:
        warn("drop: --force has no effect without --revert")

    unseal_on_exit(ws, state)
    if state.get("sealed_files"):
        die(
            "drop: some review files could not be restored from "
            f"{_rel_to_root(ws, ws.sealed_dir)}; refusing to archive while they "
            "are still sealed (see the warning above).",
            EXIT_FAIL,
        )

    ws.tmp_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f"drop-loop-{loop:02d}-", dir=ws.tmp_dir))
    try:
        try:
            prepared = _prepare_drop_representation(
                ws, state, planned, reason, approver, args, facts, ambiguities, staging,
            )
        except RuntimeError as exc:
            die(f"drop: {exc}", EXIT_FAIL)

        if args.revert:
            if prepared["untracked_scan"] != "ok":
                die(
                    "drop --revert: git could not scan untracked product files; "
                    "ownership remains ambiguous even with --force. Omit --revert "
                    "to archive without touching product files.",
                    EXIT_FAIL,
                )
            if prepared["patch_path"].stat().st_size:
                check_error = _git_apply_reverse(ws, prepared["patch_path"], check=True)
                if check_error:
                    die(
                        "drop --revert: the archived product diff does not reverse-apply "
                        f"cleanly ({check_error}); nothing was archived or reverted. "
                        "Omit --revert to archive without touching product files.",
                        EXIT_FAIL,
                    )
            delete_preflight = _preflight_drop_untracked_deletions(ws, prepared["untracked"])
            if delete_preflight:
                shown = "; ".join(delete_preflight[:4])
                if len(delete_preflight) > 4:
                    shown += f"; and {len(delete_preflight) - 4} more"
                die(
                    "drop --revert: an archived untracked product file could not be "
                    f"deleted safely ({shown}); nothing was archived or reverted. "
                    "Omit --revert to archive without touching product files.",
                    EXIT_FAIL,
                )

        hist.mkdir(parents=True)
        shutil.move(str(prepared["patch_path"]), str(hist / "dropped.patch"))
        shutil.move(str(prepared["manifest_path"]), str(hist / "dropped_manifest.json"))
        if prepared["files_root"].exists():
            shutil.move(str(prepared["files_root"]), str(hist / "dropped_files"))

        bp = ws.bolt_path(bolt)
        if bp.exists():
            with open(bp, "r", encoding="utf-8") as fh:
                bolt_text = fh.read()
            bolt_text = set_field(bolt_text, "6", "Decision", "`DROP`")
            bolt_text = set_field(bolt_text, "6", "Human Steering Notes", reason)
            bolt_text = set_field(bolt_text, "6", "Approved By", f"`{approver}`")
            bolt_text = set_field(bolt_text, "6", "Recorded At", f"`{now_iso()}`")
            with open(bp, "w", encoding="utf-8") as fh:
                fh.write(bolt_text)

        _archive_loop_contract_files(ws, hist, "drop")

        archived_state = json.loads(json.dumps(state))
        archived_state["status"] = "DROPPED"
        archived_state["archived_at"] = ts
        archived_state["archived_by"] = approver
        archived_state["archive_event"] = "drop-next" if args.next else "drop"
        archived_state["planned_bolts"] = planned
        archived_state["drop_reason"] = reason
        archived_state["revert_requested"] = bool(args.revert)
        archived_state["revert_forced"] = bool(args.force and args.revert)
        archived_state["revert_used"] = False
        archived_state["revert_boundary"] = prepared["diff_base"]
        archived_state["revert_boundary_source"] = prepared["diff_base_source"]
        with open(hist / "state.json", "w", encoding="utf-8") as fh:
            json.dump(archived_state, fh, indent=2, sort_keys=True)
            fh.write("\n")

        _archive_core_copies(ws, hist, "drop")

        # The recoverable archive is complete at this point. Only now may the
        # explicitly requested destructive revert touch product files.
        if args.revert:
            patch_archive = hist / "dropped.patch"
            if patch_archive.stat().st_size:
                apply_error = _git_apply_reverse(ws, patch_archive)
                if apply_error:
                    die(
                        "drop: archive completed, but revert failed while reverse-applying "
                        f"the product diff ({apply_error}). Live state remains CHECK; "
                        f"inspect {hist.relative_to(ws.repo_root)} before retrying or repairing.",
                        EXIT_FAIL,
                    )
            delete_errors = _delete_drop_untracked_files(ws, prepared["untracked"])
            if delete_errors:
                shown = "; ".join(delete_errors[:4])
                if len(delete_errors) > 4:
                    shown += f"; and {len(delete_errors) - 4} more"
                die(
                    "drop: archive completed, but revert could not delete every archived "
                    f"untracked product file ({shown}). Live state remains CHECK; inspect "
                    f"{hist.relative_to(ws.repo_root)} before retrying or repairing.",
                    EXIT_FAIL,
                )
            _mark_drop_revert_completed(ws, hist)

        if args.next:
            state["loop"] = loop + 1
            state["stage"] = "SEED"
            state["bolt"] = 1
            state["retries"] = 0
            state["awaiting_human"] = True
            state["circuit_broken"] = False
            _clear_archived_loop_state(state)
            save_state(ws, state)
            seed_artifacts(ws, state["loop"])
            audit(ws, "TRANSITION", event="drop-next", to="SEED", loop=loop,
                  next_loop=state["loop"], bolt=bolt, planned_bolts=planned,
                  reason=reason, approved_by=approver, revert=bool(args.revert),
                  revert_forced=bool(args.force and args.revert))
            msg = _trans_str("CHECK", "SEED", f"run {state['loop']:02d}; run {loop:02d} dropped")
            print(msg)
            emit_chained(ws, state, cfg, msg)
        else:
            state["stage"] = "DONE"
            state["retries"] = 0
            state["awaiting_human"] = False
            state["circuit_broken"] = False
            _clear_archived_loop_state(state)
            save_state(ws, state)
            audit(ws, "TRANSITION", event="drop", to="DONE", loop=loop,
                  bolt=bolt, planned_bolts=planned, reason=reason,
                  approved_by=approver, revert=bool(args.revert),
                  revert_forced=bool(args.force and args.revert))
            msg = _trans_str("CHECK", "DONE", "run dropped")
            print(msg)
            emit_chained(ws, state, cfg, msg)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def cmd_close_loop(ws, args):
    check_worker_guard()
    state = load_state(ws)
    require_fresh_poll(ws, state)
    require_stage(state, {"CHECK"}, "close-loop")
    cfg = load_config(ws)
    approver = require_approver(ws, args, cfg)
    loop = state["loop"]
    bolt = state["bolt"]
    ts = now_iso()

    # 1. Refuse if history/loop_XX already exists (BEFORE editing anything)
    hist = ws.history_loop_dir(loop)
    if hist.exists():
        die(f"close-loop: {hist.relative_to(ws.repo_root)} already exists.", EXIT_FAIL)

    planned = _require_planned_contract(ws, state, "close-loop")
    if bolt < planned:
        remaining = planned - bolt
        die(
            f"close-loop: {remaining} planned build pass(es) remain after "
            f"build pass {bolt:02d} ({planned} planned). Closing is lawful only "
            "after the final planned build pass; use next-bolt, steer, or amend-spec.",
            EXIT_FAIL,
        )

    # A loop should never close while in REVIEW, but if it does, restore the
    # sealed files first: the archive below moves artifacts/ and would leave
    # anything still in .prumo/.sealed/ orphaned outside history.
    unseal_on_exit(ws, state)
    if state.get("sealed_files"):
        die(
            "close-loop: some review files could not be restored from "
            f"{_rel_to_root(ws, ws.sealed_dir)}; refusing to archive while they "
            "are still sealed (see the warning above).",
            EXIT_FAIL,
        )
    hist.mkdir(parents=True, exist_ok=True)

    close_notes = (args.notes or "").strip()
    bp = ws.bolt_path(bolt)
    if bp.exists():
        with open(bp, "r", encoding="utf-8") as fh:
            bolt_text = fh.read()
        bolt_text = set_field(bolt_text, "6", "Decision", "`CLOSE_LOOP`")
        bolt_text = set_field(
            bolt_text, "6", "Human Steering Notes", close_notes or "`NOT PROVIDED`"
        )
        bolt_text = set_field(bolt_text, "6", "Approved By", f"`{approver}`")
        bolt_text = set_field(bolt_text, "6", "Recorded At", f"`{now_iso()}`")
        with open(bp, "w", encoding="utf-8") as fh:
            fh.write(bolt_text)

    # Move the contract artifact set, bolt records, evidence logs, and the
    # machine's decision artifacts to history/loop_XX/. Unknown files are not
    # silently absorbed into the permanent record.
    _archive_loop_contract_files(ws, hist, "close-loop")

    # 4. Save state.json snapshot into archive, marked so a closed loop can
    # never be mistaken for a dropped one.
    archived_state = json.loads(json.dumps(state))
    archived_state["status"] = "CLOSED"
    archived_state["archived_at"] = ts
    archived_state["archived_by"] = approver
    archived_state["archive_event"] = "close-loop-next" if args.next else "close-loop"
    archived_state["planned_bolts"] = planned
    if close_notes:
        archived_state["close_notes"] = close_notes
    with open(hist / "state.json", "w", encoding="utf-8") as fh:
        json.dump(archived_state, fh, indent=2, sort_keys=True)
        fh.write("\n")

    # 4b. Archive the core that governed this loop (copy, never move: the
    # project keeps its core across loops). A workspace with no core closes
    # exactly as before.
    _archive_core_copies(ws, hist, "close-loop")

    if args.next:
        state["loop"] = loop + 1
        state["stage"] = "SEED"
        state["bolt"] = 1
        state["retries"] = 0
        state["awaiting_human"] = True
        state["circuit_broken"] = False
        _clear_archived_loop_state(state)
        save_state(ws, state)
        seed_artifacts(ws, state["loop"])
        audit(ws, "TRANSITION", event="close-loop-next", to="SEED", loop=loop,
              next_loop=state["loop"], bolt=bolt, planned_bolts=planned,
              approved_by=approver)
        print(_trans_str("CHECK", "SEED", f"run {state['loop']:02d}"))
        emit_chained(ws, state, cfg, _trans_str("CHECK", "SEED", f"run {state['loop']:02d}"))
    else:
        state["stage"] = "DONE"
        state["retries"] = 0
        state["awaiting_human"] = False
        state["circuit_broken"] = False
        _clear_archived_loop_state(state)
        save_state(ws, state)
        audit(ws, "TRANSITION", event="close-loop", to="DONE", loop=loop,
              bolt=bolt, planned_bolts=planned, approved_by=approver)
        print(_trans_str("CHECK", "DONE"))
        emit_chained(ws, state, cfg, _trans_str("CHECK", "DONE"))


# --------------------------------------------------------------------------- #
# Dashboard — a live, read-only HTML page tracking the loop
# --------------------------------------------------------------------------- #

# The page reloads itself so the user can watch the run without refreshing by
# hand. While the machine is acting (worker stages, GATE) a short interval keeps
# it feeling live; while the machine waits on a human (or is done) nothing
# changes until the user acts elsewhere, so a slow self-correction suffices —
# and every reload is one the user is less likely to notice.
_DASHBOARD_REFRESH_ACTING_SEC = 5
_DASHBOARD_REFRESH_WAITING_SEC = 15

# Inline scroll restoration: a meta-refresh reload is a navigation and would
# otherwise snap the reader back to the top, which makes the glossary useless.
# Progressive enhancement only — the page is complete without it.
_DASHBOARD_SCROLL_JS = (
    "<script>\n"
    'addEventListener("load",function(){'
    'scrollTo(0,+sessionStorage.getItem("prumo-dash-y")||0)});\n'
    'addEventListener("scroll",function(){'
    'sessionStorage.setItem("prumo-dash-y",scrollY)},{passive:true});\n'
    "</script>\n"
)

_DASHBOARD_GLOSSARY = (
    ("The shape of a run", (
        ("run", "one full journey through the eight stages, from seed to close. When it "
                "ends it is archived, and the next run reseeds. The machine's tokens call "
                "it a loop."),
        ("stage", "where the run is right now. Stages never skip and never reorder: Seed, "
                  "Spec, Spec approval, Build, Gate, Review, Check, Done."),
        ("build pass", "one unit of contracted work inside a run — what the builder builds, "
                       "the gate checks, and the reviewer reviews. A run is one or more "
                       "planned build passes. Tokens and file names call it a bolt."),
        ("attempt", "which try the current build pass is on, within the retry budget. A "
                    "failed gate or a blocked review consumes one; exhausting the budget "
                    "trips the circuit breaker."),
    )),
    ("Who acts", (
        ("human checkpoint ◎", "a stage where the machine stops and waits: Seed, Spec "
                               "approval, and Check. Nothing proceeds without a recorded "
                               "human decision."),
        ("worker stage ▸", "a stage where one isolated worker sub-session does the work: the "
                           "specifier drafts the spec, the builder builds it, the reviewer "
                           "reviews it. Workers write only their own artifact and can never "
                           "drive the machine."),
        ("gate ⚙", "the deterministic check with no judgment in it: the frozen spec must be "
                   "untouched, the diff must stay inside the pass's file scope, and the "
                   "configured lint, test, and build commands must pass."),
        ("Done", "terminal: the run is archived under .prumo/history/ and the machine stops."),
    )),
    ("Protections working underneath", (
        ("spec freeze", "at approval the spec is hashed (SHA-256) and the hash is verified "
                        "before every gate. Editing the frozen spec fails the run with "
                        "exit 2 — changing it lawfully takes amend-spec."),
        ("spec hash", "the first characters of that hash, shown so you can see which "
                      "contract this run is bound to."),
        ("sealed evidence", "during Review the evidence log and the bolt report are "
                            "physically moved into .prumo/.sealed/, so the reviewer cannot "
                            "read how the build went or what the builder claimed. They "
                            "return unaltered once the review is in."),
        ("blind review", "the reviewer sees exactly three things: the frozen spec, the git "
                         "diff since the pass began, and the untracked files. Not the "
                         "evidence, not the build logs, not the builder's claims."),
        ("circuit breaker", "the retry budget is exhausted. The machine refuses to continue "
                            "until a human steers or resets it — it will not quietly retry "
                            "forever."),
        ("audit log", "every decision and transition, hash-chained so later edits show. "
                      "doctor verifies the chain; the decision log above is its friendly "
                      "rendering."),
        ("approver", "the human name stamped on every approval. The machine rejects "
                     "AI-looking names — decisions need a person behind them."),
    )),
    ("The documents of a run", (
        ("seed", "the run's input document, written in the seed interview: what this run "
                 "cuts toward the core, who it is for, the references with their why, the "
                 "constraints, and the observable outcome that decides whether shipping it "
                 "was worth it."),
        ("spec", "the build contract the specifier writes from the seed: objective "
                 "acceptance criteria, the file scope of every planned build pass, and the "
                 "gate commands. Frozen at approval — editing it afterwards fails the gate."),
        ("evidence", "the builder's proof log: what was built, which commands ran, and what "
                     "they output. One of the two files sealed away during review."),
        ("bolt report", "the builder's own account of the build pass — what it claims to "
                        "have done. The other file sealed away during review, so the "
                        "reviewer audits the work, not the claims."),
        ("review", "the blind reviewer's verdict on one build pass: APPROVED, or BLOCKED "
                   "with the findings the next attempt must fix."),
    )),
    ("The words of decisions", (
        ("next-bolt", "accept this build pass and start the next planned one."),
        ("steer", "send the pass back to the builder with your feedback instead of "
                  "accepting it."),
        ("amend-spec", "change the frozen contract mid-run, with a recorded reason — the "
                       "lawful way to widen or narrow the work."),
        ("close-loop", "accept the finished run and archive it; --next reseeds the "
                       "following run."),
        ("drop", "discard the run. Everything is archived first — artifacts, a patch of "
                 "the work, a manifest — and product files stay untouched unless --revert "
                 "is explicitly added."),
    )),
    ("The core", (
        ("project core", "the project's innermost ring: what it is about, what it solves, "
                         "what survives every cut, and its inspirations with the why. Owned "
                         "by the human, never by workers."),
        ("North Star", "the core plus this run's goal, injected into every worker prompt, "
                       "so no worker ever builds without knowing what the work serves."),
    )),
)

_DASHBOARD_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  font: 15px/1.6 ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  margin: 0 auto; padding: 2rem 1.5rem 4rem; max-width: 58rem;
  background: #faf9f7; color: #21201c;
}
h1 { font-size: 1.15rem; margin: 0 0 .2rem; letter-spacing: .02em; }
h2 { font-size: .8rem; margin: 2.2rem 0 .8rem; text-transform: uppercase;
     letter-spacing: .12em; color: #6b675f; }
.sub { color: #6b675f; font-size: .85rem; margin: 0; }
.badge { display: inline-block; padding: .05rem .5rem; border-radius: .6rem;
         font-size: .75rem; vertical-align: middle; }
.badge.breaker { background: #b3402f; color: #fff; }
.badge.done { background: #2f7d4f; color: #fff; }
.badge.loop { background: #e8e5df; color: #21201c; }
.path { display: flex; flex-wrap: wrap; gap: .35rem; margin: 1rem 0 0; }
.chip { padding: .18rem .55rem; border-radius: .5rem; font-size: .78rem;
        border: 1px solid #d8d4cc; background: #fff; color: #6b675f; }
.chip.human { border-style: solid; }
.chip.current { background: #21201c; color: #faf9f7; border-color: #21201c; font-weight: 700; }
.chip.done { color: #9a958c; border-color: #e8e5df; background: #f3f1ec;
             text-decoration: line-through; }
.chip.worker::before { content: "\\25B8 "; }
.chip.human::before { content: "\\25CE "; }
.chip.gate::before { content: "\\2699 "; }
.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr));
         gap: .6rem; margin: 0; padding: 0; list-style: none; }
.facts li { background: #fff; border: 1px solid #e8e5df; border-radius: .5rem;
            padding: .5rem .7rem; }
.facts .k { display: block; font-size: .7rem; text-transform: uppercase;
            letter-spacing: .1em; color: #9a958c; }
.directive { background: #21201c; color: #faf9f7; border-radius: .5rem;
             padding: .8rem 1rem; font-size: .95rem; overflow-wrap: anywhere; }
.q { background: #fff; border: 1px solid #d8d4cc; border-radius: .5rem;
     padding: 1rem 1.2rem; }
.q .text { font-size: 1.02rem; margin: 0 0 .4rem; }
.q .purpose { color: #6b675f; margin: 0 0 .8rem; }
.q .purpose::before { content: "why: "; font-weight: 700; }
.q .defect { color: #b3402f; margin: 0 0 .8rem; }
ol.opts { margin: 0; padding-left: 1.4rem; }
ol.opts li { margin: .55rem 0; }
ol.opts .desc { display: block; color: #6b675f; font-size: .88rem; }
ol.opts .cmd { display: block; font-size: .8rem; color: #9a958c;
               overflow-wrap: anywhere; }
ol.opts .rec { font-weight: 700; }
ol.opts .rec::after { content: " \\2014 recommended"; font-weight: 400;
                      color: #2f7d4f; font-size: .8rem; }
table.log { border-collapse: collapse; width: 100%; font-size: .85rem; }
table.log td { border-top: 1px solid #e8e5df; padding: .45rem .6rem;
               vertical-align: top; }
table.log td.when { color: #9a958c; white-space: nowrap; width: 8.5rem; }
table.log td.meta { color: #6b675f; font-size: .8rem; width: 40%; }
.err { background: #f6e7e4; border: 1px solid #d8b3ac; color: #7c2d21;
       border-radius: .5rem; padding: 1rem; }
footer { margin-top: 3rem; color: #9a958c; font-size: .75rem; }
h3.ggrp { font-size: .72rem; text-transform: uppercase; letter-spacing: .1em;
          color: #9a958c; margin: 1.1rem 0 .3rem; }
dl.gloss { margin: 0; }
dl.gloss dt { font-weight: 700; font-size: .85rem; margin-top: .55rem; }
dl.gloss dd { margin: .05rem 0 .2rem; padding-left: 1rem; color: #4a4740;
              font-size: .85rem; }
"""

# Friendly renderings of audit TRANSITION events for the decision log.
_AUDIT_ROW_EVENTS = {
    "seed": "Seed approved — specification begins",
    "approve-spec": "Spec approved and frozen — build begins",
    "amend-spec": "Spec amended mid-build",
    "gate-pass": "Gate passed — review begins",
    "next-bolt": "Next build pass",
    "steer": "Build pass steered with feedback",
    "rework": "Sent back for rework",
    "close-loop": "Run closed",
    "close-loop-next": "Run closed — next run started",
    "drop": "Run dropped",
    "drop-next": "Run dropped — next run started",
    "advance": "Worker output accepted",
    "reset-breaker": "Circuit breaker reset",
    "fail": "Attempt failed",
    "CORE_UPDATED": "Project core updated",
    "SPEC_AMENDED": "Frozen spec amended",
    "CORE_INIT": "Core file created from template",
}


def _load_state_raw(ws):
    """Read state.json for display. Returns (state_or_None, error_message)."""
    try:
        return json.loads(ws.state_path.read_text(encoding="utf-8")), ""
    except FileNotFoundError:
        return None, "state.json not found — run 'python .prumo/prumo.py init' first."
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"state.json could not be read: {exc}"


def _load_config_raw(ws):
    """Read config.json for display. Returns a dict, {} when unreadable."""
    try:
        data = json.loads(ws.config_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}



def _split_audit_line(line):
    """Split an audit line on unquoted pipes, preserving pipes inside JSON strings."""
    parts = []
    buf = []
    in_string = False
    escaped = False
    for ch in line:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_string:
            buf.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            buf.append(ch)
            continue
        if ch == "|" and not in_string:
            parts.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf).strip())
    return parts


def _audit_rows(ws, limit=60):
    """Parse audit.log into human-readable decision rows, newest first.

    Only the events a steering human cares about: transitions (what was
    decided, by whom, where it sent the machine), core updates, spec
    amendments. Gate, plugin and worker-run noise is skipped. Read-only
    and total: an unreadable log yields an empty list.
    """
    keep = {"TRANSITION", "CORE_UPDATED", "SPEC_AMENDED", "CORE_INIT"}
    rows = []
    try:
        lines = ws.audit_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return rows
    for ln in lines:
        parts = _split_audit_line(ln)
        if len(parts) < 2:
            continue
        event = parts[1]
        if event not in keep:
            continue
        kv = {}
        for p in parts[2:]:
            if "=" in p and not p.startswith("h="):
                k, _, v = p.partition("=")
                # audit quotes values with whitespace (json.dumps); the page
                # shows the human the value, not the storage format
                if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                    try:
                        v = json.loads(v)
                    except json.JSONDecodeError:
                        v = v.strip('"')
                kv[k] = v
        m = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", parts[0])
        when = f"{m.group(1)} {m.group(2)} UTC" if m else parts[0]
        evt = kv.get("event", "")
        if evt in _AUDIT_ROW_EVENTS:
            desc = _AUDIT_ROW_EVENTS[evt]
        elif event in _AUDIT_ROW_EVENTS:
            desc = _AUDIT_ROW_EVENTS[event]
        else:
            desc = evt or event
        rows.append({"when": when, "desc": desc, "meta": kv})
    rows.reverse()
    return rows[:limit]


def _dashboard_question(ws, state, cfg):
    """The current question for the page, or None. Never raises."""
    try:
        if state.get("circuit_broken"):
            return _breaker_question(ws, state)
        if state.get("stage") in WAIT_HUMAN_STAGES:
            q, _artifacts = compute_question(ws, state, cfg)
            return q
    except Exception:
        return None
    return None


def _dashboard_directive(ws, state, cfg):
    """The one-line pending directive for the page, or ''. Never raises."""
    try:
        return _one_line_directive(ws, state, cfg)
    except Exception:
        return ""


def _stage_kind(stage):
    if stage in WAIT_HUMAN_STAGES or stage == "DONE":
        return "human"
    if stage == "GATE":
        return "gate"
    if stage in ROLE_OUTPUTS:
        return "worker"
    return ""


def _render_dashboard(ws):
    """Render the dashboard page as HTML. Read-only and total."""
    esc = _html.escape
    state, state_err = _load_state_raw(ws)
    cfg = _load_config_raw(ws)
    generated = now_iso()[:19].replace("T", " ") + " UTC"

    acting = bool(state) and state.get("stage") in (set(WORKER_STAGES) | {"GATE"}) \
        and not state.get("circuit_broken")
    refresh = _DASHBOARD_REFRESH_ACTING_SEC if acting else _DASHBOARD_REFRESH_WAITING_SEC

    head = (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<meta http-equiv=\"refresh\" content=\"{refresh}\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>Prumo — {esc(str(cfg.get('project_name') or 'project'))}</title>\n"
        f"<style>{_DASHBOARD_CSS}</style>\n"
        f"{_DASHBOARD_SCROLL_JS}</head>\n<body>\n"
    )

    if state is None:
        return (
            head
            + "<h1>Prumo dashboard</h1>\n"
            f"<div class=\"err\">{esc(state_err)}</div>\n"
            + f"<footer>generated {esc(generated)} · read-only · "
              "python .prumo/prumo.py dashboard</footer>\n</body>\n</html>\n"
        )

    stage = state.get("stage", "?")
    loop = state.get("loop", 0)
    breaker = bool(state.get("circuit_broken"))

    # header ------------------------------------------------------------
    badges = [f'<span class="badge loop">run {loop:02d}</span>']
    if breaker:
        badges.append('<span class="badge breaker">circuit breaker tripped</span>')
    if stage == "DONE":
        badges.append('<span class="badge done">run complete</span>')
    body = [
        f"<h1>Prumo — {esc(str(cfg.get('project_name') or 'project'))}</h1>",
        f"<p class=\"sub\">{' '.join(badges)}</p>",
        f"<p class=\"sub\">generated {esc(generated)} · read-only page</p>",
    ]

    # stage stepper --------------------------------------------------------
    try:
        cur_idx = STAGE_ORDER.index(stage)
    except ValueError:
        cur_idx = -1
    chips = []
    for i, s in enumerate(STAGE_ORDER):
        cls = ["chip", _stage_kind(s)]
        if i == cur_idx:
            cls.append("current")
        elif cur_idx >= 0 and i < cur_idx:
            cls.append("done")
        chips.append(f'<span class="{" ".join(c for c in cls if c)}">{esc(stage_label(s))}</span>')
    body += ["<h2>Where the run is</h2>",
             '<div class="path">' + "\n".join(chips) + "</div>",
             '<p class="sub">◎ human checkpoints · ▸ worker stages '
             '· ⚙ local gate</p>']

    # key facts ------------------------------------------------------------
    spec_hash = str(state.get("spec_hash", ""))[:12] or "none"
    try:
        max_r = int(cfg.get("max_retries", 0))
    except (TypeError, ValueError):
        max_r = 0
    planned = frozen_planned_bolt_count(ws, state)
    bolt_fact = (f"{state.get('bolt', 0):02d} of {planned:02d}" if planned
                 else f"{state.get('bolt', 0):02d}")
    facts = [
        ("stage", f"{stage_label(stage)} ({cur_idx + 1}/{len(STAGE_ORDER)})" if cur_idx >= 0 else stage_label(stage)),
        ("build pass", bolt_fact),
        ("attempt", f"{state.get('retries', 0) + 1} of {max_r + 1}"),
        ("circuit breaker", "TRIPPED" if breaker else "ok"),
        ("spec hash", spec_hash),
    ]
    facts_html = "".join(
        f"<li><span class=\"k\">{esc(k)}</span>{esc(str(v))}</li>" for k, v in facts
    )
    body += ["<h2>Key facts</h2>", f"<ul class=\"facts\">{facts_html}</ul>"]

    # pending directive ----------------------------------------------------
    directive = _dashboard_directive(ws, state, cfg)
    if directive:
        body += ["<h2>Pending</h2>",
                 f"<div class=\"directive\">{esc(directive)}</div>"]

    # this loop is cutting toward -------------------------------------------
    seed_text = _north_star_seed_text(ws)
    goal = _seed_scalar(seed_text, "2", "Core Problem / Goal") if seed_text else ""
    lines = []
    if goal:
        lines.append(f"<p class=\"sub\">{esc(goal)}</p>")
    if lines:
        body += ["<h2>This run is cutting toward</h2>"] + lines

    # current question ------------------------------------------------------
    q = _dashboard_question(ws, state, cfg)
    if q:
        q_html = ['<div class="q">',
                  f'<p class="text">{esc(q.get("text", ""))}</p>']
        purpose = (q.get("purpose") or "").strip()
        if purpose:
            q_html.append(f'<p class="purpose">{esc(purpose)}</p>')
        if q.get("defect"):
            q_html.append(
                f'<p class="defect">Defect: {esc(q["defect"])} — '
                "the answer is already responded; only the remedy below is lawful.</p>"
            )
        opts_html = ['<ol class="opts">']
        for opt in q.get("options") or []:
            rec = " rec" if opt.get("recommended") else ""
            opts_html.append(f"<li class=\"opt{rec}\">{esc(opt.get('label', ''))}")
            desc = opt.get("description") or ""
            if desc:
                opts_html.append(f'<span class="desc">{esc(desc)}</span>')
            cmd = _resolve_placeholders(opt.get("command"))
            if cmd:
                opts_html.append(f'<span class="cmd">run: {esc(cmd)}</span>')
            opts_html.append("</li>")
        opts_html.append("</ol>")
        q_html += opts_html + ["</div>"]
        body += ["<h2>The question on your desk</h2>"] + q_html

    # decision log ------------------------------------------------------------
    rows = _audit_rows(ws)
    if rows:
        trs = []
        for row in rows:
            meta_bits = []
            kv = row["meta"]
            key_labels = {"approved_by": "approved by", "reason": "reason",
                          "bolt": "build pass", "planned_bolts": "planned build passes",
                          "to": "to", "loop": "run", "next_loop": "next run"}
            for key, label in key_labels.items():
                if kv.get(key):
                    value = kv[key]
                    if key == "to":
                        value = stage_label(value)
                    meta_bits.append(f"{label}: {esc(str(value))}")
            meta = " · ".join(meta_bits)
            trs.append(
                f"<tr><td class=\"when\">{esc(row['when'])}</td>"
                f"<td>{esc(row['desc'])}</td>"
                f"<td class=\"meta\">{meta}</td></tr>"
            )
        body += ["<h2>How you got here — decisions, newest first</h2>",
                 '<table class="log">',
                 "<tr><th></th><th></th><th></th></tr>" + "\n".join(trs) + "</table>"]
    else:
        body += ["<h2>How you got here</h2>",
                 '<p class="sub">no decisions recorded yet (audit.log empty)</p>']

    # glossary ------------------------------------------------------------
    gloss_html = []
    for group, entries in _DASHBOARD_GLOSSARY:
        items = "".join(
            f"<dt>{esc(term)}</dt><dd>{esc(defn)}</dd>" for term, defn in entries
        )
        gloss_html.append(
            f'<h3 class="ggrp">{esc(group)}</h3><dl class="gloss">{items}</dl>'
        )
    body += ["<h2>Words the machine uses — a glossary</h2>"] + gloss_html

    body += [
        f"<footer>generated {esc(generated)} · read-only · auto-refresh every "
        f"{refresh}s · python .prumo/prumo.py dashboard</footer>",
        "</body>\n</html>\n",
    ]
    return head + "\n".join(body)


class _DashboardHandler(http.server.BaseHTTPRequestHandler):
    """Serves the dashboard. Read-only: every GET re-renders from live files."""

    ws = None

    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        try:
            page = _render_dashboard(self.ws)
        except Exception as exc:  # total: a render bug must not 500 the page
            page = (
                "<!doctype html><meta charset=\"utf-8\">"
                "<title>Prumo</title><body style=\"font-family:monospace;padding:2rem\">"
                "<h1>Prumo dashboard</h1>"
                f"<p>The page could not be rendered:</p><pre>{_html.escape(str(exc))}</pre>"
                "</body>"
            )
        body = page.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # keep the serving console quiet
        pass


def make_dashboard_server(ws, host, port):
    """Bind a read-only dashboard server. Returns the ThreadingHTTPServer."""
    handler = type("BoundDashboardHandler", (_DashboardHandler,), {"ws": ws})
    return http.server.ThreadingHTTPServer((host, port), handler)


def cmd_dashboard(ws, args):
    # read-only, like status and doctor: allowed in worker mode
    try:
        srv = make_dashboard_server(ws, args.host, args.port)
    except OSError as exc:
        die(f"dashboard: cannot listen on {args.host}:{args.port} ({exc}) — "
            "is the port taken? Try --port.", EXIT_FAIL)
    url = f"http://{args.host}:{srv.server_address[1]}/"
    print(f"Prumo dashboard serving at {url} (read-only; Ctrl-C stops it)")
    if not args.no_open:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        print("dashboard stopped")


# --------------------------------------------------------------------------- #
# Argument parser
# --------------------------------------------------------------------------- #


def build_parser():
    p = argparse.ArgumentParser(prog="prumo.py", description="Prumo CLI")
    p.add_argument("--root", help="Override the .prumo workspace location.")
    sub = p.add_subparsers(dest="command")

    def chain_json(parser):
        parser.add_argument(
            "--json", action="store_true",
            help="After a successful transition, also print the next directive as JSON.",
        )
        return parser

    sub.add_parser("init", help="Initialize the .prumo workspace.")
    sub.add_parser("status", help="Print current state summary.")
    s = sub.add_parser("next", help="Print the next orchestrator directive.")
    s.add_argument("--json", action="store_true", help="Emit machine-readable JSON for orchestrators.")
    s = chain_json(sub.add_parser("rework", help="Send work back to the worker stage with feedback."))
    s.add_argument("--feedback", default="")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    chain_json(sub.add_parser("advance", help="Validate artifacts and transition state."))
    s = chain_json(sub.add_parser(
        "run-worker",
        help="OPTIONAL, off by default: run the configured headless worker, then advance.",
    ))
    s.add_argument("--timeout", type=int, default=None, metavar="SECONDS",
                   help="Kill the worker after this many seconds (default: gate_timeout_sec, else 1800).")
    chain_json(sub.add_parser("gate", help="Run spec hash check, gates, and plugins."))
    s = chain_json(sub.add_parser("seed", help=_trans_str("SEED", "SPEC") + "."))
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("approve-spec", help=_trans_str("SPEC_APPROVAL", "BUILD") + "."))
    s.add_argument("--notes", default="")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("amend-spec", help="Amend the frozen spec mid-build."))
    s.add_argument("--reason", default="", help="Why the frozen contract must change.")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("next-bolt", help=_trans_str("CHECK", "BUILD") + " (next build pass)."))
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("steer", help="Write human_feedback.md -> BUILD."))
    s.add_argument("--feedback", default="")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("reset-breaker", help="Clear circuit breaker -> BUILD."))
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("close-loop", help="Archive the run and reseed or finish."))
    s.add_argument("--next", action="store_true")
    s.add_argument("--notes", default="")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    s = chain_json(sub.add_parser("drop", help="Archive the run as dropped and reseed or finish."))
    s.add_argument("--next", action="store_true")
    s.add_argument("--reason", default="", help="Why this run is being discarded.")
    s.add_argument("--revert", action="store_true",
                   help="After archiving, reverse product changes from the available bolt boundary.")
    s.add_argument("--force", action="store_true",
                   help="With --revert, explicitly override ambiguous ownership.")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    sub.add_parser("doctor", help="Run health checks on the workspace.")
    s = sub.add_parser("dashboard", help="Serve a live HTML page tracking this loop (read-only).")
    s.add_argument("--port", type=int, default=8765, help="Port to listen on (default 8765).")
    s.add_argument("--host", default="127.0.0.1", help="Address to bind (default 127.0.0.1).")
    s.add_argument("--no-open", dest="no_open", action="store_true", help="Do not open the browser automatically.")
    sub.add_parser("gates", help="Suggest lint/test/build gate commands for this repo (read-only).")
    s = chain_json(sub.add_parser("core", help="Validate the project core, or render core.md from core.json."))
    s.add_argument("--check", action="store_true", help="Validate .prumo/core.json and .prumo/core.md (the default).")
    s.add_argument("--init", action="store_true", help="Create .prumo/core.json from the template.")
    s.add_argument("--render-md", dest="render_md", action="store_true", help="Stamp approval and render core.md.")
    s.add_argument("--approved-by", default=None, dest="approved_by")
    return p


COMMANDS = {
    "init": cmd_init,
    "status": cmd_status,
    "rework": cmd_rework,
    "doctor": cmd_doctor,
    "gates": cmd_gates,
    "dashboard": cmd_dashboard,
    "next": cmd_next,
    "advance": cmd_advance,
    "run-worker": cmd_run_worker,
    "gate": cmd_gate,
    "seed": cmd_seed,
    "approve-spec": cmd_approve_spec,
    "amend-spec": cmd_amend_spec,
    "next-bolt": cmd_next_bolt,
    "steer": cmd_steer,
    "reset-breaker": cmd_reset_breaker,
    "close-loop": cmd_close_loop,
    "drop": cmd_drop,
    "core": cmd_core,
}

def main(argv=None):
    global _ARGS
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        sys.exit(EXIT_FAIL)
    _ARGS = args
    ws = Workspace(args.root)
    COMMANDS[args.command](ws, args)


if __name__ == "__main__":
    main()
