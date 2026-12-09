"""Shared cached workspaces for integration-style tests.

Installing the payload and creating the initial git commit costs far more than
copying a directory tree. These helpers build each kind of pristine workspace
once per test process, then hand every test a private copy. The cached source
is treated as read-only: tests receive a copytree with file metadata
(including executable bits) and the whole .git directory preserved.
"""

import atexit
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PY = REPO_ROOT / "install.py"


def run_checked(argv, cwd):
    """Run a fixture-build command, raising with both output channels on failure."""
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(
            f"fixture command {argv!r} exited {r.returncode}\n"
            f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
        )
    return r


def install_workspace(target, *extra):
    args = [sys.executable, str(INSTALL_PY), str(target), *extra]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(
            f"install failed with {r.returncode}\n"
            f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
        )
    return r


def git_init(target):
    run_checked(["git", "init", "-q"], cwd=target)


def git_add_commit(target, message, name="T", email="t@e"):
    """Create the clean base commit every copied workspace starts from."""
    run_checked(
        ["git", "-c", f"user.name={name}", "-c", f"user.email={email}", "add", "-A"],
        cwd=target,
    )
    run_checked(
        ["git", "-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-qm", message],
        cwd=target,
    )


def git_init_and_commit(target, message, name="T", email="t@e"):
    git_init(target)
    git_add_commit(target, message, name=name, email=email)


def write_cheap_gate_config(target):
    """Replace gate commands with cheap Python one-liners and disable plugins."""
    cfg_path = target / ".prumo" / "config.json"
    with open(cfg_path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    py = shlex.quote(sys.executable)
    cfg["gates"] = [
        {"name": "Lint", "cmd": f"{py} -c \"print('lint ok')\""},
        {"name": "Tests", "cmd": f"{py} -c \"print('tests ok')\""},
        {"name": "Build", "cmd": f"{py} -c \"print('build ok')\""},
    ]
    cfg["plugins"] = []
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, sort_keys=True)
        fh.write("\n")


def build_prumo_workspace(target):
    """The PrumoTestCase fixture: installed, cheaply gated, git-committed."""
    install_workspace(target, "--mkdir")
    write_cheap_gate_config(target)
    git_init_and_commit(target, "base")


def build_human_path_workspace(target):
    """The human-path fixture: installed in a git repo with the default config."""
    target.mkdir(parents=True)
    git_init(target)
    install_workspace(target)
    git_add_commit(target, "start", name="A", email="a@b")


class CachedWorkspace:
    """Lazily build one pristine workspace and copy it for each test."""

    def __init__(self, name, builder):
        self.name = name
        self.builder = builder
        self._tmp = None
        self._source = None

    def source(self):
        if self._source is None:
            tmp = tempfile.TemporaryDirectory(prefix=f"prumo-{self.name}-cache-")
            source = Path(tmp.name) / "repo"
            try:
                self.builder(source)
            except Exception:
                tmp.cleanup()
                raise
            self._tmp = tmp
            self._source = source
            atexit.register(tmp.cleanup)
        return self._source

    def copy_to(self, target):
        # copytree uses copy2 by default, preserving modes (including executable
        # bits) and timestamps. The .git directory is copied as ordinary data,
        # so object files, refs, config, and index all travel with the workspace.
        shutil.copytree(self.source(), target)


PRUMO_WORKSPACE = CachedWorkspace("prumo", build_prumo_workspace)
HUMAN_PATH_WORKSPACE = CachedWorkspace("human-path", build_human_path_workspace)
