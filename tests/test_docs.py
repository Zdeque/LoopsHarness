"""Docs consistency tests for the Prumo 2.0 surface.

The documentation must not lie: README tables match the implemented CLI, the
three shipped worker profiles are coherent, artifact templates cross-reference
the v2 contract, and the orchestration guidance uses the same machine the core
implements.
"""

import importlib.util
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"
PLUGIN = REPO_ROOT / "prumo" / "payload" / "plugins" / "web_visual.py"
TEMPLATES = REPO_ROOT / "prumo" / "payload" / "templates"
README = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (REPO_ROOT / "docs" / "REFERENCE.md").read_text(encoding="utf-8")

spec = importlib.util.spec_from_file_location("prumo_core", CORE_PY)
prumo_core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prumo_core)

plug_spec = importlib.util.spec_from_file_location("web_visual", PLUGIN)
web_visual = importlib.util.module_from_spec(plug_spec)
plug_spec.loader.exec_module(web_visual)

V1_ARTIFACTS = {
    "01_sinais.md", "02_prototype_log.md", "03_intent.md", "04_spec.md",
    "05_evidence.md", "06_review.md", "07_release.md", "08_medicoes.md",
    "09_next_loop.md",
}
V1_PROFILES = {"prumo-scanner", "prumo-prototyper", "prumo-publisher", "prumo-analyst"}


def _readme_section(text, heading):
    """Extract the body of a `## heading` section up to the next `## ` heading."""
    m = re.search(r"^## " + re.escape(heading) + r"\s*$", text, re.M)
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"^## ", text[start:], re.M)
    end = start + nxt.start() if nxt else len(text)
    return text[start:end]


