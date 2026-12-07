"""Seed field validation gaps (Session 12's core ring, plus §4 references).

`tests/test_unit.py::TestSeedMissingFields` already covers the reference rules
(decoration, the `None — reason` escape, the lenient why marker, parenthetical
rationales, section-number citations). What was missing is the *scalar* side:
one test per requirement, the placeholder rules, and the bare-`None` /
empty-reason escape. Those live here, next to the CLI-level seed gate.
"""

import importlib.util
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_LOOPS = REPO_ROOT / "loops_harness" / "payload" / "core" / "loops.py"
TEMPLATES = REPO_ROOT / "loops_harness" / "payload" / "templates"

spec = importlib.util.spec_from_file_location("loops_core_for_seed_tests", CORE_LOOPS)
loops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loops)

CORE_LINK = "How this loop serves the core (§1)"
PROBLEM = "Core Problem / Goal (§2)"
USER = "Primary User (§3)"
OUTCOME = "Observable Outcome (§7)"
NO_REFERENCE = (
    "References (§4): no references with their why — add one, or write "
    "'None — greenfield loop' if this loop truly stands alone"
)
NONE_REASON = (
    "References (§4): 'None' needs a reason — e.g. 'None — greenfield loop'"
)


class SeedCase(unittest.TestCase):
    """Build seed text from the real template by editing one label at a time."""

    def template(self):
        return (TEMPLATES / "artifacts" / "00_seed.md").read_text(encoding="utf-8")

    def set_scalar(self, text, label, value):
        """Replace the whole `- **label:** ...` line with `value`."""
        return re.sub(
            r"^- \*\*" + re.escape(label) + r":\*\*.*$",
            f"- **{label}:** {value}",
            text,
            count=1,
            flags=re.M,
        )

    def set_reference(self, text, number, value):
        return re.sub(
            rf"^- \*\*Reference {number}:\*\*.*$",
            f"- **Reference {number}:** {value}",
            text,
            count=1,
            flags=re.M,
        )

    def filled(self, core_link="Cuts toward the core."):
        text = self.set_scalar(self.template(), "How this loop serves the core", core_link)
        text = self.set_scalar(text, "Core Problem / Goal", "Ship the slice.")
        text = self.set_scalar(text, "Primary User", "A developer.")
        text = self.set_reference(
            text, 1, "docs/x.md — *why:* pins the contract shape")
        text = self.set_scalar(text, "Observable Outcome", "It runs.")
        return text

    def missing(self, text):
        return loops.seed_missing_fields(text)


class TestSeedRequiredFields(SeedCase):
    """All five requirements, each one isolated."""

    def test_fully_filled_seed_passes(self):
        self.assertEqual(self.missing(self.filled()), [])

    def test_pristine_template_reports_all_five_in_seed_order(self):
        self.assertEqual(
            self.missing(self.template()),
            [CORE_LINK, PROBLEM, USER, NO_REFERENCE, OUTCOME],
        )

    def test_each_scalar_requirement_alone(self):
        """Removing exactly one scalar field reports exactly that field."""
        cases = [
            ("How this loop serves the core", CORE_LINK),
            ("Core Problem / Goal", PROBLEM),
            ("Primary User", USER),
            ("Observable Outcome", OUTCOME),
        ]
        for label, display in cases:
            with self.subTest(label=label):
                text = self.set_scalar(self.filled(), label, "")
                self.assertEqual(self.missing(text), [display])

    def test_each_scalar_requirement_alone_when_line_deleted(self):
        for label, display in [
            ("How this loop serves the core", CORE_LINK),
            ("Core Problem / Goal", PROBLEM),
            ("Primary User", USER),
            ("Observable Outcome", OUTCOME),
        ]:
            with self.subTest(label=label):
                text = re.sub(
                    r"^- \*\*" + re.escape(label) + r":\*\*.*\n?",
                    "", self.filled(), count=1, flags=re.M)
                self.assertIn(display, self.missing(text))

    def test_references_requirement_alone(self):
        text = self.set_reference(self.filled(), 1, "")
        self.assertEqual(self.missing(text), [NO_REFERENCE])

    def test_whitespace_only_scalar_is_empty(self):
        for label in ("Core Problem / Goal", "Primary User", "Observable Outcome"):
            with self.subTest(label=label):
                text = self.set_scalar(self.filled(), label, "    \t ")
                self.assertEqual(len(self.missing(text)), 1, self.missing(text))


