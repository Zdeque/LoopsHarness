"""Docs consistency tests: README coverage, frontmatter, template coherence."""

import importlib.util
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_LOOPS = REPO_ROOT / "core" / "loops.py"
TEMPLATES = REPO_ROOT / "templates"
README = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

spec = importlib.util.spec_from_file_location("loops_core", CORE_LOOPS)
loops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loops)


class TestReadmeCoverage(unittest.TestCase):
    def test_every_command_in_readme(self):
        commands = ["init", "status", "next", "advance", "gate", "seed", "choose",
                    "proto", "approve-spec", "next-bolt", "steer", "finish-build",
                    "confirm-deploy", "reset-breaker", "close-loop", "rework", "doctor"]
        for cmd in commands:
            self.assertIn(cmd, README, f"command '{cmd}' missing from README")

    def test_every_exit_code_in_readme(self):
        for code, name in [(0, "success"), (1, "validation"), (2, "spec tamper"),
                           (3, "worker-mode"), (4, "did-not-run"), (5, "approver")]:
            self.assertIn(f"| {code} |", README, f"exit code {code} row missing")
            self.assertIn(name.split()[0].lower(), README.lower())

    def test_readme_mentions_key_features(self):
        for needle in ["next --json", "rework", "--approved-by", "LOOPS_APPROVER",
                       "doctor", "bolt_base", "timeout", "devin_guard"]:
            self.assertIn(needle, README, f"'{needle}' missing from README")


class TestFrontmatter(unittest.TestCase):
    def _parse_frontmatter(self, path):
        text = path.read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m, f"{path} lacks frontmatter")
        fm = m.group(1)
        data = {}
        current_key = None
        for line in fm.split("\n"):
            if re.match(r"^\s+- ", line) and current_key:
                data.setdefault(current_key, []).append(line.strip()[2:])
            elif ":" in line:
                key, _, val = line.partition(":")
                key = key.strip()
                val = val.strip()
                current_key = key
                if val:
                    data[key] = val
                else:
                    data[key] = []
        return data

    def test_skill_frontmatter(self):
        fm = self._parse_frontmatter(TEMPLATES / "devin" / "skills" / "loops" / "SKILL.md")
        self.assertEqual(fm.get("name"), "loops")
        self.assertIn("description", fm)

    def test_agent_frontmatters(self):
        valid_tools = {"read", "write", "edit", "grep", "glob", "exec", "webfetch"}
        agents_dir = TEMPLATES / "devin" / "agents"
        files = sorted(agents_dir.glob("loops-*.md"))
        self.assertEqual(len(files), 7, f"expected 7 agent profiles, found {len(files)}")
        for f in files:
            fm = self._parse_frontmatter(f)
            self.assertIn("name", fm, f"{f.name} lacks name")
            self.assertIn("description", fm, f"{f.name} lacks description")
            tools = fm.get("allowed-tools", [])
            if tools:
                bad = [t for t in tools if t not in valid_tools]
                self.assertEqual(bad, [], f"{f.name}: invalid tool names {bad}")

    def test_agent_names_match_files(self):
        agents_dir = TEMPLATES / "devin" / "agents"
        for f in sorted(agents_dir.glob("loops-*.md")):
            fm = self._parse_frontmatter(f)
            self.assertEqual(fm["name"], f.stem, f"{f.name}: name mismatch")

    def test_worker_roles_covered(self):
        roles = {"scanner", "prototyper", "specifier", "builder", "reviewer", "publisher", "analyst"}
        agents_dir = TEMPLATES / "devin" / "agents"
        present = {f.stem.replace("loops-", "") for f in agents_dir.glob("loops-*.md")}
        self.assertEqual(roles, present)

    def test_profiles_mention_worker_mode(self):
        agents_dir = TEMPLATES / "devin" / "agents"
        for f in sorted(agents_dir.glob("loops-*.md")):
            text = f.read_text(encoding="utf-8")
            self.assertIn("LOOPS_MODE=worker", text, f"{f.name} lacks the LOOPS_MODE=worker instruction")


class TestTemplateCoherence(unittest.TestCase):
    def test_no_devin_playbook_anywhere(self):
        self.assertFalse((TEMPLATES / "devin_playbook.md").exists())
        self.assertNotIn("devin_playbook", README)

    def test_templates_have_approved_by(self):
        for tpl_name, section, label in loops.SIGNOFF_FIELDS:
            tpl = TEMPLATES / "artifacts" / tpl_name
            text = tpl.read_text(encoding="utf-8")
            self.assertIn(f"- **{label}:**", text, f"{tpl_name} missing {label}")

    def test_hooks_json_valid(self):
        import json
        data = json.loads((TEMPLATES / "devin" / "hooks.v1.json").read_text(encoding="utf-8"))
        self.assertIn("PreToolUse", data)
        self.assertIn("PostToolUse", data)
        for event, entries in data.items():
            for entry in entries:
                self.assertIn("matcher", entry)
                for hook in entry.get("hooks", []):
                    self.assertIn("devin_guard.py", hook.get("command", ""))


if __name__ == "__main__":
    unittest.main()
