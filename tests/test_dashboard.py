"""The dashboard: a live, read-only HTML page tracking the loop.

Pins the contract that makes it safe to leave running in a tab:

- it re-renders from live files on every request (no cache, no state);
- a GET never mutates state.json, config.json or audit.json — it never
  records a poll, never audits, leaves every file byte-identical;
- the page shows where the loop is (stage path, current marked), the key
  facts, the pending question with its purpose, what the loop is cutting
  toward, and the decision log drawn from the audit trail;
- everything user-authored is HTML-escaped;
- a missing or corrupt state.json renders an explanatory page, not a 500.
"""

import importlib.util
import html as _html
import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from tests.test_human_path import HumanPathFixture


class DashboardCase(HumanPathFixture, unittest.TestCase):
    """The human-path workspace fixture, with dashboard-specific helpers."""

    def load_core(self):
        spec = importlib.util.spec_from_file_location("prumo_dash", self.prumo_py)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def render(self):
        mod = self.load_core()
        return mod._render_dashboard(mod.Workspace(str(self.target / ".prumo")))

    def drive_to_choose_scope(self):
        self.run_cmd("core", "--init")
        core = json.loads((self.target / ".prumo" / "core.json").read_text(encoding="utf-8"))
        core.update({
            "project": "Demo", "about": "a demo", "solves": "a need",
            "innermost_core": "the core",
        })
        core["inspirations"] = [
            {"name": "n", "what": "w", "why": "y", "take": "t", "leave": "l"},
        ]
        core["anti_inspirations"] = [{"refuses": "r", "because": "b"}]
        self.write(".prumo/core.json", json.dumps(core, indent=2))
        self.run_cmd("core", "--render-md")
        self.run_cmd("next")
        self.fill_seed()
        self.run_cmd("seed")
        self.fill_sinais()
        self.run_cmd("advance")


class TestRender(DashboardCase):

    def test_page_shows_where_the_loop_is(self):
        self.drive_to_choose_scope()
        page = self.render()
        self.assertIn('<span class="chip human current">Choose scope</span>', page)
        # stages before the current one are marked done
        self.assertIn('<span class="chip human done">Seed</span>', page)
        self.assertIn('<span class="chip worker done">Scan</span>', page)
        self.assertIn("Key facts", page)
        self.assertIn("Choose scope (3/16)", page)

    def test_page_shows_the_question_with_its_purpose(self):
        self.drive_to_choose_scope()
        page = self.render()
        self.assertIn("Which scope serves it?", page)
        self.assertIn('class="purpose"', page)
        self.assertIn("run 01 cuts toward: print a greeting from a CLI", page)
        self.assertIn("Option A: Minimal hello CLI", page)
        self.assertIn("run: ", page)

    def test_page_shows_what_the_loop_is_cutting_toward(self):
        self.drive_to_choose_scope()
        page = self.render()
        self.assertIn("This run is cutting toward", page)
        self.assertIn("print a greeting from a CLI", page)

    def test_page_shows_the_decision_log_newest_first(self):
        self.drive_to_choose_scope()
        page = self.render()
        self.assertIn("How you got here", page)
        self.assertIn("Seed approved — scanning begins", page)
        self.assertIn("Worker output accepted", page)
        # the seed decision row names the approver
        self.assertIn("approved by: Ana Silva", page)

    def test_page_shows_the_pending_directive(self):
        self.drive_to_choose_scope()
        page = self.render()
        self.assertIn("Pending", page)
        self.assertIn("WAIT_HUMAN", page)

    def test_breaker_state_is_shown_loudly(self):
        self.drive_to_choose_scope()
        state_path = self.target / ".prumo" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["circuit_broken"] = True
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        page = self.render()
        self.assertIn("circuit breaker tripped", page)
        self.assertIn("The circuit breaker tripped.", page)

    def test_done_state_is_shown(self):
        self.drive_to_choose_scope()
        state_path = self.target / ".prumo" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["stage"] = "DONE"
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        page = self.render()
        self.assertIn("run complete", page)

    def test_user_content_is_escaped(self):
        self.drive_to_choose_scope()
        seed = self.target / ".prumo" / "artifacts" / "00_seed.md"
        seed.write_text(
            seed.read_text(encoding="utf-8").replace(
                "print a greeting from a CLI",
                "print <script>alert(1)</script> from a CLI"),
            encoding="utf-8",
        )
        page = self.render()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn(_html.escape("<script>alert(1)</script>"), page)

    def test_missing_state_renders_an_error_page(self):
        (self.target / ".prumo" / "state.json").unlink()
        page = self.render()
        self.assertIn("state.json not found", page)
        self.assertIn("Prumo dashboard", page)

    def test_corrupt_state_renders_an_error_page(self):
        (self.target / ".prumo" / "state.json").write_text("{nope", encoding="utf-8")
        page = self.render()
        self.assertIn("could not be read", page)

    def test_the_page_auto_refreshes(self):
        page = self.render()
        self.assertIn('<meta http-equiv="refresh" content="2">', page)


class TestServer(DashboardCase):
    """The HTTP contract: live, read-only, total."""

    def serve(self):
        mod = self.load_core()
        ws = mod.Workspace(str(self.target / ".prumo"))
        srv = mod.make_dashboard_server(ws, "127.0.0.1", 0)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return f"http://127.0.0.1:{srv.server_address[1]}/"

    def get(self, url, path="/"):
        req = urllib.request.Request(url.rstrip("/") + path)
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8")

    def snapshot(self):
        base = self.target / ".prumo"
        return {
            name: (base / name).read_bytes()
            for name in ("state.json", "config.json", "audit.log")
            if (base / name).exists()
        }

    def test_gets_serve_the_live_page(self):
        self.drive_to_choose_scope()
        url = self.serve()
        status, headers, body = self.get(url)
        self.assertEqual(status, 200)
        self.assertTrue(headers.get("Content-Type", "").startswith("text/html"))
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn('<span class="chip human current">Choose scope</span>', body)
        self.assertIn("Which scope serves it?", body)

    def test_gets_never_mutate_the_workspace(self):
        self.drive_to_choose_scope()
        url = self.serve()
        before = self.snapshot()
        for _ in range(3):
            self.get(url)
        self.assertEqual(self.snapshot(), before,
                         "a dashboard GET must leave every file byte-identical")

    def test_unknown_path_is_a_404(self):
        url = self.serve()
        req = urllib.request.Request(url.rstrip("/") + "/nope")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 404)
        cm.exception.close()

    def test_the_page_tracks_a_transition(self):
        self.drive_to_choose_scope()
        url = self.serve()
        _, _, body1 = self.get(url)
        self.assertIn('<span class="chip human current">Choose scope</span>', body1)
        # the human decides; the next render reflects it without a restart
        self.run_cmd("next")
        self.run_cmd("choose", "--option", "A")
        _, _, body2 = self.get(url)
        self.assertIn('<span class="chip worker current">Prototype</span>', body2)
        self.assertIn("DISPATCH_WORKER", body2)


if __name__ == "__main__":
    unittest.main()