class TestSeedPlaceholders(SeedCase):
    """A placeholder is not an answer."""

    def test_parenthetical_only_scalar_counts_empty(self):
        for label in ("Core Problem / Goal", "Primary User", "Observable Outcome"):
            for value in ("(what pain?)", "(e.g. a CLI user)", "( )"):
                with self.subTest(label=label, value=value):
                    text = self.set_scalar(self.filled(), label, value)
                    self.assertEqual(len(self.missing(text)), 1, self.missing(text))

    def test_angle_bracket_placeholder_counts_empty_for_the_core_link(self):
        for value in ("<the goal>", "<first> <second>"):
            with self.subTest(value=value):
                text = self.set_scalar(self.filled(), "How this loop serves the core", value)
                self.assertIn(CORE_LINK, self.missing(text))

    def test_angle_brackets_are_not_treated_as_empty_for_the_other_scalars(self):
        """Documented asymmetry: only the §1 core link treats `<...>` tokens as
        empty. §2/§3/§7 treat angle brackets as ordinary prose (they are often
        literal — `Render <before> and <after>`), so a bracketed value there
        counts as an answer. Pinned here so a change to either side is visible."""
        for label in ("Core Problem / Goal", "Primary User", "Observable Outcome"):
            with self.subTest(label=label):
                text = self.set_scalar(self.filled(), label, "<something>")
                self.assertEqual(self.missing(text), [])

    def test_real_prose_with_angle_brackets_is_an_answer(self):
        text = self.set_scalar(self.filled(), "Core Problem / Goal",
                               "Render <before> and <after> side by side.")
        self.assertEqual(self.missing(text), [])

    def test_parenthetical_hint_inside_real_text_is_an_answer(self):
        text = self.set_scalar(self.filled(), "Primary User",
                               "A developer (working alone, on Linux).")
        self.assertEqual(self.missing(text), [])


class TestSeedNoneEscape(SeedCase):
    """`None — reason` is the one lawful way to have no references."""

    def test_none_with_reason_passes(self):
        for value in ("None — greenfield loop", "None - greenfield loop",
                      "None: greenfield loop", "None, greenfield loop",
                      "none — nothing exists yet"):
            with self.subTest(value=value):
                text = self.set_reference(self.filled(), 1, value)
                self.assertEqual(self.missing(text), [])

    def test_bare_none_needs_a_reason(self):
        text = self.set_reference(self.filled(), 1, "None")
        self.assertEqual(self.missing(text), [NONE_REASON, NO_REFERENCE])

    def test_none_with_an_empty_reason_needs_a_reason(self):
        for value in ("None —", "None:", "None —   ", "None - ,"):
            with self.subTest(value=value):
                text = self.set_reference(self.filled(), 1, value)
                missing = self.missing(text)
                self.assertIn(NONE_REASON, missing, missing)
                self.assertIn(NO_REFERENCE, missing, missing)

    def test_none_escape_satisfies_the_requirement_by_itself(self):
        """A valid None escape with no other reference line at all passes §4."""
        text = self.filled()
        text = self.set_reference(text, 1, "None — greenfield loop")
        text = self.set_reference(text, 2, "")
        self.assertEqual(self.missing(text), [])


class TestSeedReferencesWhitespace(SeedCase):
    """The reference rows the shipped template actually ships are unfilled."""

    def test_template_reference_rows_are_unfilled_not_decoration(self):
        """Both shipped rows are `— *why:* ` with an empty target: unfilled, so
        they must not be reported as decoration."""
        missing = self.missing(self.template())
        self.assertFalse([e for e in missing if "decoration" in e], missing)
        self.assertIn(NO_REFERENCE, missing)

    def test_a_why_only_row_is_unfilled_not_decoration(self):
        text = self.set_reference(self.filled(), 1, "")
        text = self.set_reference(text, 2, "— *why:* a rationale with no target")
        self.assertEqual(self.missing(text), [NO_REFERENCE])

    def test_multiple_decorations_are_each_reported(self):
        text = self.set_reference(self.filled(), 1, "docs/a.md")
        text = self.set_reference(text, 2, "docs/b.md")
        missing = self.missing(text)
        self.assertIn("References (§4): Reference 1 has a target but no why — "
                      "a reference without its why is decoration", missing)
        self.assertIn("References (§4): Reference 2 has a target but no why — "
                      "a reference without its why is decoration", missing)
        self.assertIn(NO_REFERENCE, missing)


if __name__ == "__main__":
    unittest.main()
