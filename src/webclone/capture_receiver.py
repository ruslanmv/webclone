"""Save the tab a person is looking at as an approved, cleaned capture.

The person browses in their own browser, signed in by themselves. When they press the
"Capture this tab" extension button, the extension sends the rendered page to this receiver on
127.0.0.1, which cleans it and writes one ``NN-name.html`` file into the capture folder that the
Structure MCP server reads. Nothing here signs in, follows a link, clicks, loads a page, or reads
cookies; the browser's session never leaves the browser.

Why each guard exists:

* Loopback only, and a pairing code: any web page can send a request to 127.0.0.1, so every
  capture needs the code printed at start (``X-WebClone-Token``) and an extension origin. A page
  the person happens to visit cannot plant a capture.
* The raw page is never written: :func:`clean_html` runs first. Pages carry their state in inline
  scripts (``__NEXT_DATA__``, bootstraps with tokens), in field values and in signed asset URLs,
  so scripts, styles, frames, values, event handlers, URLs and meta contents are removed, and
  e-mail addresses in visible text are masked. What remains is the structure: headings, labels,
  buttons, tabs and choices with their states. Names or other account details shown as plain text
  can remain, so captures are still reviewed before they are shared.
* Bounded: request bodies over 10 MB are refused, and a cleaned page over the Structure MCP limit
  is refused rather than truncated.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lxml import etree
from lxml import html as lxml_html

from webclone.structure_mcp import CAPTURE_ID, MAX_BYTES

MAX_REQUEST = 10_000_000
DEFAULT_PORT = 8766
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://", "safari-web-extension://")
DROP = (
    "//script|//style|//link|//meta|//base|//template|//noscript|//iframe|//frame|//object|"
    "//embed|//canvas|//video|//audio|//source|//track|//textarea|"
    "//*[@hidden or @aria-hidden='true' or @inert]"
)
# Attributes that describe structure or state. Everything else (values, URLs, data-*, inline
# styles, event handlers, ids from frameworks) is removed.
KEEP_ATTRS = {
    "role",
    "type",
    "name",
    "for",
    "id",
    "alt",
    "title",
    "placeholder",
    "checked",
    "selected",
    "disabled",
    "multiple",
    "min",
    "max",
    "step",
    "tabindex",
}
KEEP_ARIA = {
    "aria-label",
    "aria-selected",
    "aria-pressed",
    "aria-checked",
    "aria-expanded",
    "aria-disabled",
    "aria-current",
    "aria-valuemin",
    "aria-valuemax",
    "aria-controls",
    "aria-labelledby",
    "aria-modal",
    "aria-level",
}
EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(\.[\w-]{1,63})+")


def clean_html(raw: str) -> bytes:
    """Return the structure of a rendered page, without code, values, URLs or e-mail addresses."""
    if not raw.strip():
        raise ValueError("The page is empty.")
    parser = lxml_html.HTMLParser(no_network=True, remove_comments=True, remove_pis=True)
    try:
        document = lxml_html.document_fromstring(raw, parser=parser)
    except (etree.ParserError, ValueError):
        raise ValueError("The page is not readable HTML.") from None
    found = document.xpath(DROP)
    dropped = (
        [n for n in found if isinstance(n, lxml_html.HtmlElement)]
        if isinstance(found, list)
        else []
    )
    for node in dropped:
        if node.getparent() is not None:
            node.drop_tree()
    for node in document.iter():
        if not isinstance(node.tag, str):
            continue
        for name in list(node.attrib):
            if name in KEEP_ATTRS or name in KEEP_ARIA:
                continue
            del node.attrib[name]
        if node.tag == "svg":  # icons: keep their accessible name, drop the drawing
            for child in list(node):
                node.remove(child)
        for attr in ("aria-label", "title", "alt", "placeholder"):
            if attr in node.attrib:
                node.attrib[attr] = EMAIL.sub("[email]", str(node.attrib[attr]))
        if node.text:
            node.text = EMAIL.sub("[email]", node.text)
        if node.tail:
            node.tail = EMAIL.sub("[email]", node.tail)
    out = lxml_html.tostring(document, encoding="utf-8", doctype="<!DOCTYPE html>")
    if len(out) > MAX_BYTES:
        raise ValueError("The cleaned page exceeds 2 MB.")
    return bytes(out)


def next_capture_id(root: Path, label: str) -> str:
    """``NN-label``: the next number in the folder, then a safe slug of the label."""
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:48] or "screen"
    numbers = [
        int(match.group(1))
        for path in root.glob("*.html")
        if (match := re.match(r"(\d{2,4})-", path.name))
    ]
    capture_id = f"{max(numbers, default=0) + 1:02d}-{slug}"
    if not CAPTURE_ID.fullmatch(capture_id):  # pragma: no cover - the slug rules keep it valid
        raise ValueError("Invalid capture name.")
    return capture_id


def save_capture(root: Path, raw: str, label: str) -> str:
    """Clean ``raw`` and write it as a new capture; returns its ID. Never overwrites a file."""
    data = clean_html(raw)
    capture_id = next_capture_id(root, label)
    path = root / f"{capture_id}.html"
    with path.open("xb") as stream:  # "x": fail rather than replace an existing capture
        stream.write(data)
    return capture_id


def make_handler(root: Path, token: str, lock: threading.Lock) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "WebCloneCapture"
        sys_version = ""

        def _reply(self, status: int, body: dict[str, object]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - http.server's naming
            if self.path == "/health":
                self._reply(200, {"ok": True})
            else:
                self._reply(404, {"error": "Not found."})

        def do_POST(self) -> None:  # noqa: N802 - http.server's naming
            if self.path != "/capture":
                return self._reply(404, {"error": "Not found."})
            origin = self.headers.get("Origin", "")
            if not origin.startswith(EXTENSION_ORIGINS):
                return self._reply(403, {"error": "Captures come from the extension only."})
            given = self.headers.get("X-WebClone-Token", "")
            if not hmac.compare_digest(given.encode(), token.encode()):
                return self._reply(401, {"error": "Wrong pairing code."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_REQUEST:
                return self._reply(413, {"error": "The page is empty or larger than 10 MB."})
            try:
                body = json.loads(self.rfile.read(length))
                raw = body["html"]
                label = str(body.get("label") or "")
                if not isinstance(raw, str):
                    raise TypeError
            except (ValueError, KeyError, TypeError):
                return self._reply(400, {"error": "Expected JSON with an html field."})
            try:
                with lock:
                    capture_id = save_capture(root, raw, label)
            except (ValueError, OSError) as error:
                return self._reply(422, {"error": str(error)})
            return self._reply(201, {"capture_id": capture_id})

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
            return  # requests carry page content; nothing is logged

    return Handler


def make_receiver(root: Path, token: str, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Capture directory must be a directory.")
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(root, token, threading.Lock()))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--capture-dir", type=Path, default=os.getenv("WEBCLONE_CAPTURE_DIR"))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    if args.capture_dir is None:
        parser.error("set --capture-dir or WEBCLONE_CAPTURE_DIR")
    token = secrets.token_urlsafe(12)
    try:
        server = make_receiver(args.capture_dir, token, args.port)
    except (OSError, ValueError):
        parser.error("capture directory must be an existing directory and the port free")
    print(f"WebClone capture receiver on http://127.0.0.1:{args.port}")
    print(f"Pairing code for the extension: {token}")
    print("Press Ctrl+C to stop. Captures are written cleaned; review them before sharing.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
