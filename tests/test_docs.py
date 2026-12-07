"""Docs consistency tests: README coverage, frontmatter, template coherence.

The purpose of this suite is that the documentation never lies: every command,
exit code and feature the README names must exist in the code, templates must
cross-reference each other correctly, and the guidance layer (AGENTS.md template,
SKILL.md) must agree with itself. Assertions target invariants, not exact
document structure — the README may be rewritten freely as long as it stays
consistent with the machine.
"""

import importlib.util
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_LOOPS = REPO_ROOT / "loops_harness" / "payload" / "core" / "loops.py"
PLUGIN = REPO_ROOT / "loops_harness" / "payload" / "plugins" / "web_visual.py"
TEMPLATES = REPO_ROOT / "loops_harness" / "payload" / "templates"
README = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

spec = importlib.util.spec_from_file_location("loops_core", CORE_LOOPS)
loops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loops)

plug_spec = importlib.util.spec_from_file_location("web_visual", PLUGIN)
web_visual = importlib.util.module_from_spec(plug_spec)
plug_spec.loader.exec_module(web_visual)


def _readme_section(text, heading):
    """Extract the body of a `## heading` section up to the next `## ` heading."""
    m = re.search(r"^## " + re.escape(heading) + r"\s*$", text, re.M)
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"^## ", text[start:], re.M)
    end = start + nxt.start() if nxt else len(text)
    return text[start:end]


class TestReadmeCoverage(unittest.TestCase):
    def test_every_command_in_readme(self):
        commands = ["init", "status", "next", "advance", "gate", "seed", "choose",
                    "proto", "approve-spec", "next-bolt", "steer", "finish-build",
                    "confirm-deploy", "reset-breaker", "close-loop", "rework", "doctor"]
        for cmd in commands:
            self.assertIn(cmd, README, f"command '{cmd}' missing from README")

    def test_command_reference_table_matches_cli(self):
        """The command reference table must document exactly the commands the CLI
        implements — no missing commands, no phantom ones."""
        section = _readme_section(README, "Command reference")
        self.assertTrue(section, "README has no 'Command reference' section")
        documented = set()
        for line in section.splitlines():
            if not line.startswith("|") or "---" in line or "Command" in line:
                continue
            # split on unescaped pipes only — command rows may contain `\|`
            # inside backticks (e.g. `proto --action refine\|pivot\|lock`)
            cells = re.split(r"(?<!\\)\|", line)
            if len(cells) < 2:
                continue
            first_cell = cells[1]
            for span in re.findall(r"`([^`]+)`", first_cell):
                token = span.split()[0].strip() if span.split() else ""
                if token:
                    documented.add(token)
        implemented = set(loops.COMMANDS)
        self.assertEqual(
            documented, implemented,
            f"README/CLI mismatch: undocumented {implemented - documented}, "
            f"phantom {documented - implemented}",
        )

    def test_every_exit_code_in_readme(self):
        for code, name in [(0, "success"), (1, "validation"), (2, "spec tamper"),
                           (3, "worker-mode"), (4, "did-not-run"), (5, "approver")]:
            self.assertIn(f"| {code} |", README, f"exit code {code} row missing")
            self.assertIn(name.split()[0].lower(), README.lower())

    def test_exit_code_table_matches_constants(self):
        """Every exit code the CLI can return is documented in the table."""
        section = _readme_section(README, "Exit codes")
        self.assertTrue(section, "README has no 'Exit codes' section")
        documented = set()
        for line in section.splitlines():
            m = re.match(r"^\|\s*(\d+)\s*\|", line)
            if m:
                documented.add(int(m.group(1)))
        implemented = {
            loops.EXIT_OK, loops.EXIT_FAIL, loops.EXIT_TAMPER,
            loops.EXIT_WORKER, loops.EXIT_NOT_RUN, loops.EXIT_APPROVAL,
        }
        self.assertEqual(documented, implemented,
                         f"documented {documented} != implemented {implemented}")

    def test_readme_mentions_key_features(self):
        for needle in ["next --json", "rework", "--approved-by", "LOOPS_APPROVER",
                       "doctor", "bolt_base", "timeout", "devin_guard",
                       "core.md", "worker_constraints", "{python}"]:
            self.assertIn(needle, README, f"'{needle}' missing from README")

    def test_readme_documents_the_core(self):
        """The philosophy-first README must explain the innermost ring and the
        three strict roles — the concepts every other doc references."""
        self.assertIn("core", README.lower())
        for needle in ("orchestrator", "worker", "human"):
            self.assertIn(needle, README.lower(), f"role '{needle}' unexplained in README")

    def test_readme_install_instructions_match_package(self):
        """The quick-start invocation must match the packaged CLI: the pyproject
        script is `loops` and the installer accepts the documented form."""
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'^name\s*=\s*"([^"]+)"', pyproject, re.M)
        self.assertIsNotNone(m, "pyproject lacks project name")
        pkg = m.group(1)
        self.assertIn(f"install {pkg}", README,
                      f"README must document installing the actual package name '{pkg}'")
        self.assertIn("loops install", README,
                      "README must document the `loops install <target>` invocation")

    def test_no_stale_references(self):
        """Nothing the product-only cleanup removed may still be referenced."""
        for stale in ["devin_playbook", "mutation_check", "IMPLEMENTATION_SPEC"]:
            self.assertNotIn(stale, README, f"stale reference '{stale}' in README")
        # the pre-packaging repo layout is gone; only the installed `.loops/` paths exist
        self.assertNotIn("core/loops.py", README)
        self.assertNotIn("core/hooks/", README)

    def test_no_devin_playbook_anywhere(self):
        self.assertFalse((TEMPLATES / "devin_playbook.md").exists())
        self.assertNotIn("devin_playbook", README)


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

    def test_profiles_tell_workers_to_read_the_core(self):
        """Every worker profile must instruct reading the project core — the single
        exception to stage input isolation."""
        agents_dir = TEMPLATES / "devin" / "agents"
        for f in sorted(agents_dir.glob("loops-*.md")):
            text = f.read_text(encoding="utf-8")
            self.assertIn("core.md", text, f"{f.name} never mentions the project core")


