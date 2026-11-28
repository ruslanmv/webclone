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


class SessionRulesTest(unittest.TestCase):
    def test_one_site_per_session_fixed_by_the_first_answer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            w = Walker([], Path(tmp), require_site=False)
            with self.assertRaisesRegex(Refused, "No site yet"):
                w._guard()
            self.assertEqual(
                w.set_site("https://www.example.com/start?x=1"), {"site": "example.com"}
            )
            with self.assertRaisesRegex(Refused, "already"):
                w.set_site("https://elsewhere.example/")
            fixed = Walker(["a.example,b.example"], Path(tmp))
            self.assertEqual(fixed.allowed, {"a.example", "b.example"})
            with self.assertRaises(Refused):
                fixed.set_site("https://c.example/")

    def test_handoff_needs_a_window_and_pauses_every_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            w = Walker(["example.com"], Path(tmp))
            with self.assertRaisesRegex(Refused, "visible window"):
                asyncio.run(w.handoff())
            w.paused = True
            for action in (w.open("https://example.com/"), w.click("Next"), w.back()):
                with self.assertRaisesRegex(Refused, "signs in"):
                    asyncio.run(action)

    def test_mcp_server_offers_the_session_tools(self) -> None:
        from webclone.browse import make_server

        with tempfile.TemporaryDirectory() as tmp:
            tools = asyncio.run(make_server([], Path(tmp)).list_tools())
            self.assertEqual(
                {t.name for t in tools},
                {
                    "set_site",
                    "open",
                    "screen",
                    "look",
                    "click",
                    "type_text",
                    "back",
                    "handoff",
                    "resume",
                    "close",
                },
            )


class ConnectorFilesTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_mcp_json_names_installed_commands(self) -> None:
        import tomllib

        scripts = tomllib.loads((self.ROOT / "pyproject.toml").read_text())["project"]["scripts"]
        servers = json.loads((self.ROOT / ".mcp.json").read_text())["mcpServers"]
        self.assertEqual(set(servers), {"webclone-browse", "webclone-structure"})
        for server in servers.values():
            self.assertIn(server["command"], scripts)
        enabled = json.loads((self.ROOT / ".claude" / "settings.json").read_text())[
            "enabledMcpjsonServers"
        ]
        self.assertEqual(set(enabled), set(servers))

    def test_plugin_and_skill(self) -> None:
        plugin = json.loads((self.ROOT / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(plugin["name"], "webclone")
        skill = (self.ROOT / "skills" / "webclone-start" / "SKILL.md").read_text()
        self.assertTrue(skill.startswith("---\nname: webclone-start\ndescription: "))
        for word in ("set_site", "handoff", "resume", "Never ask for a password"):
            self.assertIn(word, skill)
