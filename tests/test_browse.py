import asyncio
import json
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from webclone.browse import STOP, Refused, Walker, host_allowed

PAGES = {
    "index.html": (
        "<title>Start</title><h1>Create</h1>"
        "<div role='tablist'><button role='tab' aria-selected='true'>Body</button></div>"
        "<label><input type='radio' name='b' value='slim' checked> Slim</label>"
        "<label><input type='radio' name='b' value='curvy'> Curvy</label>"
        "<input type='text' aria-label='Name' value='typed-secret'>"
        "<input type='password' aria-label='Password'>"
        "<a href='next.html'>NEXT</a><button>Sign up</button>"
        "<a href='https://elsewhere.example/'>Away</a>"
    ),
    "next.html": "<title>Next</title><h1>Summary</h1><button>Bring my AI To Life</button>",
}


def browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001
        return False


class RulesTest(unittest.TestCase):
    def test_hosts_and_final_actions(self) -> None:
        self.assertTrue(host_allowed("https://app.example.com/x", {"example.com"}))
        self.assertFalse(host_allowed("https://example.com.evil.net/", {"example.com"}))
        for label in (
            "Sign up",
            "Log in",
            "Create Free Account",
            "Bring my AI To Life",
            "Checkout",
        ):
            self.assertTrue(STOP.search(label), label)
        for label in ("NEXT", "Back", "Curvy", "Generate random name", "Choose Voice"):
            self.assertFalse(STOP.search(label), label)


@unittest.skipUnless(browser_available(), "no Playwright browser")
class WalkerTest(unittest.TestCase):
    def setUp(self) -> None:
        site = tempfile.TemporaryDirectory()
        out = tempfile.TemporaryDirectory()
        self.addCleanup(site.cleanup)
        self.addCleanup(out.cleanup)
        for name, body in PAGES.items():
            (Path(site.name) / name).write_text(body, encoding="utf-8")

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
                return

        handler = partial(Quiet, directory=site.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/index.html"
        self.out = Path(out.name)

    def test_walks_reports_and_refuses(self) -> None:
        async def run() -> None:
            w = Walker(["127.0.0.1"], self.out)
            try:
                with self.assertRaises(Refused):
                    await w.open("https://elsewhere.example/")
                first = await w.open(self.url)
                labels = {c["label"]: c for c in first["controls"]}
                self.assertEqual(labels["Body"].get("state"), "selected")
                self.assertNotIn("typed-secret", json.dumps(first))
                self.assertIn("Create", first["headings"])
                with self.assertRaisesRegex(Refused, "final or account"):
                    await w.click("Sign up")
                with self.assertRaisesRegex(Refused, "password"):
                    await w.type_text("Password", "x")
                picked = await w.click("Curvy")
                state = {c["label"]: c.get("state", "") for c in picked["controls"]}
                self.assertIn("checked", state["Curvy"])
                with self.assertRaisesRegex(Refused, "leave the allowed hosts"):
                    await w.click("Away")
                summary = await w.click("NEXT")
                self.assertIn("Summary", summary["headings"])
                with self.assertRaises(Refused):
                    await w.click("Bring my AI To Life")
                back = await w.back()
                self.assertIn("Create", back["headings"])
                saved = sorted(p.name for p in (self.out / "captures").iterdir())
                self.assertTrue(
                    saved
                    and all("secret" not in (self.out / "captures" / n).read_text() for n in saved)
                )
            finally:
                await w.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
