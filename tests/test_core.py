"""The project core (Sessions 11-12): validation, drift, and the North Star.

`core.json` is the source of truth and `core.md` is its deterministic render,
written only by `core --render-md`. These tests exercise `validate_core` and
`build_north_star_block` directly — the surfaces the CLI, `doctor`, `seed` and
`dispatch_prompt` all depend on — plus the CLI gate that refuses a loop whose
core is invalid.
"""

import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_PY = REPO_ROOT / "prumo" / "payload" / "core" / "prumo.py"

spec = importlib.util.spec_from_file_location("prumo_core_for_core_tests", CORE_PY)
prumo_core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prumo_core)


def valid_core_data():
    """A complete, valid core.json payload (independent of the shipped template)."""
    return {
        "project": "Test project",
        "written_at": "2026-01-01",
        "approved_by": "Ana",
        "last_revised": "2026-01-01",
        "about": "A test project exercising deterministic prumo_core.",
        "solves": "It keeps test prumo_core small and tied to human approval.",
        "innermost_core": "Human-steered prumo_core with deterministic gates.",
        "inspirations": [
            {
                "name": "Unix pipelines",
                "what": "Small tools composed through explicit contracts.",
                "why": "They show that narrow contracts keep automation inspectable.",
                "take": "Prefer deterministic handoffs and plain-text artifacts.",
                "leave": "Do not copy shell-specific implementation details.",
            }
        ],
        "anti_inspirations": [
            {
                "refuses": "Autonomous agents making human direction decisions",
                "because": "Direction belongs to the human; the machine enforces process.",
            }
        ],
    }


class CoreWorkspaceCase(unittest.TestCase):
    """A bare .prumo/ workspace with a writable core.json/core.md pair."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = prumo_core.Workspace(str(Path(self.tmp.name) / "repo" / ".prumo"))
        self.ws.workspace.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def write_json(self, data):
        """Write core.json from a Python value (json.dumps handles non-strings)."""
        self.ws.core_json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def write_raw(self, text):
        self.ws.core_json_path.write_text(text, encoding="utf-8")

    def write_md(self, text):
        self.ws.core_md_path.write_text(text, encoding="utf-8")

    def write_valid_pair(self, data=None):
        """Write a *renderable* pair (render_core_md requires every key)."""
        data = data if data is not None else valid_core_data()
        self.write_json(data)
        self.write_md(prumo_core.render_core_md(data))
        return data

    def write_json_with_md(self, data, md="placeholder render\n"):
        """Write core.json from `data` with an arbitrary core.md.

        The field-level tests below must not require the payload to be
        renderable: render_core_md raises on a missing key by design (it is
        only ever called on data that already passed validation), and the
        point here is the diagnostic for the missing key.
        """
        self.write_json(data)
        self.write_md(md)
        return data

    def errors_of(self):
        ok, errors = prumo_core.validate_core(self.ws)
        return ok, errors

    def assert_invalid(self, needle):
        ok, errors = self.errors_of()
        self.assertFalse(ok, f"expected an invalid core; errors were {errors}")
        self.assertTrue(
            any(needle in e for e in errors),
            f"expected an error containing {needle!r}; got {errors}",
        )
        return errors

    def assert_valid(self):
        ok, errors = self.errors_of()
        self.assertEqual((ok, errors), (True, []), f"expected a valid core, got {errors}")


class TestValidateCoreValid(CoreWorkspaceCase):
    """The happy path, and the drift rule that makes core.md provably a render."""

    def test_complete_core_is_valid(self):
        self.write_valid_pair()
        self.assert_valid()

    def test_shipped_template_is_the_blank_interview_form(self):
        """The template core.json is the blank interview form: renderable, and
        invalid until the human's answers fill it (it lists every field)."""
        tpl = (REPO_ROOT / "prumo" / "payload" / "templates" / "core.json")
        data = json.loads(tpl.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {k for k, _ in prumo_core.CORE_REQUIRED_STRINGS}
                         | {"inspirations", "anti_inspirations"})
        self.write_json_with_md(data, prumo_core.render_core_md(data))
        ok, errors = self.errors_of()
        self.assertFalse(ok, "the blank form must not validate as a finished core")
        for key, _guidance in prumo_core.CORE_REQUIRED_STRINGS:
            self.assertTrue(any(f"core.json: {key} is empty" in e for e in errors), errors)

    def test_extra_keys_are_ignored(self):
        data = valid_core_data()
        data["something_else"] = "not validated"
        self.write_valid_pair(data)
        self.assert_valid()

    def test_validation_is_never_raising_on_any_shape(self):
        """validate_core promises "never raises" — prove it on hostile shapes."""
        shapes = [
            {}, [], "a string", 42, None, {"about": None},
            {"inspirations": "not a list"}, {"anti_inspirations": {}},
            {"inspirations": [None, 1, "x"]},
            {"anti_inspirations": [None, [], {"refuses": 1}]},
            {"about": ["a", "list"], "inspirations": [{"name": ["x"]}]},
        ]
        for shape in shapes:
            with self.subTest(shape=shape):
                self.write_json(shape)
                self.write_md("irrelevant\n")
                ok, errors = prumo_core.validate_core(self.ws)
                self.assertFalse(ok)
                self.assertTrue(errors)


