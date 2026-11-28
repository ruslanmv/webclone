import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from webclone.capture_receiver import clean_html, make_receiver, next_capture_id, save_capture
from webclone.structure_mcp import extract_structure

PAGE = (
    "<html><head><title>Create</title><meta name='csrf' content='secret-meta'>"
    '<script id=\'__NEXT_DATA__\'>{"session":"secret-session"}</script>'
    "<style>.x{}</style><link rel='stylesheet' href='https://cdn/secret.css'></head><body>"
    "<header>Signed in as someone@example.com</header>"
    "<div role='tablist'><button role='tab' aria-selected='true' onclick='steal()'>Body</button>"
    "<button role='tab' aria-selected='false' data-state='secret-data'>Hair</button></div>"
    "<img src='https://cdn/a.png?sig=secret-sig' alt='Curvy'>"
    "<label><input type='radio' name='b' value='secret-value' checked> Curvy</label>"
    "<input type='text' value='secret-typed'><textarea>secret-text</textarea>"
    "<iframe src='https://ads/secret-frame'></iframe><div hidden>secret-hidden</div>"
    "<a href='https://site/next?token=secret-link'>Next</a>"
    "<svg aria-label='Close'><path d='M0 0'/></svg></body></html>"
)


class CleanTest(unittest.TestCase):
    def test_keeps_structure_and_state_and_drops_secrets(self) -> None:
        out = clean_html(PAGE).decode()
        self.assertNotIn("secret", out)
        self.assertNotIn("someone@example.com", out)
        self.assertIn("[email]", out)
        for kept in (
            'aria-selected="true"',
            'role="tab"',
            "checked",
            'alt="Curvy"',
            'aria-label="Close"',
        ):
            self.assertIn(kept, out)
        self.assertNotIn("<path", out)

    def test_cleaned_capture_reads_in_the_structure_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            capture_id = save_capture(root, PAGE, "Body type")
            self.assertEqual(capture_id, "01-body-type")
            items = extract_structure(root / f"{capture_id}.html")["items"]
            self.assertIn({"kind": "tab", "label": "Body", "state": "selected"}, items)
            self.assertIn({"kind": "label", "label": "Curvy", "state": "checked"}, items)

    def test_numbers_follow_the_folder_and_never_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "07-face.html").write_text("<h1>x</h1>", encoding="utf-8")
            self.assertEqual(next_capture_id(root, "Hair / Style!"), "08-hair-style")
            self.assertEqual(next_capture_id(root, "!!!"), "08-screen")
            self.assertEqual(save_capture(root, "<h1>a</h1>", "a"), "08-a")
            self.assertEqual(save_capture(root, "<h1>b</h1>", "a"), "09-a")

    def test_refuses_empty_pages(self) -> None:
        with self.assertRaisesRegex(ValueError, "empty"):
            clean_html("   ")


class ReceiverTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.server = make_receiver(self.root, "pair-code", port=0)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/capture"

    def post(self, body: bytes, headers: dict[str, str]) -> tuple[int, dict[str, object]]:
        request = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - loopback test
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_only_the_paired_extension_can_save(self) -> None:
        body = json.dumps({"html": PAGE, "label": "body"}).encode()
        ok = {"Origin": "chrome-extension://abc", "X-WebClone-Token": "pair-code"}
        self.assertEqual(
            self.post(body, {"Origin": "https://evil.example", "X-WebClone-Token": "pair-code"})[0],
            403,
        )
        self.assertEqual(self.post(body, {**ok, "X-WebClone-Token": "wrong"})[0], 401)
        self.assertEqual(self.post(b"not json", ok)[0], 400)
        self.assertEqual(list(self.root.iterdir()), [])
        status, reply = self.post(body, ok)
        self.assertEqual((status, reply), (201, {"capture_id": "01-body"}))
        self.assertNotIn("secret", (self.root / "01-body.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
