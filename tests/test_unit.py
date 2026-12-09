"""Pure-function unit tests for prumo/payload/core/prumo.py.

No subprocesses: imports the module directly and exercises the helpers.
"""

import hashlib
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"
TEMPLATES = REPO_ROOT / "prumo" / "payload" / "templates"

spec = importlib.util.spec_from_file_location("prumo_core", CORE_PY)
prumo_core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prumo_core)


class TestSetField(unittest.TestCase):
    def test_replaces_value_in_section(self):
        text = "## 5. Sign-off\n\n- **Decision:** `PENDING`\n"
        out = prumo_core.set_field(text, "5", "Decision", "`APPROVED`")
        self.assertIn("- **Decision:** `APPROVED`", out)

    def test_header_section_none(self):
        text = "- **Status:** `DRAFT`\n\n---\n\n## 1. X\n"
        out = prumo_core.set_field(text, None, "Status", "`READY`")
        self.assertIn("- **Status:** `READY`", out)

    def test_missing_label_unchanged(self):
        import contextlib, io
        text = "## 5. Sign-off\n\n- **Other:** x\n"
        with contextlib.redirect_stderr(io.StringIO()):
            out = prumo_core.set_field(text, "5", "Decision", "y")
        self.assertEqual(out, text)


class TestSubstitution(unittest.TestCase):
    def test_loop_1(self):
        out = prumo_core.substitute_loop_numbers("loop_01 and loop_02", 1)
        self.assertIn("loop_01", out)
        self.assertIn("loop_02", out)

    def test_loop_9_to_10(self):
        # Templates carry literal loop_01 (current) / loop_02 (next).
        out = prumo_core.substitute_loop_numbers("loop_01 archive in loop_02", 10)
        self.assertIn("loop_10", out)
        self.assertIn("loop_11", out)
        self.assertNotIn("loop_01 ", out)

    def test_loop_99_to_100(self):
        out = prumo_core.substitute_loop_numbers("loop_01 then loop_02", 100)
        self.assertIn("loop_100", out)
        self.assertIn("loop_101", out)
        self.assertNotIn("loop_99", out)

    def test_bolt_substitution(self):
        out = prumo_core.substitute_bolt_numbers("bolt_01", 3)
        self.assertIn("bolt_03", out)


