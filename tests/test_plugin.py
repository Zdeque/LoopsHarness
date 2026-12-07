"""web_visual plugin tests using a fake playwright package on PYTHONPATH."""

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN = REPO_ROOT / "loops_harness" / "payload" / "plugins" / "web_visual.py"

FAKE_PLAYWRIGHT = textwrap.dedent('''
    """Fake playwright package for testing web_visual.py without a browser.

    Behavior is keyed off the URL path:
      /clean          -> no issues
      /overflow       -> scrollWidth > clientWidth
      /console-error  -> emits console error messages
      /http404        -> emits a 404 response
      /navfail        -> goto raises
    """

    class Msg:
        def __init__(self, type_, text):
            self.type = type_
            self.text = text

    class Resp:
        def __init__(self, status, url):
            self.status = status
            self.url = url

    class Page:
        def __init__(self):
            self.handlers = {"console": [], "response": []}
            self.url = ""

        def on(self, event, handler):
            self.handlers.setdefault(event, []).append(handler)

        def goto(self, url, wait_until=None, timeout=None):
            self.url = url
            if "/navfail" in url:
                raise RuntimeError("connection refused")
            if "/console-error" in url:
                for h in self.handlers.get("console", []):
                    h(Msg("error", "TypeError: x is not a function"))
                    h(Msg("log", "ignore me"))
            if "/http404" in url:
                for h in self.handlers.get("response", []):
                    h(Resp(404, url + "/missing.css"))
                    h(Resp(200, url))

        def screenshot(self, path=None, full_page=False):
            with open(path, "wb") as fh:
                fh.write(b"fake-png")

        def evaluate(self, js):
            if "scrollWidth" in js:
                return 2000 if "/overflow" in self.url else 1000
            if "clientWidth" in js:
                return 1000
            return 0

    class Context:
        def new_page(self):
            return Page()

        def close(self):
            pass

    class Browser:
        def new_context(self, viewport=None, color_scheme=None):
            return Context()

        def close(self):
            pass

    class Chromium:
        def launch(self):
            return Browser()

    class PW:
        chromium = Chromium()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def sync_playwright():
        return PW()
''')


def write_fake_package(root):
    pkg = root / "playwright"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    sync = pkg / "sync_api.py"
    sync.write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
    return root


class PluginCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.fake_root = tmp / "fakepy"
        write_fake_package(self.fake_root)
        self.out_dir = tmp / "evidence"

    def tearDown(self):
        self.tmp.cleanup()

    def run_plugin(self, *args):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.fake_root) + os.pathsep + env.get("PYTHONPATH", "")
        return subprocess.run(
            [sys.executable, str(PLUGIN), *args, "--out-dir", str(self.out_dir)],
            capture_output=True, text=True, env=env,
        )

    def test_clean_page_passes(self):
        r = self.run_plugin("--urls", "/clean")
        self.assertEqual(r.returncode, 0, r.stderr)
        shots = list(self.out_dir.glob("*.png"))
        # 1 url x 2 viewports x 2 schemes = 4 screenshots
        self.assertEqual(len(shots), 4, f"expected 4 screenshots, got {len(shots)}")
        names = [p.name for p in shots]
        self.assertTrue(any("1440x900_light" in n for n in names))
        self.assertTrue(any("390x844_dark" in n for n in names))

    def test_horizontal_overflow_fails(self):
        r = self.run_plugin("--urls", "/overflow")
        self.assertEqual(r.returncode, 1)
        self.assertIn("horizontal overflow", r.stderr + r.stdout)

    def test_console_error_fails(self):
        r = self.run_plugin("--urls", "/console-error")
        self.assertEqual(r.returncode, 1)
        self.assertIn("console.error", r.stderr + r.stdout)

    def test_http_404_fails(self):
        r = self.run_plugin("--urls", "/http404")
        self.assertEqual(r.returncode, 1)
        self.assertIn("404", r.stderr + r.stdout)

    def test_navigation_failure_fails(self):
        r = self.run_plugin("--urls", "/navfail")
        self.assertEqual(r.returncode, 1)
        self.assertIn("navigation failed", (r.stderr + r.stdout).lower())

    def test_mixed_urls_report_per_page(self):
        r = self.run_plugin("--urls", "/clean,/overflow")
        self.assertEqual(r.returncode, 1)
        output = r.stderr + r.stdout
        self.assertIn("horizontal overflow", output)

    def test_screenshot_naming_uses_prefix(self):
        r = self.run_plugin("--urls", "/clean", "--prefix", "bolt_07")
        self.assertEqual(r.returncode, 0, r.stderr)
        names = [p.name for p in self.out_dir.glob("*.png")]
        self.assertTrue(all(n.startswith("bolt_07_") for n in names), names)

    def test_no_playwright_exits_1_with_instructions(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep  # empty: no fake package
        r = subprocess.run(
            [sys.executable, str(PLUGIN), "--urls", "/clean"],
            capture_output=True, text=True, env=env,
        )
        # may pass if playwright is really installed; otherwise expect the install hint
        if r.returncode != 0:
            self.assertIn("pip install playwright", r.stderr)


if __name__ == "__main__":
    unittest.main()