class TestTemplateCoherence(unittest.TestCase):
    def test_templates_have_approved_by(self):
        for tpl_name, section, label in loops.SIGNOFF_FIELDS:
            tpl = TEMPLATES / "artifacts" / tpl_name
            text = tpl.read_text(encoding="utf-8")
            self.assertIn(f"- **{label}:**", text, f"{tpl_name} missing {label}")

    def test_hooks_json_valid(self):
        data = json.loads((TEMPLATES / "devin" / "hooks.v1.json").read_text(encoding="utf-8"))
        self.assertIn("PreToolUse", data)
        self.assertIn("PostToolUse", data)
        for event, entries in data.items():
            for entry in entries:
                self.assertIn("matcher", entry)
                for hook in entry.get("hooks", []):
                    self.assertIn("devin_guard.py", hook.get("command", ""))

    # --- cross-references: templates must point at the sections that actually exist ---
    # The seed template was renumbered when the core ring was added (problem §1->§2,
    # audience §2->§3, constraints §4->§5, scanner questions §5->§6, success §6->§7).
    # These tests pin the repaired references so they cannot silently drift again.

    def _seed_section_of(self, label):
        """Return the `## N.` section number in 00_seed.md where `- **label:**` lives."""
        text = (TEMPLATES / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        section = None
        for line in text.splitlines():
            m = re.match(r"^## (\d+)\.", line)
            if m:
                section = int(m.group(1))
            if line.startswith(f"- **{label}:**"):
                return section
        return None

    def test_seed_required_fields_live_in_validated_sections(self):
        """seed_missing_fields cites section numbers in its error displays; those
        numbers must be where the labels actually live in the template."""
        expected = {
            "How this loop serves the core": 1,
            "Core Problem / Goal": 2,
            "Primary User": 3,
            "Observable Outcome": 7,
        }
        for label, sec in expected.items():
            actual = self._seed_section_of(label)
            self.assertEqual(actual, sec,
                             f"'{label}' lives in section {actual}, validation cites section {sec}")
        # The §4 requirement is enforced through Reference N lines rather than
        # one scalar label; pin where those lines live as well.
        self.assertEqual(self._seed_section_of("Reference 1"), 4)

    def test_seed_validation_messages_cite_real_sections(self):
        text = (TEMPLATES / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        missing = loops.seed_missing_fields(text)
        self.assertTrue(missing, "pristine seed must report missing fields")
        for entry in missing:
            # Scalar displays end exactly in '(§N)'; reference diagnostics use
            # 'References (§4): <details>' because one section can produce
            # several distinct errors.
            if entry.startswith("References ("):
                m = re.match(r"^References \(§(\d+)\):", entry)
                self.assertIsNotNone(m, f"unparseable reference display: {entry!r}")
                self.assertEqual(int(m.group(1)), 4,
                                 f"reference diagnostic cites wrong section: {entry!r}")
                continue
            m = re.fullmatch(r"(.*?) \(§(\d+)\)", entry)
            self.assertIsNotNone(m, f"unparseable missing-field display: {entry!r}")
            label, sec = m.group(1), int(m.group(2))
            self.assertEqual(self._seed_section_of(label), sec,
                             f"validation cites §{sec} for '{label}' but it lives in "
                             f"§{self._seed_section_of(label)}")

    def test_sinais_references_current_seed_sections(self):
        text = (TEMPLATES / "artifacts" / "01_sinais.md").read_text(encoding="utf-8")
        # scanner questions live in seed §6, hard constraints in seed §5
        self.assertIn("Section 6 of `00_seed.md`", text)
        self.assertIn("Section 5 (Hard Constraints", text)
        # stale pre-renumbering references must be gone
        self.assertNotIn("Section 5 of `00_seed.md`", text,
                         "questions reference must not point at the constraints section")
        self.assertNotIn("Section 4 (Hard Constraints", text)

    def test_intent_references_current_success_section(self):
        text = (TEMPLATES / "artifacts" / "03_intent.md").read_text(encoding="utf-8")
        self.assertIn("Section 7 of `00_seed.md`", text)
        self.assertNotIn("Section 6 of `00_seed.md`", text)

    def test_next_loop_closure_enum_matches_machine(self):
        """The closure enum in the template header must be the vocabulary
        cmd_close_loop actually writes."""
        text = (TEMPLATES / "artifacts" / "09_next_loop.md").read_text(encoding="utf-8")
        status_line = next(ln for ln in text.splitlines() if "Closure Status" in ln)
        self.assertIn("ARCHIVE_AND_STOP", status_line)
        self.assertIn("START_NEXT_LOOP", status_line)
        # stale enum values from before the alignment fix
        self.assertNotIn("ARCHIVED_STOPPED", text)
        self.assertNotIn("ARCHIVED_NEXT_LOOP", text)
        # and the machine really writes those values (cmd_close_loop)
        src = CORE_LOOPS.read_text(encoding="utf-8")
        self.assertIn('"ARCHIVE_AND_STOP"', src)
        self.assertIn('"START_NEXT_LOOP"', src)

    def test_evidence_screenshot_examples_match_plugin_naming(self):
        """05_evidence.md examples must use the plugin's real naming scheme:
        {prefix}_{slug}_{w}x{h}_{scheme}.png"""
        text = (TEMPLATES / "artifacts" / "05_evidence.md").read_text(encoding="utf-8")
        # compute the real names for the plugin's default viewports of the root URL
        slug = web_visual.slugify("/")
        for w, h in web_visual.parse_viewports("1440x900,390x844"):
            for scheme in ("light", "dark"):
                expected = f"bolt_01_{slug}_{w}x{h}_{scheme}.png"
                self.assertIn(expected, text,
                              f"evidence template lacks real plugin screenshot name {expected}")
        # stale pre-fix names must be gone
        for stale in ("desktop_light", "desktop_dark", "mobile_light", "mobile_dark"):
            self.assertNotIn(stale, text, f"stale screenshot example '{stale}' in template")

    # --- guidance layer: AGENTS.md template and SKILL.md must agree ----------------

    def test_skill_and_agents_agree_on_human_owned_exceptions(self):
        """Both guidance documents state the same three human-owned exceptions to
        the 'CLI is the only writer' rule: core.md+core.json, 00_seed.md, config.json."""
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "loops" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            # normalize whitespace: the phrase may wrap across lines in prose
            flat = re.sub(r"\s+", " ", text.lower())
            self.assertIn("three exceptions", flat,
                          f"{name} does not state three exceptions")
            for fname in ("core.md", "core.json", "00_seed.md", "config.json"):
                self.assertIn(fname, text, f"{name} does not name exception '{fname}'")

    def test_skill_describes_two_phase_interview(self):
        skill = (TEMPLATES / "devin" / "skills" / "loops" / "SKILL.md").read_text(encoding="utf-8")
        low = skill.lower()
        self.assertIn("core interview", low)
        self.assertIn("seed interview", low)
        self.assertIn("phase a", low)
        self.assertIn("phase b", low)

    def test_agents_template_documents_the_core_ring(self):
        """The managed AGENTS.md block must tell orchestrators about the core —
        workers read it before anything, humans own it."""
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("core.md", agents)
        self.assertIn("core.json", agents)
        self.assertIn("innermost ring", agents.lower())


if __name__ == "__main__":
    unittest.main()
