#!/usr/bin/env python3
"""Prumo installer CLI.

Copies the core tooling, templates, and starter config into a target repository.
Standard-library only. Ships inside the `prumo-ai` pip package; the payload
it embeds lives in prumo/payload/.
"""

import argparse
import importlib.util
import json
import shutil
import stat
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

from prumo import __version__

PAYLOAD = files("prumo") / "payload"

CORE_DIR = PAYLOAD / "core"
PLUGINS_DIR = PAYLOAD / "plugins"
TEMPLATES_DIR = PAYLOAD / "templates"
ARTIFACT_TEMPLATES = TEMPLATES_DIR / "artifacts"

ARTIFACT_FILES = [
    "00_seed.md", "01_spec.md", "02_evidence.md", "03_review.md",
]

# The 2.0 machine has exactly three worker roles, and the payload ships exactly
# these profiles. Keep this list explicit so a removed role can never reappear
# in a new workspace by accident.
AGENT_PROFILE_FILES = [
    "prumo-specifier.md", "prumo-builder.md", "prumo-reviewer.md",
]


def load_default_config():
    """Load DEFAULT_CONFIG from payload/core/prumo.py via importlib (single source of truth)."""
    loops_path = str(CORE_DIR / "prumo.py")
    spec = importlib.util.spec_from_file_location("loops_core", loops_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.DEFAULT_CONFIG


def copy_file(src, dest, executable=False, overwrite=False):
    """Copy a payload resource to dest. Reads via importlib-resources traversables,
    so it works from an extracted wheel exactly as from a source checkout."""
    if dest.exists() and not overwrite:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(src.read_bytes())
    if executable:
        st = dest.stat()
        dest.chmod(st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return True


def refresh_tooling(target):
    """Always refresh the tooling files (prumo.py, schema, plugin, templates)."""
    loops_dest = target / ".prumo" / "prumo.py"
    copy_file(CORE_DIR / "prumo.py", loops_dest, executable=True, overwrite=True)

    schema_dest = target / ".prumo" / "config.schema.json"
    copy_file(CORE_DIR / "config.schema.json", schema_dest, overwrite=True)

    core_schema_dest = target / ".prumo" / "core.schema.json"
    copy_file(CORE_DIR / "core.schema.json", core_schema_dest, overwrite=True)

    plugin_dest = target / ".prumo" / "plugins" / "web_visual.py"
    copy_file(PLUGINS_DIR / "web_visual.py", plugin_dest, overwrite=True)

    # artifact templates -> .prumo/templates/artifacts/ (NOT bolt_template.md)
    tpl_dest_dir = target / ".prumo" / "templates" / "artifacts"
    tpl_dest_dir.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACT_FILES:
        src = ARTIFACT_TEMPLATES / name
        if src.is_file():
            copy_file(src, tpl_dest_dir / name, overwrite=True)

    # bolt_template.md -> .prumo/templates/bolt_template.md (per spec, NOT under artifacts/)
    bolt_tpl_dest = target / ".prumo" / "templates" / "bolt_template.md"
    copy_file(ARTIFACT_TEMPLATES / "bolt_template.md", bolt_tpl_dest, overwrite=True)

    # style_guide.md -> .prumo/templates/style_guide.md (always refreshed)
    style_src = TEMPLATES_DIR / "style_guide.md"
    if style_src.is_file():
        copy_file(style_src, target / ".prumo" / "templates" / "style_guide.md", overwrite=True)

    # core.md / core.json -> .prumo/templates/ (always refreshed)
    for name in ("core.md", "core.json"):
        src = TEMPLATES_DIR / name
        if src.is_file():
            copy_file(src, target / ".prumo" / "templates" / name, overwrite=True)


def write_config(target, force):
    """Write config.json from DEFAULT_CONFIG, only when missing or --force."""
    dest = target / ".prumo" / "config.json"
    if dest.exists() and not force:
        return False
    cfg = load_default_config()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return True


PRUMO_BLOCK_BEGIN = "<!-- PRUMO:BEGIN -->"
PRUMO_BLOCK_END = "<!-- PRUMO:END -->"


def install_agents_block(target):
    """Install the Prumo protocol into the target's AGENTS.md as a managed block.

    The block is appended to an existing AGENTS.md, replaced in place if already
    present, or a fresh AGENTS.md is created when none exists.
    """
    agents_src = TEMPLATES_DIR / "AGENTS.md"
    block_inner = agents_src.read_text(encoding="utf-8").strip()
    block = f"{PRUMO_BLOCK_BEGIN}\n\n{block_inner}\n\n{PRUMO_BLOCK_END}"
    dest = target / "AGENTS.md"
    if not dest.exists():
        dest.write_text(block + "\n", encoding="utf-8")
        return "created"
    text = dest.read_text(encoding="utf-8")
    begin = text.find(PRUMO_BLOCK_BEGIN)
    end = text.find(PRUMO_BLOCK_END)
    if begin != -1 and end != -1 and end > begin:
        end += len(PRUMO_BLOCK_END)
        new_text = text[:begin] + block + text[end:]
        if new_text != text:
            dest.write_text(new_text, encoding="utf-8")
            return "replaced"
        return "unchanged"
    sep = "" if text.endswith("\n\n") or not text.strip() else "\n\n"
    dest.write_text(text + sep + block + "\n", encoding="utf-8")
    return "appended"


def merge_hooks_json(target):
    """Merge Prumo hook entries into the target's .devin/hooks.v1.json.

    Existing non-Prumo entries are preserved; Prumo entries already present are
    not duplicated. Returns the merged config.
    """
    tpl_path = TEMPLATES_DIR / "devin" / "hooks.v1.json"
    tpl = json.loads(tpl_path.read_text(encoding="utf-8"))
    dest = target / ".devin" / "hooks.v1.json"
    if dest.exists():
        try:
            with open(dest, "r", encoding="utf-8") as fh:
                existing = json.load(fh)
        except (json.JSONDecodeError, OSError):
            backup = dest.with_suffix(".json.bak")
            shutil.copy2(dest, backup)
            print(f"warning: existing {dest} is not valid JSON; backed up to {backup}")
            existing = {}
    else:
        existing = {}
    merged = {}
    for event in set(list(existing) + list(tpl)):
        entries = list(existing.get(event, []))
        for tpl_entry in tpl.get(event, []):
            tpl_cmds = [h.get("command") for h in tpl_entry.get("hooks", [])]
            matched = None
            for entry in entries:
                entry_cmds = [h.get("command") for h in entry.get("hooks", [])]
                if any(c in entry_cmds for c in tpl_cmds):
                    matched = entry
                    break
            if matched is None:
                entries.append(tpl_entry)
            elif matched.get("matcher") != tpl_entry.get("matcher"):
                # The template's matcher widened (new platform tool names);
                # upgrade an older Prumo entry in place so reinstalls pick it up.
                matched["matcher"] = tpl_entry.get("matcher")
        merged[event] = entries
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return merged


def ensure_gitignore_entry(target, entry):
    """Append `entry` to the target's .gitignore if not already present."""
    gi = target / ".gitignore"
    lines = []
    if gi.exists():
        lines = gi.read_text(encoding="utf-8").splitlines()
    if entry in [ln.strip() for ln in lines]:
        return False
    with open(gi, "a", encoding="utf-8") as fh:
        if lines and lines[-1].strip():
            fh.write("\n")
        fh.write(entry + "\n")
    return True


def copy_platform_files(target, platform):
    """Install the AGENTS.md managed block and, for devin, the .devin/ files."""
    result = install_agents_block(target)
    print(f"AGENTS.md managed block: {result}")
    # Gitignore harness-internal runtime directories regardless of platform so
    # blind-review sealed files, temp prompts, and approvals never leak into
    # git status or `git ls-files --others --exclude-standard`.
    ensure_gitignore_entry(target, ".prumo/.approvals/")
    ensure_gitignore_entry(target, ".prumo/.sealed/")
    ensure_gitignore_entry(target, ".prumo/.tmp/")
    if platform in ("devin", "all"):
        devin_src = TEMPLATES_DIR / "devin"
        devin_dest = target / ".devin"
        # skill
        copy_file(devin_src / "skills" / "prumo" / "SKILL.md",
                  devin_dest / "skills" / "prumo" / "SKILL.md", overwrite=True)
        # v2 agent profiles (never the removed v1 roles)
        agents_dir = devin_src / "agents"
        for name in AGENT_PROFILE_FILES:
            src = agents_dir / name
            if src.is_file():
                copy_file(src, devin_dest / "agents" / name, overwrite=True)
        # hook guard script -> .prumo/hooks/devin_guard.py
        copy_file(CORE_DIR / "hooks" / "devin_guard.py",
                  target / ".prumo" / "hooks" / "devin_guard.py",
                  executable=True, overwrite=True)
        # hooks.v1.json merged, never overwritten
        merge_hooks_json(target)


def run_init(target):
    """Always run `python .prumo/prumo.py init` inside target.

    init is idempotent: it seeds only missing artifacts (with the correct
    loop number) and never overwrites existing state. Exit non-zero if it fails.
    """
    loops_py = target / ".prumo" / "prumo.py"
    r = subprocess.run(
        [sys.executable, str(loops_py), "init"],
        cwd=target,
        capture_output=True,
        text=True,
    )
    if r.stdout:
        sys.stdout.write(r.stdout)
    if r.stderr:
        sys.stderr.write(r.stderr)
    if r.returncode != 0:
        sys.stderr.write(f"error: prumo.py init failed with exit {r.returncode}\n")
        sys.exit(1)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    else:
        argv = list(argv)
    # The documented invocation is `prumo install <target>`; the bare form
    # `prumo <target>` (and `python install.py <target>`) keeps working too.
    if argv and argv[0] == "install":
        argv = argv[1:]

    p = argparse.ArgumentParser(prog="prumo", description="Install Prumo into a target repo.")
    p.add_argument("--version", action="version", version=f"prumo-ai {__version__}")
    p.add_argument("target", nargs="?", help="Target directory (created if missing).")
    p.add_argument("--platform", choices=["codex", "devin", "all"], default="all")
    p.add_argument("--force", action="store_true",
                   help="Overwrite existing config.json (AGENTS.md managed block is always updated).")
    p.add_argument("--mkdir", action="store_true", help="Accepted for compatibility; the target is always created when missing.")
    args = p.parse_args(argv)

    if not args.target:
        p.error("the following arguments are required: target")

    target = Path(args.target).resolve()
    if not target.exists():
        if target.parent.exists():
            target.mkdir(parents=True, exist_ok=True)
        else:
            sys.stderr.write(f"error: target directory does not exist and parent is missing: {target}\n")
            sys.exit(1)

    # Always refresh tooling
    refresh_tooling(target)
    # Write config.json (only when missing or --force)
    write_config(target, args.force)
    # Platform files
    copy_platform_files(target, args.platform)
    # Always run init (idempotent; seeds only missing artifacts with correct loop number)
    run_init(target)

    print(f"Prumo installed into {target}")
    print("Start the loop:   python .prumo/prumo.py next")
    print("Watch it live:    python .prumo/prumo.py dashboard  "
          "(read-only page, with a glossary of the machine's words)")


if __name__ == "__main__":
    main()