class TestValidateCoreMissingFiles(CoreWorkspaceCase):
    """Missing or unreadable files, reported first and with a fix command."""

    def test_both_files_missing(self):
        errors = self.assert_invalid("core.json: missing")
        self.assertTrue(any(e.startswith("core.md: missing") for e in errors), errors)
        self.assertIn(prumo_core.CORE_RENDER_FIX, " ".join(errors),
                      "a missing core.md must name the render command that fixes it")

    def test_missing_core_md_only(self):
        self.write_json(valid_core_data())
        errors = self.assert_invalid("core.md: missing")
        self.assertTrue(any(prumo_core.CORE_RENDER_FIX in e for e in errors), errors)

    def test_missing_core_json_only(self):
        self.write_md("hand written\n")
        self.assert_invalid("core.json: missing")

    def test_empty_core_json(self):
        self.write_raw("   \n\n")
        self.write_md("x\n")
        self.assert_invalid("core.json: file is empty")

    def test_empty_core_md(self):
        self.write_json(valid_core_data())
        self.write_md("  \n")
        self.assert_invalid("core.md: file is empty")


class TestValidateCoreRequiredStrings(CoreWorkspaceCase):
    """Each required scalar: missing, empty, placeholder, wrong type."""

    def test_each_required_string_reported_when_missing(self):
        for key, _guidance in prumo_core.CORE_REQUIRED_STRINGS:
            with self.subTest(key=key):
                data = valid_core_data()
                del data[key]
                self.write_json_with_md(data)
                self.assert_invalid(f"core.json: {key} is missing")

    def test_each_required_string_reported_when_empty(self):
        for key, _guidance in prumo_core.CORE_REQUIRED_STRINGS:
            with self.subTest(key=key):
                data = valid_core_data()
                data[key] = "   "
                self.write_json_with_md(data)
                self.assert_invalid(f"core.json: {key} is empty")

    def test_each_required_string_reported_when_a_placeholder(self):
        for key, _guidance in prumo_core.CORE_REQUIRED_STRINGS:
            with self.subTest(key=key):
                data = valid_core_data()
                data[key] = "<the project name>"
                self.write_json_with_md(data)
                self.assert_invalid(f"core.json: {key} is an unresolved placeholder")

    def test_placeholder_detection_is_whole_value_only(self):
        """Real prose that merely contains angle brackets is not a placeholder."""
        data = valid_core_data()
        data["about"] = "A tool that compares <before> and <after> renders."
        self.write_valid_pair(data)
        self.assert_valid()
        # ...while a value made only of <...> tokens is
        data["about"] = "<first> <second>"
        self.write_json_with_md(data)
        self.assert_invalid("core.json: about is an unresolved placeholder")

    def test_each_required_string_reported_when_not_a_string(self):
        for key, _guidance in prumo_core.CORE_REQUIRED_STRINGS:
            for bad in (42, ["a"], {"x": 1}, None, True):
                with self.subTest(key=key, bad=bad):
                    data = valid_core_data()
                    data[key] = bad
                    self.write_json_with_md(data)
                    self.assert_invalid(f"core.json: {key} must be a string")


