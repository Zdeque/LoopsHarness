"""Installer tests: managed block, idempotency, platform variants, hook merge."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PY = REPO_ROOT / "install.py"


class InstallCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "repo"

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, *extra):
        return subprocess.run(
            [sys.executable, str(INSTALL_PY), str(self.target), "--mkdir", *extra],
            capture_output=True, text=True,
        )

    def test_install_subcommand_form_accepted(self):
        # The documented PyPI invocation is `prumo install <target>`; the shim
        # must accept the same optional leading "install" token.
        r = subprocess.run(
            [sys.executable, str(INSTALL_PY), "install", str(self.target)],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.target / ".prumo" / "prumo.py").exists())

    def test_core_templates_installed_but_core_not_created(self):
        # The installer ships the core.md/core.json templates into .prumo/templates/
        # but deliberately does NOT create .prumo/core.md — the core is human-owned,
        # drafted in the core interview, never machine-written.
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        core_md_tpl = self.target / ".prumo" / "templates" / "core.md"
        core_json_tpl = self.target / ".prumo" / "templates" / "core.json"
        self.assertTrue(core_md_tpl.exists(), "templates/core.md missing")
        self.assertTrue(core_json_tpl.exists(), "templates/core.json missing")
        self.assertFalse((self.target / ".prumo" / "core.md").exists(),
                         ".prumo/core.md must not be created by the installer")
        self.assertFalse((self.target / ".prumo" / "core.json").exists(),
                         ".prumo/core.json must not be created by the installer")
        # the json template is valid JSON with the core keys
        data = json.loads(core_json_tpl.read_text(encoding="utf-8"))
        for key in ("about", "solves", "innermost_core", "inspirations"):
            self.assertIn(key, data, f"core.json template lacks '{key}'")

    def test_managed_block_created(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.target / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("<!-- PRUMO:BEGIN -->", text)
        self.assertIn("<!-- PRUMO:END -->", text)
        self.assertIn("Prumo Protocol", text)

    def test_managed_block_appended_to_existing(self):
        self.target.mkdir(parents=True)
        (self.target / "AGENTS.md").write_text("# My project rules\n\nBe nice.\n", encoding="utf-8")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.target / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("# My project rules", text)
        self.assertIn("<!-- PRUMO:BEGIN -->", text)
        # user content comes before the block
        self.assertLess(text.index("# My project rules"), text.index("<!-- PRUMO:BEGIN -->"))

    def test_managed_block_replaced_in_place(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        # corrupt the block content, keeping the markers
        agents = self.target / "AGENTS.md"
        text = agents.read_text(encoding="utf-8")
        text = text.replace("Prumo Protocol", "CORRUPTED STALE CONTENT", 1)
        agents.write_text(text, encoding="utf-8")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        new_text = agents.read_text(encoding="utf-8")
        self.assertNotIn("CORRUPTED STALE CONTENT", new_text)
        self.assertIn("Prumo Protocol", new_text)

    def test_install_twice_is_idempotent(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        snapshot = {}
        for p in sorted(self.target.rglob("*")):
            if p.is_file():
                snapshot[str(p.relative_to(self.target))] = p.read_bytes()
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        for p in sorted(self.target.rglob("*")):
            if p.is_file():
                key = str(p.relative_to(self.target))
                # audit.log legitimately gains entries on re-init; state.json may be rewritten
                if key in (".prumo/audit.log",):
                    continue
                self.assertIn(key, snapshot, f"new file appeared on reinstall: {key}")
                self.assertEqual(snapshot[key], p.read_bytes(), f"file changed on reinstall: {key}")

    def test_platform_devin_installs_devin_files(self):
        r = self.install("--platform", "devin")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.target / ".devin" / "skills" / "prumo" / "SKILL.md").exists())
        for role in ("specifier", "builder", "reviewer"):
            self.assertTrue((self.target / ".devin" / "agents" / f"prumo-{role}.md").exists(),
                            f"prumo-{role}.md missing")
        for role in ("scanner", "prototyper", "publisher", "analyst"):
            self.assertFalse((self.target / ".devin" / "agents" / f"prumo-{role}.md").exists(),
                             f"obsolete prumo-{role}.md must not be installed")
        hooks_path = self.target / ".devin" / "hooks.v1.json"
        self.assertTrue(hooks_path.exists())
        hooks_text = hooks_path.read_text(encoding="utf-8")
        self.assertIn("read-guard", hooks_text)
        self.assertIn("write-guard", hooks_text)
        self.assertIn("exec-guard", hooks_text)
        self.assertTrue((self.target / ".prumo" / "hooks" / "devin_guard.py").exists())
        gitignore = (self.target / ".gitignore").read_text(encoding="utf-8")
        for entry in (".prumo/.approvals/", ".prumo/.sealed/", ".prumo/.tmp/"):
            self.assertIn(entry, gitignore)

    def test_platform_codex_skips_devin_files(self):
        r = self.install("--platform", "codex")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.target / ".devin").exists(), ".devin should not exist for codex platform")
        self.assertTrue((self.target / "AGENTS.md").exists())
        gitignore = (self.target / ".gitignore").read_text(encoding="utf-8")
        for entry in (".prumo/.approvals/", ".prumo/.sealed/", ".prumo/.tmp/"):
            self.assertIn(entry, gitignore)

    def test_hooks_merge_preserves_existing(self):
        self.target.mkdir(parents=True)
        devin = self.target / ".devin"
        devin.mkdir()
        existing = {"PreToolUse": [{"matcher": "exec", "hooks": [{"type": "command", "command": "echo custom"}]}]}
        (devin / "hooks.v1.json").write_text(json.dumps(existing), encoding="utf-8")
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        merged = json.loads((devin / "hooks.v1.json").read_text(encoding="utf-8"))
        cmds = [h["command"] for e in merged.get("PreToolUse", []) for h in e.get("hooks", [])]
        self.assertIn("echo custom", cmds)
        self.assertTrue(any("devin_guard.py" in c for c in cmds))

    def test_hooks_merge_no_duplicates_on_reinstall(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        merged = json.loads((self.target / ".devin" / "hooks.v1.json").read_text(encoding="utf-8"))
        cmds = [h["command"] for e in merged.get("PreToolUse", []) for h in e.get("hooks", [])]
        self.assertEqual(len(cmds), len(set(cmds)), f"duplicate hook entries: {cmds}")

    def test_failed_init_makes_installer_fail(self):
        # simulate: make the copied prumo.py non-executable garbage after copy?
        # simpler: install into a read-only-ish setup is fragile; instead check
        # the installer propagates failure by pointing at a target whose .prumo
        # cannot be created (a FILE named .prumo)
        self.target.mkdir(parents=True)
        (self.target / ".prumo").write_text("not a dir", encoding="utf-8")
        r = self.install()
        self.assertNotEqual(r.returncode, 0, "installer must fail when .prumo is not a directory")

    def test_upgrade_from_v1_workspace(self):
        """A workspace created by the v1 layout (no bolt_base in state) still installs."""
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        # simulate an old state.json missing v2 keys
        state_path = self.target / ".prumo" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        for key in ("bolt_base", "baseline"):
            state.pop(key, None)
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        # re-install must not fail and status must work with migrated keys
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        r2 = subprocess.run(
            [sys.executable, str(self.target / ".prumo" / "prumo.py"), "status"],
            cwd=self.target, capture_output=True, text=True,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)


if __name__ == "__main__":
    unittest.main()