class TestSpecDigest(unittest.TestCase):
    def _write_spec(self, tmp, body):
        p = tmp / "01_spec.md"
        p.write_text(body, encoding="utf-8")
        return p

    def test_digest_line_edits_do_not_change_digest(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            base = "hello spec\n"
            p = self._write_spec(tmp, base)
            d1 = prumo_core.spec_digest(p)
            prumo_core.write_spec_digests(p, "abc123")
            d2 = prumo_core.spec_digest(p)
            self.assertEqual(d1, d2, "digest lines must be masked out of the hash")

    def test_other_edits_change_digest(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            p = self._write_spec(tmp, "hello spec\n")
            d1 = prumo_core.spec_digest(p)
            prumo_core.write_spec_digests(p, "abc123")
            with open(p, "a", encoding="utf-8") as fh:
                fh.write("tampered\n")
            d2 = prumo_core.spec_digest(p)
            self.assertNotEqual(d1, d2)

    def test_digest_is_sha256_of_masked(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            p = self._write_spec(tmp, "content\n")
            d = prumo_core.spec_digest(p)
            self.assertEqual(len(d), 64)
            self.assertEqual(d, hashlib.sha256("content\n".encode()).hexdigest())


class TestLintSpec(unittest.TestCase):
    def _valid_spec(self):
        return (
            "# spec\n\n"
            "## 1. Objective, Repo Baseline & Success Signal\n\n"
            "- **Objective:** Build core.\n"
            "- **Target User & Context:** End user running locally.\n"
            "- **Repo Baseline:** Fresh repository.\n"
            "- **Success Signal / Measurement Anchor:** Tests pass.\n\n"
            "## 2. Constraints & Explicit Exclusions\n\n"
            "- **Hard Constraints:** Python standard library only.\n"
            "- **Forbidden Approaches:** No network clients.\n\n"
            "### Explicit Exclusions (Out of Scope for This Loop)\n\n"
            "1. **Exclusion 1:** Network integration — *Reason:* no external service is required.\n\n"
            "## 3. Binary Acceptance Criteria\n\n"
            "| ID | Requirement Statement | Verification Method | Target Bolt |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| `AC-01` | Module exits with code `0`. | `UNIT_TEST` | `Bolt 01` |\n\n"
            "## 4. Bolt Execution Plan\n\n"
            "### `Bolt 01`: `Foundation`\n"
            "- **Objective:** Build core.\n"
            "- **Files Allowed to Create/Modify:**\n"
            "  - `src/app.py`\n"
            "- **Required Tests:** yes\n"
            "- **Acceptance Criteria Satisfied:** `AC-01`\n"
        )

    def test_valid_passes(self):
        self.assertEqual(prumo_core.lint_spec(self._valid_spec()), [])

    def test_pristine_template_fails(self):
        text = (TEMPLATES / "artifacts" / "01_spec.md").read_text(encoding="utf-8")
        errors = prumo_core.lint_spec(text)
        self.assertTrue(errors, "pristine template must fail lint_spec")

    def test_subjective_word_fails(self):
        spec_text = self._valid_spec().replace(
            "Module exits with code `0`.", "Module is fast and exits `0`."
        )
        errors = prumo_core.lint_spec(spec_text)
        self.assertTrue(any("fast" in e for e in errors), f"expected subjective-word error: {errors}")

    def test_subjective_word_boundaries(self):
        # 'goodness' contains 'good' but is a different word; 'betterment' contains 'better'
        spec_text = self._valid_spec().replace(
            "Module exits with code `0`.", "Module exits with code `0` always."
        )
        self.assertEqual(prumo_core.lint_spec(spec_text), [])

    def test_missing_ac_fails(self):
        spec_text = self._valid_spec().replace("| `AC-01` | Module exits with code `0`. | `UNIT_TEST` | `Bolt 01` |\n", "")
        errors = prumo_core.lint_spec(spec_text)
        self.assertTrue(errors)

    def test_bad_method_fails(self):
        spec_text = self._valid_spec().replace("`UNIT_TEST`", "`VIBES`")
        errors = prumo_core.lint_spec(spec_text)
        self.assertTrue(any("VIBES" in e or "method" in e.lower() for e in errors), errors)

    def test_placeholder_files_fail(self):
        spec_text = self._valid_spec().replace("`src/app.py`", "`path/to/file.py`")
        errors = prumo_core.lint_spec(spec_text)
        self.assertTrue(errors)


class TestValidateApprover(unittest.TestCase):
    def test_empty_rejected(self):
        ok, _ = prumo_core.validate_approver("", {})
        self.assertFalse(ok)

    def test_ai_names_rejected(self):
        for name in ["Devin", "Claude", "an AI agent", "bot", "ChatGPT helper"]:
            ok, msg = prumo_core.validate_approver(name, {})
            self.assertFalse(ok, f"{name} should be rejected")

    def test_human_names_accepted(self):
        for name in ["Ana Silva", "Bob", "Mary-Ann O'Neil"]:
            ok, _ = prumo_core.validate_approver(name, {})
            self.assertTrue(ok, f"{name} should be accepted")

    def test_allowlist_enforced(self):
        cfg = {"approvers": ["Ana Silva"]}
        ok, _ = prumo_core.validate_approver("Ana Silva", cfg)
        self.assertTrue(ok)
        ok, _ = prumo_core.validate_approver("Bob", cfg)
        self.assertFalse(ok)

    def test_allowlist_case_insensitive(self):
        cfg = {"approvers": ["Ana Silva"]}
        ok, _ = prumo_core.validate_approver("ana silva", cfg)
        self.assertTrue(ok)


class TestValidateConfig(unittest.TestCase):
    """validate_config() calls die() (SystemExit) on the first problem."""

    def _quiet_validate(self, cfg):
        import io, contextlib
        with contextlib.redirect_stderr(io.StringIO()):
            prumo_core.validate_config(cfg)

    def test_defaults_valid(self):
        self._quiet_validate(json.loads(json.dumps(prumo_core.DEFAULT_CONFIG)))

    def test_bad_gate_missing_name(self):
        cfg = json.loads(json.dumps(prumo_core.DEFAULT_CONFIG))
        cfg["gates"] = [{"cmd": "x"}]
        with self.assertRaises(SystemExit):
            self._quiet_validate(cfg)

    def test_bad_timeout_type(self):
        cfg = json.loads(json.dumps(prumo_core.DEFAULT_CONFIG))
        cfg["gate_timeout_sec"] = "abc"
        with self.assertRaises(SystemExit):
            self._quiet_validate(cfg)

    def test_non_object_gate_and_plugin_entries_fail_cleanly(self):
        for key in ("gates", "plugins"):
            for entry in (None, 7, "x"):
                with self.subTest(key=key, entry=entry):
                    cfg = json.loads(json.dumps(prumo_core.DEFAULT_CONFIG))
                    cfg[key] = [entry]
                    with self.assertRaises(SystemExit):
                        self._quiet_validate(cfg)

    def test_approvers_must_be_list(self):
        cfg = json.loads(json.dumps(prumo_core.DEFAULT_CONFIG))
        cfg["approvers"] = "Ana"
        with self.assertRaises(SystemExit):
            self._quiet_validate(cfg)


class TestExpandPython(unittest.TestCase):
    def test_replaces_placeholder(self):
        out = prumo_core.expand_python("{python} script.py")
        self.assertIn("script.py", out)
        self.assertNotIn("{python}", out)
        self.assertIn(sys.executable, out)

    def test_no_placeholder_unchanged(self):
        self.assertEqual(prumo_core.expand_python("make test"), "make test")


class TestAuditChain(unittest.TestCase):
    def _write(self, tmp, lines):
        p = tmp / "audit.log"
        p.write_text("".join(lines), encoding="utf-8")
        return p

    def test_empty_passes(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(Path(d), [])
            st, _ = prumo_core.verify_audit(p)
            self.assertIn(st, ("PASS", "WARN"))

    def test_tampered_fails(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            audit_path = tmp / "audit.log"
            # build a real chain using the audit() writer
            ws = type("WS", (), {})()
            ws.audit_path = audit_path
            prumo_core.audit(ws, "EVENT", key="value")
            prumo_core.audit(ws, "EVENT2", key="value2")
            st, _ = prumo_core.verify_audit(audit_path)
            self.assertEqual(st, "PASS")
            # tamper with the first line
            lines = audit_path.read_text(encoding="utf-8").splitlines(keepends=True)
            lines[0] = lines[0].replace("value", "xxxxxx")
            audit_path.write_text("".join(lines), encoding="utf-8")
            st, detail = prumo_core.verify_audit(audit_path)
            self.assertEqual(st, "FAIL")

    def test_legacy_unhashed_warns(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._write(Path(d), ["2026-01-01T00:00:00+00:00 | OLD | x=1\n"])
            st, _ = prumo_core.verify_audit(p)
            self.assertEqual(st, "WARN")

    def test_values_with_spaces_json_quoted(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            audit_path = tmp / "audit.log"
            ws = type("WS", (), {})()
            ws.audit_path = audit_path
            prumo_core.audit(ws, "EVENT", approved_by="Ana Silva")
            line = audit_path.read_text(encoding="utf-8").strip()
            self.assertIn('approved_by="Ana Silva"', line)


class TestSignoffFieldsExist(unittest.TestCase):
    def test_all_signoff_fields_in_templates(self):
        for tpl_name, section, label in prumo_core.SIGNOFF_FIELDS:
            if tpl_name == "bolt_template.md":
                tpl_path = TEMPLATES / "artifacts" / tpl_name
                if not tpl_path.exists():
                    tpl_path = TEMPLATES / tpl_name
            else:
                tpl_path = TEMPLATES / "artifacts" / tpl_name
            self.assertTrue(tpl_path.exists(), f"template missing: {tpl_path}")
            text = tpl_path.read_text(encoding="utf-8")
            target = f"- **{label}:**"
            self.assertIn(target, text, f"{label} not found in {tpl_name}")


class TestProseTropesMatchGuide(unittest.TestCase):
    def test_tropes_in_style_guide(self):
        guide = (TEMPLATES / "style_guide.md").read_text(encoding="utf-8").lower()
        missing = [t for t in prumo_core.PROSE_TROPES if t.lower() not in guide]
        self.assertEqual(missing, [], f"tropes missing from style guide: {missing}")

    def test_word_boundary_matching(self):
        warnings = prumo_core.prose_warnings("the realms of possibility\n")
        self.assertEqual(warnings, [], "'realms' must not match trope 'realm'")
        warnings = prumo_core.prose_warnings("a seamless experience\n")
        self.assertTrue(warnings)


class TestBoltAllowedFilesParser(unittest.TestCase):
    def _make_ws(self, tmp, spec_text):
        artifacts = tmp / "artifacts"
        artifacts.mkdir()
        (artifacts / "01_spec.md").write_text(spec_text, encoding="utf-8")
        ws = type("WS", (), {})()
        ws.artifact = lambda name, _a=artifacts: _a / name
        return ws

    SPEC = (
        "## 4. Bolt Execution Plan\n\n"
        "### `Bolt 01`: `Core`\n"
        "- **Files Allowed to Create/Modify:**\n"
        "  - `src/app.py`\n"
        "  - `./src/util.py`\n"
        "- other\n\n"
        "### `Bolt 02`: `Feature`\n"
        "- **Files Allowed to Create/Modify:**\n"
        "  - `src/feature/`\n"
        "  - `docs/*.md`\n"
    )

    def test_exact_and_dot_slash(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_ws(Path(d), self.SPEC)
            allowed = prumo_core._parse_bolt_allowed_files(ws, 1)
            self.assertIn("src/app.py", allowed)
            self.assertIn("src/util.py", allowed)
            self.assertNotIn("./src/util.py", allowed)

    def test_dir_entry_and_glob(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_ws(Path(d), self.SPEC)
            allowed = prumo_core._parse_bolt_allowed_files(ws, 2)
            self.assertIn("src/feature/", allowed)
            self.assertIn("docs/*.md", allowed)
            # matching logic
            self.assertTrue(prumo_core._path_allowed("src/feature/__init__.py", allowed))
            self.assertTrue(prumo_core._path_allowed("docs/guide.md", allowed))
            self.assertFalse(prumo_core._path_allowed("docs/guide.txt", allowed))
            self.assertFalse(prumo_core._path_allowed("src/other.py", allowed))

    def test_missing_bolt_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_ws(Path(d), self.SPEC)
            self.assertEqual(prumo_core._parse_bolt_allowed_files(ws, 9), [])


class TestSeedMissingFields(unittest.TestCase):
    NO_REFERENCE_ERROR = (
        "References (§4): no references with their why — add one, or write "
        "'None — greenfield loop' if this loop truly stands alone"
    )
    NONE_REASON_ERROR = (
        "References (§4): 'None' needs a reason — e.g. 'None — greenfield loop'"
    )

    def _template(self):
        return (TEMPLATES / "artifacts" / "00_seed.md").read_text(encoding="utf-8")

    def _fill_scalar_fields(self, text, core_link="Cuts toward the innermost core."):
        text = text.replace(
            "- **How this loop serves the core:** ",
            f"- **How this loop serves the core:** {core_link}",
            1,
        )
        text = text.replace("- **Core Problem / Goal:** ", "- **Core Problem / Goal:** x", 1)
        text = text.replace("- **Primary User:** ", "- **Primary User:** x", 1)
        text = text.replace("- **Observable Outcome:**", "- **Observable Outcome:** x", 1)
        return text

    def _set_reference(self, text, number, value):
        return re.sub(
            rf"^- \*\*Reference {number}:\*\*.*$",
            f"- **Reference {number}:** {value}",
            text,
            count=1,
            flags=re.M,
        )

    def _filled(self):
        text = self._fill_scalar_fields(self._template())
        return self._set_reference(
            text,
            1,
            "docs/example.md — *why:* tells the specifier which constraints matter",
        )

    def test_pristine_template_missing_entries_in_seed_section_order(self):
        missing = prumo_core.seed_missing_fields(self._template())
        self.assertEqual(
            missing,
            [
                "How this loop serves the core (§1)",
                "Core Problem / Goal (§2)",
                "Primary User (§3)",
                self.NO_REFERENCE_ERROR,
                "Observable Outcome (§7)",
            ],
        )

    def test_missing_displays_cite_current_section_numbers(self):
        # The seed template was renumbered when the core ring was added:
        # problem §1->§2, audience §2->§3, success §6->§7. The validation
        # displays must cite the new numbers (regression pin for the stale-message fix).
        missing = prumo_core.seed_missing_fields(self._template())
        self.assertIn("How this loop serves the core (§1)", missing)
        self.assertIn("Core Problem / Goal (§2)", missing)
        self.assertIn("Primary User (§3)", missing)
        self.assertIn("Observable Outcome (§7)", missing)
        # stale pre-renumbering citations must be gone
        self.assertNotIn("Core Problem / Goal (§1)", missing)
        self.assertNotIn("Primary User (§2)", missing)
        self.assertNotIn("Observable Outcome (§6)", missing)

    def test_filled_passes(self):
        self.assertEqual(prumo_core.seed_missing_fields(self._filled()), [])

    def test_core_link_parenthetical_hint_counts_empty(self):
        text = self._filled()
        text = re.sub(
            r"^- \*\*How this loop serves the core:\*\*.*$",
            "- **How this loop serves the core:** (explain the core link)",
            text,
            count=1,
            flags=re.M,
        )
        self.assertIn("How this loop serves the core (§1)", prumo_core.seed_missing_fields(text))

    def test_core_link_angle_bracket_tokens_count_empty(self):
        for value in ("<core link>", "<part one> <part two>"):
            with self.subTest(value=value):
                text = self._fill_scalar_fields(self._template(), core_link=value)
                text = self._set_reference(
                    text,
                    1,
                    "docs/example.md — *why:* tells the specifier which constraints matter",
                )
                self.assertIn("How this loop serves the core (§1)", prumo_core.seed_missing_fields(text))

    def test_reference_target_without_why_is_decoration(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 2, "docs/example.md")
        missing = prumo_core.seed_missing_fields(text)
        self.assertIn(
            "References (§4): Reference 2 has a target but no why — "
            "a reference without its why is decoration",
            missing,
        )
        # The decoration error does not satisfy the at-least-one requirement.
        self.assertIn(self.NO_REFERENCE_ERROR, missing)

    def test_reference_with_target_and_why_passes(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(
            text,
            1,
            "docs/example.md — *why:* tells the specifier which constraints matter",
        )
        self.assertEqual(prumo_core.seed_missing_fields(text), [])

    def test_markdown_closing_asterisk_is_not_a_rationale(self):
        # In the template's '*why:*' spelling, the closing '*' follows the
        # colon. It is part of the marker, so its presence must not make an
        # otherwise empty rationale look filled.
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 1, "docs/example.md — *why:*")
        missing = prumo_core.seed_missing_fields(text)
        self.assertTrue(any("Reference 1 has a target but no why" in e for e in missing), missing)

    def test_why_marker_is_lenient_and_case_insensitive(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 1, "docs/example.md — WHY: specifier context")
        self.assertEqual(prumo_core.seed_missing_fields(text), [])

    def test_parenthetical_rationale_counts_empty(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 1, "docs/example.md — *why:* (say why)")
        missing = prumo_core.seed_missing_fields(text)
        self.assertTrue(any("Reference 1 has a target but no why" in e for e in missing), missing)

    def test_none_alone_needs_a_reason(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 1, "None")
        missing = prumo_core.seed_missing_fields(text)
        self.assertIn(self.NONE_REASON_ERROR, missing)
        self.assertIn(self.NO_REFERENCE_ERROR, missing)
        self.assertFalse(any("decoration" in e for e in missing), missing)

    def test_none_with_reason_satisfies_references(self):
        for value in (
            "None — greenfield loop",
            "none - greenfield loop",
            "NONE: greenfield loop",
            "None, greenfield loop",
        ):
            with self.subTest(value=value):
                text = self._fill_scalar_fields(self._template())
                text = self._set_reference(text, 1, value)
                self.assertEqual(prumo_core.seed_missing_fields(text), [])

    def test_valid_none_does_not_hide_decoration_on_other_references(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 1, "None — greenfield loop")
        text = self._set_reference(text, 2, "docs/example.md")
        missing = prumo_core.seed_missing_fields(text)
        self.assertTrue(any("Reference 2 has a target but no why" in e for e in missing), missing)
        self.assertNotIn(self.NO_REFERENCE_ERROR, missing)

    def test_target_empty_with_why_filled_counts_as_unfilled(self):
        text = self._fill_scalar_fields(self._template())
        text = self._set_reference(text, 1, "— *why:* rationale without a target")
        missing = prumo_core.seed_missing_fields(text)
        self.assertIn(self.NO_REFERENCE_ERROR, missing)
        self.assertFalse(any("decoration" in e for e in missing), missing)

    def test_reference_line_may_be_deleted_when_another_reference_is_valid(self):
        text = self._filled()
        text = re.sub(r"^- \*\*Reference 2:\*\*.*\n?", "", text, count=1, flags=re.M)
        self.assertEqual(prumo_core.seed_missing_fields(text), [])


class TestUnconfiguredChecks(unittest.TestCase):
    """_unconfigured_gates/_unconfigured_plugins drive both doctor and the
    `next --json` GATE branch (blank commands must never silently pass)."""

    def test_blank_gate_cmd_listed(self):
        cfg = {"gates": [{"name": "Lint", "cmd": ""}, {"name": "Tests", "cmd": "make test"}]}
        self.assertEqual(prumo_core._unconfigured_gates(cfg), ["Lint"])

    def test_whitespace_only_gate_cmd_is_blank(self):
        cfg = {"gates": [{"name": "Lint", "cmd": "   "}]}
        self.assertEqual(prumo_core._unconfigured_gates(cfg), ["Lint"])

    def test_configured_gates_not_listed(self):
        cfg = {"gates": [{"name": "Lint", "cmd": "ruff check ."}]}
        self.assertEqual(prumo_core._unconfigured_gates(cfg), [])

    def test_enabled_blank_plugin_listed(self):
        cfg = {"plugins": [{"name": "visual_proof", "enabled": True, "cmd": ""}]}
        self.assertEqual(prumo_core._unconfigured_plugins(cfg), ["visual_proof"])

    def test_disabled_blank_plugin_not_listed(self):
        # a disabled plugin never runs, so its blank cmd is not a defect
        cfg = {"plugins": [{"name": "visual_proof", "enabled": False, "cmd": ""}]}
        self.assertEqual(prumo_core._unconfigured_plugins(cfg), [])

    def test_enabled_configured_plugin_not_listed(self):
        cfg = {"plugins": [{"name": "visual_proof", "enabled": True, "cmd": "{python} x.py"}]}
        self.assertEqual(prumo_core._unconfigured_plugins(cfg), [])


class TestDefaultConfig(unittest.TestCase):
    def test_worker_constraints_present(self):
        # worker_constraints are injected verbatim into every worker prompt;
        # the default config must ship at least the spec-immutability constraint
        self.assertIn("worker_constraints", prumo_core.DEFAULT_CONFIG)
        self.assertTrue(prumo_core.DEFAULT_CONFIG["worker_constraints"])
        self.assertIn(
            "Never modify .prumo/artifacts/01_spec.md after human approval.",
            prumo_core.DEFAULT_CONFIG["worker_constraints"],
        )

    def test_worker_runner_defaults_to_subagent(self):
        # Headless worker execution is optional and OFF by default: the shipped
        # value means "dispatch a sub-session", exactly as before.
        self.assertEqual(prumo_core.DEFAULT_CONFIG["worker_runner"], "subagent")
        self.assertFalse(prumo_core.worker_runner_configured(prumo_core.DEFAULT_CONFIG))


class TestMachineVocabulary(unittest.TestCase):
    """The 2.0 machine's public vocabulary is exact and non-overlapping."""

    def test_stage_order_is_the_eight_stage_machine(self):
        self.assertEqual(
            prumo_core.STAGE_ORDER,
            ["SEED", "SPEC", "SPEC_APPROVAL", "BUILD", "GATE", "REVIEW", "CHECK", "DONE"],
        )

    def test_stage_sets_match_their_roles(self):
        self.assertEqual(prumo_core.WAIT_HUMAN_STAGES, {"SEED", "SPEC_APPROVAL", "CHECK"})
        self.assertEqual(prumo_core.WORKER_STAGES, {"SPEC", "BUILD", "REVIEW"})
        self.assertEqual(prumo_core.ADVANCE_STAGES, {"SPEC", "BUILD", "REVIEW"})
        self.assertEqual(prumo_core.AMEND_SPEC_STAGES, {"BUILD", "CHECK", "GATE"})

    def test_artifact_set_is_the_v2_contract(self):
        self.assertEqual(
            prumo_core.ARTIFACT_FILES,
            ["00_seed.md", "01_spec.md", "02_evidence.md", "03_review.md"],
        )
        self.assertFalse(set(prumo_core.ARTIFACT_FILES) & {
            "01_sinais.md", "02_prototype_log.md", "03_intent.md", "04_spec.md",
            "05_evidence.md", "06_review.md", "07_release.md", "08_medicoes.md",
            "09_next_loop.md",
        })

    def test_removed_stages_are_not_live_stages(self):
        self.assertTrue(prumo_core.REMOVED_STAGES)
        self.assertFalse(set(prumo_core.STAGE_ORDER) & prumo_core.REMOVED_STAGES)


class TestDashboardDiscoverability(unittest.TestCase):
    """The dashboard is the user's window: the machine must point at it."""

    def test_question_text_ends_with_the_dashboard_hint(self):
        q = {"text": "Pick one.", "purpose": "because", "options": [
            {"label": "Yes", "recommended": True, "description": "d", "command": "seed"},
        ]}
        text = prumo_core._format_question_text(q)
        self.assertIn("watch it live:", text)
        self.assertIn("prumo.py dashboard", text)
        self.assertIn("glossary", text)
        # the hint trails the question; it never precedes the decision itself
        self.assertLess(text.index("Pick one."), text.index("watch it live:"))

    def test_glossary_covers_the_machine_vocabulary(self):
        terms = set()
        groups = []
        for group, entries in prumo_core._DASHBOARD_GLOSSARY:
            groups.append(group)
            for term, definition in entries:
                terms.add(term)
                self.assertGreater(len(definition), 40,
                                   f"glossary entry '{term}' is too thin to teach")
        for needed in (
            "run", "stage", "build pass", "attempt",
            "human checkpoint ◎", "worker stage ▸", "gate ⚙", "Done",
            "spec freeze", "spec hash", "sealed evidence", "blind review",
            "circuit breaker", "audit log", "approver",
            "next-bolt", "steer", "amend-spec", "close-loop", "drop",
            "seed", "spec", "evidence", "bolt report", "review",
            "project core", "North Star",
        ):
            self.assertIn(needed, terms, f"glossary must define '{needed}'")
        self.assertTrue(any("decision" in g.lower() for g in groups))

    def test_glossary_bridges_tokens_and_friendly_names(self):
        text = " ".join(
            definition
            for _group, entries in prumo_core._DASHBOARD_GLOSSARY
            for _term, definition in entries
        )
        # the machine's tokens must be mapped to the friendly page words
        self.assertIn("loop", text)
        self.assertIn("bolt", text)


class TestV2ContractParsing(unittest.TestCase):
    """Small pure checks on the v2 frozen-contract helpers."""

    def test_opt_shape(self):
        o = prumo_core._opt("label", True, "desc", "cmd")
        self.assertEqual(set(o), {"label", "recommended", "description", "command"})

    def test_count_bolt_headings(self):
        text = (
            "## 4. Bolt Execution Plan\n\n"
            "### `Bolt 01`: `Foundation`\n"
            "content\n"
            "### `Bolt 02`: `Feature`\n"
        )
        self.assertEqual(prumo_core.count_bolt_headings(text), 2)

    def _ws_with_spec(self, tmp, text):
        artifacts = tmp / "artifacts"
        artifacts.mkdir()
        (artifacts / "01_spec.md").write_text(text, encoding="utf-8")
        ws = type("WS", (), {})()
        ws.artifact = lambda name, _a=artifacts: _a / name
        return ws

    def test_planned_contract_problem_accepts_a_verifiable_frozen_contract(self):
        text = "## 4. Bolt Execution Plan\n\n### `Bolt 01`: `Foundation`\n### `Bolt 02`: `Feature`\n"
        with tempfile.TemporaryDirectory() as d:
            ws = self._ws_with_spec(Path(d), text)
            state = {"spec_hash": prumo_core.spec_digest_text(text)}
            problem, planned = prumo_core._planned_contract_problem(ws, state)
            self.assertEqual(problem, "")
            self.assertEqual(planned, 2)
            self.assertEqual(prumo_core.frozen_planned_bolt_count(ws, state), 2)

    def test_planned_contract_problem_reports_digest_mismatch(self):
        text = "## 4. Bolt Execution Plan\n\n### `Bolt 01`: `Foundation`\n"
        with tempfile.TemporaryDirectory() as d:
            ws = self._ws_with_spec(Path(d), text)
            state = {"spec_hash": "0" * 64}
            problem, planned = prumo_core._planned_contract_problem(ws, state)
            self.assertIn("digest mismatch", problem)
            self.assertEqual(planned, 0)


if __name__ == "__main__":
    unittest.main()
