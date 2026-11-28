import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_browse import browser_available

PAGE = (
    "<title>Sign in</title><h1>Account</h1>"
    "<input id='u' aria-label='Email' autofocus><input id='p' type='password' aria-label='Password'>"
    "<button onclick=\"document.body.insertAdjacentHTML('beforeend','<h2>Signed in</h2>')\">Log in</button>"
    "<button>Upgrade to Premium</button>"
)


@unittest.skipUnless(browser_available(), "no Playwright browser")
class LiveTest(unittest.TestCase):
    def setUp(self) -> None:
        site = tempfile.TemporaryDirectory()
        self.addCleanup(site.cleanup)
        (Path(site.name) / "index.html").write_text(PAGE, encoding="utf-8")

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
                return

        self.site = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=site.name))
        threading.Thread(target=self.site.serve_forever, daemon=True).start()
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)

    def test_person_signs_in_agent_follows_and_never_sees_the_password(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from webclone.live import make_router

        app = FastAPI()
        app.include_router(make_router())
        url = f"http://127.0.0.1:{self.site.server_address[1]}/index.html"
        with TestClient(app) as c:
            started = c.post("/live/api/start", json={"url": url}).json()
            key = started["key"]
            h = {"X-Live-Key": key}
            self.assertIn(f"/live?k={key}", started["live_url"])
            self.assertEqual(c.get("/live?k=wrong").status_code, 404)
            self.assertEqual(c.get(f"/live?k={key}").status_code, 200)
            self.assertTrue(c.post("/live/api/handoff", headers=h).json()["paused"])
            self.assertIn(
                "refused", c.post("/live/api/click", json={"target": "Log in"}, headers=h).json()
            )
            # The person, on the live page: tap the e-mail box, type, tap the password box, type, log in.
            q = f"?k={key}"
            self.assertEqual(c.get(f"/live/api/frame{q}").headers["content-type"], "image/jpeg")
            c.post(f"/live/api/key{q}", json={"text": "wrong@mistake.example"})
            c.post(f"/live/api/key{q}", json={"clear": True})  # the Clear button
            c.post(f"/live/api/key{q}", json={"text": "me@example.com"})
            c.post(f"/live/api/key{q}", json={"key": "Tab"})
            c.post(f"/live/api/key{q}", json={"text": "hunter2-secret"})
            c.post(f"/live/api/done{q}")
            # The agent follows in the same browser.
            after = c.post("/live/api/click", json={"target": "Log in"}, headers=h).json()
            self.assertIn("Signed in", after["headings"])
            self.assertNotIn("hunter2", repr(after))
            html = c.get(f"/live/api/capture/{after['capture_id']}", headers=h).text
            self.assertNotIn("hunter2", html)
            self.assertNotIn("me@example.com", html)
            paying = c.post(
                "/live/api/click", json={"target": "Upgrade to Premium"}, headers=h
            ).json()
            self.assertIn("payment", paying["refused"])
            self.assertTrue(c.post("/live/api/close", headers=h).json()["closed"])
            self.assertEqual(c.get("/live/api/screen", headers=h).status_code, 404)


if __name__ == "__main__":
    unittest.main()