def _parse_frontmatter(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise AssertionError(f"{path} lacks frontmatter")
    data = {}
    current_key = None
    for line in m.group(1).split("\n"):
        if re.match(r"^\s+- ", line) and current_key:
            data.setdefault(current_key, []).append(line.strip()[2:])
        elif ":" in line:
            key, _, val = line.partition(":")
            key = key.strip()
            val = val.strip()
            current_key = key
            data[key] = val if val else []
    return data


class TestReadmeCoverage(unittest.TestCase):
    def test_every_implemented_command_is_named(self):
        for cmd in sorted(prumo_core.COMMANDS):
            self.assertIn(cmd, REFERENCE, f"command '{cmd}' missing from docs/REFERENCE.md")

    def test_command_reference_table_matches_cli(self):
        """The command reference table documents exactly the implemented commands."""
        section = _readme_section(REFERENCE, "Command reference")
        self.assertTrue(section, "REFERENCE.md has no 'Command reference' section")
        documented = set()
        for line in section.splitlines():
            if not line.startswith("|") or "---" in line or "Command" in line:
                continue
            cells = re.split(r"(?<!\\)\|", line)
            if len(cells) < 2:
                continue
            for span in re.findall(r"`([^`]+)`", cells[1]):
                token = span.split()[0].strip() if span.split() else ""
                if token:
                    documented.add(token)
        implemented = set(prumo_core.COMMANDS)
        self.assertEqual(
            documented, implemented,
            f"REFERENCE/CLI mismatch: undocumented {implemented - documented}, "
            f"phantom {documented - implemented}",
        )
        self.assertEqual(len(implemented), 19)

    def test_every_exit_code_in_reference(self):
        for code, name in [(0, "success"), (1, "validation"), (2, "spec tamper"),
                           (3, "worker-mode"), (4, "did-not-run"), (5, "approver")]:
            self.assertIn(f"| {code} |", REFERENCE, f"exit code {code} row missing")
            self.assertIn(name.split()[0].lower(), REFERENCE.lower())

    def test_exit_code_table_matches_constants(self):
        section = _readme_section(REFERENCE, "Exit codes")
        self.assertTrue(section, "REFERENCE.md has no 'Exit codes' section")
        documented = set()
        for line in section.splitlines():
            m = re.match(r"^\|\s*(\d+)\s*\|", line)
            if m:
                documented.add(int(m.group(1)))
        implemented = {
            prumo_core.EXIT_OK, prumo_core.EXIT_FAIL, prumo_core.EXIT_TAMPER,
            prumo_core.EXIT_WORKER, prumo_core.EXIT_NOT_RUN, prumo_core.EXIT_APPROVAL,
        }
        self.assertEqual(documented, implemented,
                         f"documented {documented} != implemented {implemented}")

    def test_readme_mentions_the_user_facing_moves(self):
        """The evaluating human meets the moves and the experience, not the operatorship."""
        for needle in [
            "next --json", "core.md", "dashboard", "glossary",
            "steer", "amend-spec", "next-bolt", "close-loop", "drop",
        ]:
            self.assertIn(needle, README, f"'{needle}' missing from README")

    def test_reference_mentions_the_operator_surface(self):
        for needle in [
            "rework", "--approved-by", "PRUMO_APPROVER", "doctor", "bolt_base",
            "timeout", "devin_guard", "worker_constraints", "{python}",
            "01_spec.md", "Commit between bolts",
        ]:
            self.assertIn(needle, REFERENCE, f"'{needle}' missing from docs/REFERENCE.md")

    def test_readme_points_at_the_reference(self):
        self.assertIn("docs/REFERENCE.md", README,
                      "the README must hand operators off to the reference")

    def test_readme_documents_the_core_and_roles(self):
        self.assertIn("core", README.lower())
        for needle in ("orchestrator", "worker", "human"):
            self.assertIn(needle, README.lower(), f"role '{needle}' unexplained in README")

    def test_readme_install_instructions_match_package(self):
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'^name\s*=\s*"([^"]+)"', pyproject, re.M)
        self.assertIsNotNone(m, "pyproject lacks project name")
        pkg = m.group(1)
        self.assertIn(f"install {pkg}", README,
                      f"README must document installing the actual package name '{pkg}'")
        self.assertIn("prumo install", README,
                      "README must document the `prumo install <target>` invocation")

    def test_no_stale_product_or_v1_command_references(self):
        for doc, name in ((README, "README"), (REFERENCE, "REFERENCE.md")):
            for stale in ["devin_playbook", "mutation_check", "IMPLEMENTATION_SPEC",
                          "core/prumo.py", "core/hooks/", "`choose`", "`proto`",
                          "`finish-build`", "`confirm-deploy`"]:
                self.assertNotIn(stale, doc, f"stale reference '{stale}' in {name}")
            for artifact in V1_ARTIFACTS:
                self.assertNotIn(artifact, doc, f"v1 artifact {artifact} still in {name}")

    def test_no_devin_playbook_anywhere(self):
        self.assertFalse((TEMPLATES / "devin_playbook.md").exists())
        self.assertNotIn("devin_playbook", README)
        self.assertNotIn("devin_playbook", REFERENCE)


