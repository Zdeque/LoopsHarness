#!/usr/bin/env python3
"""LOOPS harness installer.

Copies the core tooling, templates, and starter config into a target repository.
Standard-library only.
"""

import argparse
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent

CORE_DIR = REPO_ROOT / "core"
PLUGINS_DIR = REPO_ROOT / "plugins"
TEMPLATES_DIR = REPO_ROOT / "templates"
ARTIFACT_TEMPLATES = TEMPLATES_DIR / "artifacts"

ARTIFACT_FILES = [
    "00_seed.md", "01_sinais.md", "02_prototype_log.md", "03_intent.md",
    "04_spec.md", "05_evidence.md", "06_review.md", "07_release.md",
    "08_medicoes.md", "09_next_loop.md",
]


def load_default_config():
    """Load DEFAULT_CONFIG from core/loops.py via importlib (single source of truth)."""
    loops_path = CORE_DIR / "loops.py"
    spec = importlib.util.spec_from_file_location("loops_core", loops_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.DEFAULT_CONFIG


def copy_file(src, dest, executable=False, overwrite=False):
    if dest.exists() and not overwrite:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    if executable:
        st = dest.stat()
        dest.chmod(st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return True


def refresh_tooling(target):
    """Always refresh the tooling files (loops.py, schema, plugin, templates)."""
    loops_dest = target / ".loops" / "loops.py"
    copy_file(CORE_DIR / "loops.py", loops_dest, executable=True, overwrite=True)

    schema_dest = target / ".loops" / "config.schema.json"
    copy_file(CORE_DIR / "config.schema.json", schema_dest, overwrite=True)

    plugin_dest = target / ".loops" / "plugins" / "web_visual.py"
    copy_file(PLUGINS_DIR / "web_visual.py", plugin_dest, overwrite=True)

    # artifact templates -> .loops/templates/artifacts/ (NOT bolt_template.md)
    tpl_dest_dir = target / ".loops" / "templates" / "artifacts"
    tpl_dest_dir.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACT_FILES:
        src = ARTIFACT_TEMPLATES / name
        if src.exists():
            copy_file(src, tpl_dest_dir / name, overwrite=True)

    # bolt_template.md -> .loops/templates/bolt_template.md (per spec, NOT under artifacts/)
    bolt_tpl_dest = target / ".loops" / "templates" / "bolt_template.md"
    copy_file(ARTIFACT_TEMPLATES / "bolt_template.md", bolt_tpl_dest, overwrite=True)

    # style_guide.md -> .loops/templates/style_guide.md (always refreshed)
    style_src = TEMPLATES_DIR / "style_guide.md"
    if style_src.exists():
        copy_file(style_src, target / ".loops" / "templates" / "style_guide.md", overwrite=True)


def write_config(target, force):
    """Write config.json from DEFAULT_CONFIG, only when missing or --force."""
    dest = target / ".loops" / "config.json"
    if dest.exists() and not force:
        return False
    cfg = load_default_config()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return True


def copy_platform_files(target, platform, force):
    """Copy AGENTS.md and/or devin_playbook.md based on --platform."""
    if platform in ("codex", "all"):
        agents_src = TEMPLATES_DIR / "AGENTS.md"
        agents_dest = target / "AGENTS.md"
        if agents_dest.exists() and not force:
            alt = target / ".loops" / "AGENTS.loops.md"
            alt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(agents_src, alt)
            print(f"warning: {agents_dest} already exists; wrote merge copy to {alt}")
        else:
            shutil.copy2(agents_src, agents_dest)
    if platform in ("devin", "all"):
        playbook_src = TEMPLATES_DIR / "devin_playbook.md"
        playbook_dest = target / ".loops" / "devin_playbook.md"
        playbook_dest.parent.mkdir(parents=True, exist_ok=True)
        if playbook_dest.exists() and not force:
            print(f"warning: {playbook_dest} already exists; skipping (use --force to overwrite)")
        else:
            shutil.copy2(playbook_src, playbook_dest)


def run_init(target):
    """Always run `python .loops/loops.py init` inside target.

    init is idempotent: it seeds only missing artifacts (with the correct
    loop number) and never overwrites existing state. Exit non-zero if it fails.
    """
    loops_py = target / ".loops" / "loops.py"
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
        sys.stderr.write(f"error: loops.py init failed with exit {r.returncode}\n")
        sys.exit(1)


def main(argv=None):
    p = argparse.ArgumentParser(prog="install.py", description="Install LOOPS into a target repo.")
    p.add_argument("target", help="Target directory (created if --mkdir or parent exists).")
    p.add_argument("--platform", choices=["codex", "devin", "all"], default="all")
    p.add_argument("--force", action="store_true", help="Overwrite existing config.json / AGENTS.md.")
    p.add_argument("--mkdir", action="store_true", help="Create the target directory if missing.")
    args = p.parse_args(argv)

    target = Path(args.target).resolve()
    if not target.exists():
        if args.mkdir:
            target.mkdir(parents=True, exist_ok=True)
        elif target.parent.exists():
            target.mkdir(parents=True, exist_ok=True)
        else:
            sys.stderr.write(f"error: target directory does not exist and parent is missing: {target}\n")
            sys.exit(1)

    # Always refresh tooling
    refresh_tooling(target)
    # Write config.json (only when missing or --force)
    write_config(target, args.force)
    # Platform files
    copy_platform_files(target, args.platform, args.force)
    # Always run init (idempotent; seeds only missing artifacts with correct loop number)
    run_init(target)

    print(f"LOOPS installed into {target}")


if __name__ == "__main__":
    main()
