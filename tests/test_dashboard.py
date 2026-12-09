"""The dashboard: a live, read-only HTML page tracking the v2 loop.

The page must re-render from live files on every request, never mutate the
workspace, show the eight-stage path and current CHECK question honestly, and
degrade to an explanatory page rather than a 500 when state is missing or
corrupt.
"""

import importlib.util
import html as _html
import json
import threading
import unittest
import urllib.error
import urllib.request

from tests.test_prumo_flow import PrumoTestCase, load_state, write_state


class DashboardCase(PrumoTestCase):
    """The cached v2 workspace fixture, with dashboard-specific helpers."""

    def load_core(self):
        spec = importlib.util.spec_from_file_location("prumo_dash", self.prumo_py)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def render(self):
        mod = self.load_core()
        return mod._render_dashboard(mod.Workspace(str(self.target / ".prumo")))

    def drive_to_check(self, planned=1):
        self.goto_check(planned=planned)


class TestRender(DashboardCase):

    def test_page_shows_where_the_loop_is(self):
        self.drive_to_check()
        page = self.render()
        self.assertIn('<span class="chip human current">Check</span>', page)
        self.assertIn('<span class="chip human done">Seed</span>', page)
        self.assertIn('<span class="chip worker done">Spec</span>', page)
        self.assertIn('<span class="chip human done">Spec approval</span>', page)
        self.assertIn('<span class="chip worker done">Build</span>', page)
        self.assertIn('<span class="chip gate done">Gate</span>', page)
        self.assertIn('<span class="chip worker done">Review</span>', page)
        self.assertIn("Key facts", page)
        self.assertIn("Check (7/8)", page)

    def test_page_shows_the_question_with_its_purpose(self):
        self.drive_to_check()
        page = self.render()
        self.assertIn("the planned build contract is complete. Close the run?", page)
        self.assertIn('class="purpose"', page)
        self.assertIn("run 01 cuts toward: Build a demo app.", page)
        self.assertIn("Close and start the next run", page)
        self.assertIn("run: ", page)
        self.assertIn("close-loop --next", page)

    def test_page_shows_what_the_loop_is_cutting_toward(self):
        self.drive_to_check()
        page = self.render()
        self.assertIn("This run is cutting toward", page)
        self.assertIn("Build a demo app.", page)

    def test_page_includes_the_glossary(self):
        self.drive_to_check()
        page = self.render()
        self.assertIn("Words the machine uses", page)
        for probe in ("build pass", "blind review", "sealed evidence",
                      "spec freeze", "North Star", "circuit breaker",
                      "human checkpoint", "next-bolt", "close-loop"):
            self.assertIn(probe, page)
        # grouped, and placed after the decision log, before the footer
        self.assertIn("The shape of a run", page)
        self.assertIn("Protections working underneath", page)
        self.assertLess(page.index("How you got here"), page.index("Words the machine uses"))
        self.assertLess(page.index("Words the machine uses"), page.index("<footer>"))

    def test_page_shows_the_decision_log_newest_first(self):
        self.drive_to_check()
        page = self.render()
        self.assertIn("How you got here", page)
        self.assertIn("Seed approved — specification begins", page)
        self.assertIn("Spec approved and frozen — build begins", page)
        self.assertIn("Gate passed — review begins", page)
        self.assertIn("Worker output accepted", page)
        self.assertIn("approved by: Test Human", page)
        self.assertLess(page.index("Gate passed — review begins"),
                        page.index("Spec approved and frozen — build begins"),
                        "newer decisions must render above older ones")

    def test_page_shows_the_pending_directive(self):
        self.drive_to_check()
        page = self.render()
        self.assertIn("Pending", page)
        self.assertIn("Decision needed (WAIT_HUMAN)", page)
        self.assertIn("close-loop --next", page)

    def test_breaker_state_is_shown_loudly(self):
        self.drive_to_check()
        state_path = self.target / ".prumo" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["circuit_broken"] = True
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        page = self.render()
        self.assertIn("circuit breaker tripped", page)
        self.assertIn("The circuit breaker tripped.", page)

    def test_done_state_is_shown(self):
        self.drive_to_check()
        state_path = self.target / ".prumo" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["stage"] = "DONE"
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        page = self.render()
        self.assertIn("run complete", page)

    def test_user_content_is_escaped(self):
        self.drive_to_check()
        seed = self.target / ".prumo" / "artifacts" / "00_seed.md"
        seed.write_text(
            seed.read_text(encoding="utf-8").replace(
                "Build a demo app.",
                "Build <script>alert(1)</script> app."),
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
        self.assertIn('<meta http-equiv="refresh"', page)

    def test_refresh_is_slow_while_the_machine_waits_on_the_human(self):
        # checkpoints are static until the user acts elsewhere: a slow
        # self-correction suffices and reloads stay rare and unnoticeable
        self.drive_to_check()
        page = self.render()
        self.assertIn(
            f'<meta http-equiv="refresh" content="{self._waiting_sec()}">', page)

    def test_refresh_is_fast_while_the_machine_is_acting(self):
        state = load_state(self.target)
        state["stage"] = "BUILD"
        write_state(self.target, state)
        page = self.render()
        self.assertIn(
            f'<meta http-equiv="refresh" content="{self._acting_sec()}">', page)

    def test_a_tripped_breaker_slows_the_refresh_even_in_a_worker_stage(self):
        state = load_state(self.target)
        state["stage"] = "BUILD"
        state["circuit_broken"] = True
        write_state(self.target, state)
        page = self.render()
        self.assertIn(
            f'<meta http-equiv="refresh" content="{self._waiting_sec()}">', page)

    def test_refresh_intervals_are_slower_than_the_old_two_seconds(self):
        # stage granularity is minutes, not seconds — and every reload is one
        # the reader of the glossary notices
        self.assertGreaterEqual(self._acting_sec(), 5)
        self.assertGreaterEqual(self._waiting_sec(), 10)
        self.assertLess(self._acting_sec(), self._waiting_sec())

    def test_the_page_preserves_scroll_position_across_reloads(self):
        # without this the meta-refresh snaps the reader back to the top,
        # which makes the glossary useless
        page = self.render()
        self.assertIn("sessionStorage", page)
        self.assertIn("scrollY", page)

    def _acting_sec(self):
        return self.load_core()._DASHBOARD_REFRESH_ACTING_SEC

    def _waiting_sec(self):
        return self.load_core()._DASHBOARD_REFRESH_WAITING_SEC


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
        self.drive_to_check()
        url = self.serve()
        status, headers, body = self.get(url)
        self.assertEqual(status, 200)
        self.assertTrue(headers.get("Content-Type", "").startswith("text/html"))
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn('<span class="chip human current">Check</span>', body)
        self.assertIn("the planned build contract is complete", body)

    def test_gets_never_mutate_the_workspace(self):
        self.drive_to_check()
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
        self.drive_to_check(planned=2)
        url = self.serve()
        _, _, body1 = self.get(url)
        self.assertIn('<span class="chip human current">Check</span>', body1)
        self.commit_all("bolt1")
        self.must_mutate("next-bolt")
        _, _, body2 = self.get(url)
        self.assertIn('<span class="chip worker current">Build</span>', body2)
        self.assertIn("Worker needed (DISPATCH_WORKER)", body2)


if __name__ == "__main__":
    unittest.main()