class TestFrontmatter(unittest.TestCase):
    def test_skill_frontmatter(self):
        fm = _parse_frontmatter(TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md")
        self.assertEqual(fm.get("name"), "prumo")
        self.assertIn("description", fm)

    def test_exactly_the_three_v2_agent_profiles_exist(self):
        agents_dir = TEMPLATES / "devin" / "agents"
        files = sorted(agents_dir.glob("prumo-*.md"))
        self.assertEqual(
            [f.name for f in files],
            ["prumo-builder.md", "prumo-reviewer.md", "prumo-specifier.md"],
        )
        self.assertEqual({f.stem.replace("prumo-", "") for f in files},
                         {"builder", "reviewer", "specifier"})
        for stem in V1_PROFILES:
            self.assertFalse((agents_dir / f"{stem}.md").exists(), f"removed profile {stem} still ships")

    def test_agent_frontmatters_are_valid(self):
        valid_tools = {"read", "write", "edit", "grep", "glob", "exec", "webfetch"}
        agents_dir = TEMPLATES / "devin" / "agents"
        for f in sorted(agents_dir.glob("prumo-*.md")):
            fm = _parse_frontmatter(f)
            self.assertEqual(fm.get("name"), f.stem, f"{f.name}: name mismatch")
            self.assertIn("description", fm, f"{f.name} lacks description")
            tools = fm.get("allowed-tools", [])
            self.assertTrue(tools, f"{f.name} lacks allowed-tools")
            bad = [t for t in tools if t not in valid_tools]
            self.assertEqual(bad, [], f"{f.name}: invalid tool names {bad}")

    def test_profiles_mention_worker_mode_and_the_north_star(self):
        agents_dir = TEMPLATES / "devin" / "agents"
        for f in sorted(agents_dir.glob("prumo-*.md")):
            text = f.read_text(encoding="utf-8")
            flat = re.sub(r"\s+", " ", text)
            self.assertIn("PRUMO_MODE=worker", text, f"{f.name} lacks the worker-mode instruction")
            self.assertIn("Project North Star", flat)
            self.assertIn("Your task opens with", flat)
            self.assertIn("context", flat)
            self.assertIn("file-access grant", flat)
            self.assertIn("never edit the core", flat)
            self.assertNotIn("read `.prumo/core.md`", flat)

    def test_profile_stage_boundaries_are_v2(self):
        agents_dir = TEMPLATES / "devin" / "agents"
        specifier = (agents_dir / "prumo-specifier.md").read_text(encoding="utf-8")
        builder = (agents_dir / "prumo-builder.md").read_text(encoding="utf-8")
        reviewer = (agents_dir / "prumo-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("`.prumo/artifacts/00_seed.md`", specifier)
        self.assertIn("`.prumo/artifacts/01_spec.md`", specifier)
        self.assertIn("external references explicitly named by the seed", specifier)
        self.assertIn("`.prumo/artifacts/bolts/bolt_XX.md`", builder)
        self.assertIn("production code and tests", builder)
        self.assertIn("`.prumo/artifacts/03_review.md`", reviewer)
        self.assertIn("git diff", reviewer)
        self.assertIn("untracked files", reviewer)
        self.assertNotIn("03_intent.md", reviewer)
        self.assertNotIn("04_spec.md", builder + reviewer + specifier)

    def test_builder_profile_has_execution_but_specifier_does_not(self):
        agents_dir = TEMPLATES / "devin" / "agents"
        builder = _parse_frontmatter(agents_dir / "prumo-builder.md")
        specifier = _parse_frontmatter(agents_dir / "prumo-specifier.md")
        reviewer = _parse_frontmatter(agents_dir / "prumo-reviewer.md")
        self.assertIn("exec", builder["allowed-tools"])
        self.assertNotIn("exec", specifier["allowed-tools"])
        self.assertIn("exec", reviewer["allowed-tools"],
                      "the reviewer needs exec to inspect the git diff")

    def test_profiles_match_the_prompt_they_receive(self):
        self.assertIn("Project North Star", prumo_core.NORTH_STAR_HEADER)
        src = CORE_PY.read_text(encoding="utf-8")
        self.assertIn("north_star = build_north_star_block(ws)", src)
        self.assertIn("parts += [north_star, \"\"]", src)


class TestTemplateCoherence(unittest.TestCase):
    def test_exact_v2_artifact_templates_exist(self):
        artifact_dir = TEMPLATES / "artifacts"
        self.assertEqual(
            sorted(p.name for p in artifact_dir.glob("*.md")),
            sorted(prumo_core.ARTIFACT_FILES + ["bolt_template.md"]),
        )
        for name in V1_ARTIFACTS:
            self.assertFalse((artifact_dir / name).exists(), f"v1 template {name} still ships")
        for name in prumo_core.ARTIFACT_FILES:
            self.assertTrue((artifact_dir / name).exists(), name)
        self.assertTrue((artifact_dir / "bolt_template.md").exists())

    def test_templates_have_approved_by(self):
        for tpl_name, section, label in prumo_core.SIGNOFF_FIELDS:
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

    def _seed_section_of(self, label):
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
        self.assertEqual(self._seed_section_of("Reference 1"), 4)

    def test_seed_validation_messages_cite_real_sections(self):
        text = (TEMPLATES / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        missing = prumo_core.seed_missing_fields(text)
        self.assertTrue(missing, "pristine seed must report missing fields")
        for entry in missing:
            if entry.startswith("References ("):
                m = re.match(r"^References \(§(\d+)\):", entry)
                self.assertIsNotNone(m, f"unparseable reference display: {entry!r}")
                self.assertEqual(int(m.group(1)), 4)
                continue
            m = re.fullmatch(r"(.*?) \(§(\d+)\)", entry)
            self.assertIsNotNone(m, f"unparseable missing-field display: {entry!r}")
            label, sec = m.group(1), int(m.group(2))
            self.assertEqual(self._seed_section_of(label), sec)

    def test_seed_questions_are_for_the_specifier(self):
        text = (TEMPLATES / "artifacts" / "00_seed.md").read_text(encoding="utf-8")
        self.assertIn("Questions for the `specifier` Worker", text)
        self.assertNotIn("scanner", text.lower())

    def test_spec_template_has_the_linted_v2_sections(self):
        text = (TEMPLATES / "artifacts" / "01_spec.md").read_text(encoding="utf-8")
        for heading in (
            "## 1. Objective, Repo Baseline & Success Signal",
            "## 2. Constraints & Explicit Exclusions",
            "## 3. Binary Acceptance Criteria",
            "## 4. Bolt Execution Plan",
            "## 5. Architecture, Interfaces & Dependency Rules",
            "## 6. Human Spec Freeze Sign-Off",
            "## 7. Assumptions & Open Questions",
        ):
            self.assertIn(heading, text)
        self.assertIn("Files Allowed to Create/Modify", text)
        errors = prumo_core.lint_spec(text)
        self.assertTrue(errors, "the pristine template must not be a valid frozen contract")

    def test_evidence_screenshot_examples_match_plugin_naming(self):
        text = (TEMPLATES / "artifacts" / "02_evidence.md").read_text(encoding="utf-8")
        slug = web_visual.slugify("/")
        for w, h in web_visual.parse_viewports("1440x900,390x844"):
            for scheme in ("light", "dark"):
                expected = f"bolt_01_{slug}_{w}x{h}_{scheme}.png"
                self.assertIn(expected, text,
                              f"evidence template lacks real plugin screenshot name {expected}")
        for stale in ("desktop_light", "desktop_dark", "mobile_light", "mobile_dark"):
            self.assertNotIn(stale, text)

    def test_bolt_and_review_templates_use_the_v2_contract(self):
        bolt = (TEMPLATES / "artifacts" / "bolt_template.md").read_text(encoding="utf-8")
        review = (TEMPLATES / "artifacts" / "03_review.md").read_text(encoding="utf-8")
        for text, name in ((bolt, "bolt_template.md"), (review, "03_review.md")):
            self.assertIn("01_spec.md", text)
            self.assertNotIn("04_spec.md", text)
            self.assertNotIn("03_intent.md", text)
        self.assertIn("SPEC_AMENDED", bolt)
        self.assertIn("CLOSE_LOOP", bolt)
        self.assertIn("DROP", bolt)
        self.assertIn("STATUS: APPROVED", review)
        self.assertIn("STATUS: BLOCKED", review)
        self.assertIn("CHECK", review)
        self.assertIn("Section 2", review)

    def test_no_v1_artifact_names_in_any_template(self):
        for path in sorted((TEMPLATES / "artifacts").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            for artifact in V1_ARTIFACTS:
                if artifact == "02_evidence.md":
                    continue
                self.assertNotIn(artifact, text, f"{path.name} references v1 artifact {artifact}")

    # --- guidance layer: AGENTS.md template and SKILL.md must agree ---------

    def test_skill_and_agents_agree_on_human_owned_exceptions(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            flat = re.sub(r"\s+", " ", text.lower())
            self.assertIn("three exceptions", flat)
            for fname in ("core.md", "core.json", "00_seed.md", "config.json"):
                self.assertIn(fname, text, f"{name} does not name exception '{fname}'")

    def test_skill_describes_two_phase_interview(self):
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        low = skill.lower()
        self.assertIn("core interview", low)
        self.assertIn("seed interview", low)
        self.assertIn("phase a", low)
        self.assertIn("phase b", low)

    def test_guidance_keys_the_interview_to_the_machine_phase(self):
        src = CORE_PY.read_text(encoding="utf-8")
        for value in ("CORE_INTERVIEW", "SEED_INTERVIEW"):
            self.assertIn(f'"{value}"', src, f"machine never emits phase {value}")
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            flat = re.sub(r"\s+", " ", text)
            self.assertIn("phase", flat)
            for value in ("CORE_INTERVIEW", "SEED_INTERVIEW"):
                self.assertIn(value, flat, f"{name} does not name phase {value}")
            self.assertIn("missing_core_fields", flat)
            self.assertIn("missing_fields", flat)
            self.assertNotIn("core.md does not exist", flat)
            self.assertNotIn("core.md doesn't exist", flat)

    def test_guidance_names_the_core_render_command(self):
        render = 'core --render-md --approved-by'
        self.assertIn(render, prumo_core.CORE_RENDER_FIX)
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            flat = re.sub(r"\s+", " ", text)
            self.assertIn(render, flat, f"{name} never names the render command")
            self.assertNotIn("Record their name in", flat)

    def test_guidance_says_seed_is_gated_on_the_core(self):
        src = CORE_PY.read_text(encoding="utf-8")
        self.assertIn("core_ok, core_errors = validate_core(ws)", src)
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            flat = re.sub(r"\s+", " ", text)
            self.assertRegex(flat, r"seed`? exits? 1")

    def test_guidance_teaches_presentation_rules(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            flat = re.sub(r"\s+", " ", text)
            self.assertIn("Talking to the human", flat,
                          f"{name} has no presentation-rules section")
            for rule in ("One decision per message", "Lead with orientation",
                         "Quote the machine", "No internals unless they decide",
                         "Gloss terms on first use"):
                self.assertIn(rule, flat, f"{name} misses presentation rule: {rule}")

    def test_guidance_teaches_the_dashboard_offer(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        skill = (TEMPLATES / "devin" / "skills" / "prumo" / "SKILL.md").read_text(encoding="utf-8")
        for text, name in ((agents, "AGENTS.md template"), (skill, "SKILL.md")):
            flat = re.sub(r"\s+", " ", text.lower())
            self.assertIn("glossary", flat,
                          f"{name} never mentions the dashboard glossary")
            self.assertIn("offer to start it", flat,
                          f"{name} does not instruct the warn-and-offer")
            self.assertIn("never start it unasked", flat,
                          f"{name} does not forbid auto-starting the dashboard")
            self.assertIn("first `wait_human` checkpoint", flat,
                          f"{name} does not say when to offer the dashboard")

    def test_agents_template_documents_the_core_ring(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        flat = re.sub(r"\s+", " ", agents)
        self.assertIn("core.md", agents)
        self.assertIn("core.json", agents)
        self.assertIn("innermost ring", agents.lower())
        self.assertIn("Project North Star", flat)
        self.assertIn("dispatch_prompt", flat)
        self.assertIn("devin_guard", flat)
        self.assertIn("history/loop_XX", flat)

    def test_agents_mechanism_table_rows_are_true(self):
        agents = (TEMPLATES / "AGENTS.md").read_text(encoding="utf-8")
        rows = {
            "Core gates the loop": ("seed", "exit 1"),
            "Workers never lose the target": ("Project North Star",),
            "Core is human-owned": ("devin_guard", "core --check"),
            "Blind review stays blind": (".prumo/.sealed/",),
            "Closing follows the contract": ("next-bolt", "close-loop"),
            "Drop is recoverable first": ("archive", "patch", "manifest"),
        }
        src = CORE_PY.read_text(encoding="utf-8")
        for rule, needles in rows.items():
            line = next((ln for ln in agents.splitlines() if ln.startswith(f"| {rule} |")), "")
            self.assertTrue(line, f"mechanisms table lacks row '{rule}'")
            for needle in needles:
                self.assertIn(needle, line, f"row '{rule}' does not mention '{needle}'")
        self.assertIn("def validate_core(ws):", src)
        self.assertIn("def build_north_star_block(ws):", src)
        self.assertIn("def cmd_core(ws, args):", src)
        guard = (REPO_ROOT / "prumo" / "payload" / "core" / "hooks" / "devin_guard.py").read_text(encoding="utf-8")
        self.assertIn('rel in ("core.md", "core.json")', guard)


if __name__ == "__main__":
    unittest.main()