class TestValidateCoreInspirations(CoreWorkspaceCase):
    """inspirations: present, a list, non-empty, objects with five strings."""

    def test_inspirations_missing(self):
        data = valid_core_data()
        del data["inspirations"]
        self.write_json_with_md(data)
        self.assert_invalid("core.json: inspirations is missing")

    def test_inspirations_empty(self):
        data = valid_core_data()
        data["inspirations"] = []
        self.write_json_with_md(data)
        self.assert_invalid("core.json: inspirations is empty")

    def test_inspirations_wrong_type(self):
        data = valid_core_data()
        data["inspirations"] = {"name": "x"}
        self.write_json_with_md(data)
        self.assert_invalid("core.json: inspirations must be a list")

    def test_inspiration_entry_not_an_object(self):
        data = valid_core_data()
        data["inspirations"] = ["Unix pipelines"]
        self.write_json_with_md(data)
        self.assert_invalid("core.json: inspirations[0] must be an object")

    def test_each_inspiration_field_required(self):
        for key, _guidance in prumo_core.CORE_INSPIRATION_FIELDS:
            with self.subTest(key=key):
                data = valid_core_data()
                del data["inspirations"][0][key]
                self.write_json_with_md(data)
                self.assert_invalid(f"core.json: inspirations[0].{key} is missing")

    def test_inspiration_why_is_required_not_decoration(self):
        data = valid_core_data()
        data["inspirations"][0]["why"] = ""
        self.write_json_with_md(data)
        errors = self.assert_invalid("core.json: inspirations[0].why is empty")
        self.assertTrue(any("why does this reference matter to the project?" in e
                            for e in errors), errors)

    def test_second_inspiration_is_validated_too(self):
        data = valid_core_data()
        data["inspirations"].append({"name": "Second", "what": "w", "why": "",
                                     "take": "t", "leave": "l"})
        self.write_json_with_md(data)
        self.assert_invalid("core.json: inspirations[1].why is empty")


class TestValidateCoreAntiInspirations(CoreWorkspaceCase):
    """anti_inspirations: negative space is design, so it is required too."""

    def test_anti_inspirations_missing(self):
        data = valid_core_data()
        del data["anti_inspirations"]
        self.write_json_with_md(data)
        self.assert_invalid("core.json: anti_inspirations is missing")

    def test_anti_inspirations_empty(self):
        data = valid_core_data()
        data["anti_inspirations"] = []
        self.write_json_with_md(data)
        self.assert_invalid("core.json: anti_inspirations is empty")

    def test_anti_inspirations_wrong_type(self):
        data = valid_core_data()
        data["anti_inspirations"] = "nothing"
        self.write_json_with_md(data)
        self.assert_invalid("core.json: anti_inspirations must be a list")

    def test_anti_inspiration_entry_not_an_object(self):
        data = valid_core_data()
        data["anti_inspirations"] = [7]
        self.write_json_with_md(data)
        self.assert_invalid("core.json: anti_inspirations[0] must be an object")

    def test_each_anti_inspiration_field_required(self):
        for key, _guidance in prumo_core.CORE_ANTI_FIELDS:
            with self.subTest(key=key):
                data = valid_core_data()
                del data["anti_inspirations"][0][key]
                self.write_json_with_md(data)
                self.assert_invalid(f"core.json: anti_inspirations[0].{key} is missing")

    def test_anti_inspiration_placeholder(self):
        data = valid_core_data()
        data["anti_inspirations"][0]["refuses"] = "<something we refuse>"
        self.write_json_with_md(data)
        self.assert_invalid("core.json: anti_inspirations[0].refuses is an unresolved placeholder")


class TestValidateCoreJsonShapes(CoreWorkspaceCase):
    """Malformed JSON and non-dict top levels never traceback."""

    def test_malformed_json(self):
        self.write_raw("{ not json\n")
        self.write_md("x\n")
        errors = self.assert_invalid("core.json: invalid JSON")
        self.assertTrue(any("line 1" in e for e in errors), errors)

    def test_non_dict_top_level(self):
        for blob, kind in (("[1, 2]\n", "list"), ('"a string"\n', "str"),
                           ("42\n", "int"), ("null\n", "NoneType")):
            with self.subTest(blob=blob):
                self.write_raw(blob)
                self.write_md("x\n")
                self.assert_invalid(f"core.json: top-level value must be an object, got {kind}")

    def test_non_utf8_core_json(self):
        self.ws.core_json_path.write_bytes(b"\xff\xfe\x00not utf8")
        self.write_md("x\n")
        self.assert_invalid("core.json: not valid UTF-8")

    def test_non_utf8_core_md(self):
        self.write_json(valid_core_data())
        self.ws.core_md_path.write_bytes(b"\xff\xfe\x00not utf8")
        self.assert_invalid("core.md: not valid UTF-8")


class TestValidateCoreDrift(CoreWorkspaceCase):
    """core.md must equal render_core_md(core.json) byte-for-byte."""

    def test_hand_edited_core_md_is_drift(self):
        data = self.write_valid_pair()
        self.write_md(prumo_core.render_core_md(data) + "\nhand edit\n")
        errors = self.assert_invalid("core.md: differs from the deterministic render")
        self.assertTrue(any(prumo_core.CORE_RENDER_FIX in e for e in errors), errors)

    def test_render_is_deterministic(self):
        data = valid_core_data()
        first = prumo_core.render_core_md(data)
        self.assertEqual(first, prumo_core.render_core_md(copy.deepcopy(data)))
        # and it does not mutate its input
        self.assertEqual(data, valid_core_data())

    def test_render_carries_every_core_field(self):
        data = valid_core_data()
        md = prumo_core.render_core_md(data)
        for key in ("about", "solves", "innermost_core"):
            self.assertIn(data[key], md, f"the render omits {key}")
        insp = data["inspirations"][0]
        for key in ("name", "what", "why", "take", "leave"):
            self.assertIn(insp[key], md, f"the render omits inspirations[0].{key}")
        anti = data["anti_inspirations"][0]
        for key in ("refuses", "because"):
            self.assertIn(anti[key], md, f"the render omits anti_inspirations[0].{key}")

    def test_drift_is_only_checked_when_fields_are_valid(self):
        """An invalid core.json reports field errors, not a misleading drift error."""
        data = valid_core_data()
        data["about"] = ""
        self.write_json(data)
        self.write_md("something entirely different\n")
        errors = self.assert_invalid("core.json: about is empty")
        self.assertFalse(any("differs from the deterministic render" in e for e in errors),
                         f"drift must not mask field errors: {errors}")

    def test_whitespace_only_difference_is_still_drift(self):
        data = self.write_valid_pair()
        self.write_md(prumo_core.render_core_md(data) + " ")
        self.assert_invalid("core.md: differs from the deterministic render")


class TestNorthStarBlock(CoreWorkspaceCase):
    """build_north_star_block: the core, rendered as injected worker context."""

    def seed_text(self):
        return (REPO_ROOT / "prumo" / "payload" / "templates"
                / "artifacts" / "00_seed.md").read_text(encoding="utf-8")

    def write_seed(self, text=None):
        self.ws.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.ws.artifact("00_seed.md").write_text(text or self.seed_text(), encoding="utf-8")

    def test_empty_when_core_missing(self):
        self.write_seed()
        self.assertEqual(prumo_core.build_north_star_block(self.ws), "")

    def test_empty_when_core_malformed(self):
        self.write_raw("{ not json")
        self.write_md("x")
        self.write_seed()
        self.assertEqual(prumo_core.build_north_star_block(self.ws), "")

    def test_empty_when_core_has_drifted(self):
        data = self.write_valid_pair()
        self.write_md(prumo_core.render_core_md(data) + "\nhand edit\n")
        self.write_seed()
        self.assertEqual(prumo_core.build_north_star_block(self.ws), "")

    def test_empty_when_an_inspiration_has_no_why(self):
        data = valid_core_data()
        data["inspirations"][0]["why"] = ""
        self.write_json_with_md(data)
        self.write_seed()
        self.assertEqual(prumo_core.build_north_star_block(self.ws), "",
                         "a core that fails validation must inject nothing")

    def test_block_carries_the_core_and_its_references(self):
        data = self.write_valid_pair()
        self.write_seed()
        block = prumo_core.build_north_star_block(self.ws)
        self.assertTrue(block.startswith(prumo_core.NORTH_STAR_HEADER + "\n"), block[:120])
        for key in ("about", "solves", "innermost_core"):
            self.assertIn(data[key], block, f"the block omits {key}")
        insp = data["inspirations"][0]
        self.assertIn(insp["name"], block)
        self.assertIn(insp["why"], block, "a reference must carry its why into the block")
        self.assertIn(insp["take"], block)
        self.assertIn(insp["leave"], block)
        anti = data["anti_inspirations"][0]
        self.assertIn(anti["refuses"], block)
        self.assertIn(anti["because"], block)
        self.assertIn("**What we refuse to become:**", block)

    def test_block_carries_the_seed_goal_serves_outcome_and_references(self):
        self.write_valid_pair()
        text = self.seed_text()
        text = text.replace("- **How this loop serves the core:** ",
                            "- **How this loop serves the core:** Cuts a slice.", 1)
        text = text.replace("- **Core Problem / Goal:** ",
                            "- **Core Problem / Goal:** Ship the slice.", 1)
        text = text.replace("- **Observable Outcome:**",
                            "- **Observable Outcome:** It runs.", 1)
        text = text.replace(
            "- **Reference 1:**  — *why:* ",
            "- **Reference 1:** docs/x.md — *why:* pins the contract shape",
        )
        self.write_seed(text)
        block = prumo_core.build_north_star_block(self.ws)
        self.assertIn("**This loop's goal:** Ship the slice.", block)
        self.assertIn("**How this loop serves the core:** Cuts a slice.", block)
        self.assertIn("**Expected observable outcome:** It runs.", block)
        self.assertIn("**Loop references and why:**", block)
        self.assertIn("- docs/x.md — pins the contract shape", block)

    def test_block_omits_empty_seed_lines_instead_of_printing_empty_labels(self):
        self.write_valid_pair()
        self.write_seed()  # the pristine template: every seed field is empty
        block = prumo_core.build_north_star_block(self.ws)
        self.assertNotIn("**This loop's goal:**", block)
        self.assertNotIn("**How this loop serves the core:**", block)
        self.assertNotIn("**Expected observable outcome:**", block)
        self.assertNotIn("**Loop references and why:**", block)

    def test_block_omits_parenthetical_seed_hints(self):
        self.write_valid_pair()
        text = self.seed_text()
        text = text.replace("- **Core Problem / Goal:** ",
                            "- **Core Problem / Goal:** (what pain?)", 1)
        self.write_seed(text)
        self.assertNotIn("**This loop's goal:**",
                         prumo_core.build_north_star_block(self.ws))

    def test_block_without_a_seed_file_still_renders_the_core(self):
        data = self.write_valid_pair()
        self.assertFalse(self.ws.artifact("00_seed.md").exists())
        block = prumo_core.build_north_star_block(self.ws)
        self.assertIn(data["about"], block)
        self.assertNotIn("**This loop's goal:**", block)

    def test_none_escape_reference_reaches_the_block(self):
        self.write_valid_pair()
        text = self.seed_text()
        text = text.replace(
            "- **Reference 1:**  — *why:* ",
            "- **Reference 1:** None — greenfield loop",
        )
        self.write_seed(text)
        self.assertIn("- None — greenfield loop",
                      prumo_core.build_north_star_block(self.ws))

    def test_block_is_deterministic(self):
        self.write_valid_pair()
        self.write_seed()
        self.assertEqual(prumo_core.build_north_star_block(self.ws),
                         prumo_core.build_north_star_block(self.ws))

    def test_block_never_names_the_core_files_as_inputs(self):
        """The block is injected text; it must not read as a file-access grant."""
        self.write_valid_pair()
        self.write_seed()
        block = prumo_core.build_north_star_block(self.ws)
        self.assertNotIn(".prumo/core.md", block)
        self.assertNotIn(".prumo/core.json", block)


class TestBuildNorthStarReachesEveryWorkerPrompt(unittest.TestCase):
    """dispatch_prompt puts the block first, for all seven workers."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = prumo_core.Workspace(str(Path(self.tmp.name) / "repo" / ".prumo"))
        self.ws.workspace.mkdir(parents=True, exist_ok=True)
        self.ws.artifacts_dir.mkdir(parents=True, exist_ok=True)
        data = valid_core_data()
        self.ws.core_json_path.write_text(json.dumps(data), encoding="utf-8")
        self.ws.core_md_path.write_text(prumo_core.render_core_md(data), encoding="utf-8")
        self.data = data
        self.state = dict(prumo_core.DEFAULT_STATE)
        self.cfg = copy.deepcopy(prumo_core.DEFAULT_CONFIG)

    def tearDown(self):
        self.tmp.cleanup()

    def test_every_stage_prompt_opens_with_the_block(self):
        for stage in sorted(prumo_core.WORKER_STAGES):
            with self.subTest(stage=stage):
                prompt = prumo_core.dispatch_prompt(stage, self.state, self.cfg, self.ws)
                self.assertTrue(
                    prompt.startswith(
                        f"DISPATCH_WORKER [{stage}]\n\n{prumo_core.NORTH_STAR_HEADER}\n"),
                    f"{stage}: {prompt[:160]!r}",
                )
                self.assertIn(self.data["about"], prompt)
                self.assertIn(self.data["anti_inspirations"][0]["refuses"], prompt)

    def test_every_stage_prompt_without_a_core_has_no_block(self):
        self.ws.core_json_path.unlink()
        self.ws.core_md_path.unlink()
        for stage in sorted(prumo_core.WORKER_STAGES):
            with self.subTest(stage=stage):
                prompt = prumo_core.dispatch_prompt(stage, self.state, self.cfg, self.ws)
                self.assertNotIn(prumo_core.NORTH_STAR_HEADER, prompt)
                self.assertTrue(prompt.startswith(f"DISPATCH_WORKER [{stage}]\n\nRole: "),
                                f"{stage}: {prompt[:120]!r}")


if __name__ == "__main__":
    unittest.main()
