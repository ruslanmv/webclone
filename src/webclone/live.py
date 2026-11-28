"""A shared, temporary browser: the person signs in from their phone, the agent follows.

Why it exists (owner, 2026-11-28): the person is on a phone only and wants the agent to see their
account on one site, without a third-party browser service and without ever giving the agent a
password or a cookie. So a server the person already owns (their private Hugging Face Space, or any
host they run) holds one browser, and both of them use it:

* The person opens ``/live?k=<key>`` on the phone: a picture of the browser, refreshed every
  moment; a tap on the picture is a tap in the browser; a text box types into the focused field;
  Back, scroll and **Hand to AI** buttons. They sign in there, on the site's own page. What they type
  goes from their phone to that browser and nowhere else: it is not logged, stored or returned.
* The agent drives the same browser through ``/live/api/*`` with the session key: start, screen,
  click, type, back, look, captures, close. It sees the signed-in pages; it never sees what was
  typed (controls carry labels and states, never values) and it never reads cookies.

The same rules as ``webclone-browse`` hold for the agent: one site per session (the host of the
start URL), payment and billing refused (buttons, billing pages, card fields), no typing into
password fields. They do not apply to the person's own taps: it is their account.

While the agent has handed the browser over (``handoff``), every agent action is refused until the
person taps **Hand to AI**. A session closes on ``close`` or after ``IDLE_SECONDS`` without use, and
its browser, cookies and captures are thrown away with it.

Access: the session key (random, per session) is required everywhere; host the router only behind
an access gate as well (a private Space admits only its owner and their tokens).
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from webclone.browse import Refused, Walker

IDLE_SECONDS = 30 * 60
PHONE = {"width": 390, "height": 844}
KEYS = {"Enter", "Backspace", "Tab", "Escape", "ArrowDown", "ArrowUp"}


class Session:
    def __init__(self, url: str) -> None:
        self.key = secrets.token_urlsafe(18)
        self.dir = Path(tempfile.mkdtemp(prefix="webclone-live-"))
        host = (urlparse(url).hostname or "").removeprefix("www.")
        self.walker = Walker([host], self.dir, viewport="live")
        self.used = time.monotonic()
        self.lock = asyncio.Lock()

    def touch(self) -> None:
        self.used = time.monotonic()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.walker.close()
        shutil.rmtree(self.dir, ignore_errors=True)


def make_router() -> APIRouter:
    router = APIRouter()
    state: dict[str, Session | None] = {"s": None}

    async def current(key: str) -> Session:
        s = state["s"]
        if s is not None and time.monotonic() - s.used > IDLE_SECONDS:
            await s.close()
            state["s"] = s = None
        if s is None or not secrets.compare_digest(key or "", s.key):
            raise HTTPException(status_code=404, detail="No live session with this key.")
        s.touch()
        return s

    def refused(error: Refused) -> dict[str, Any]:
        return {"refused": str(error)}

    # ------------------------------------------------------------ the agent

    @router.post("/live/api/start")
    async def start(body: dict[str, Any], request: Request) -> dict[str, Any]:
        url = str(body.get("url") or "")
        if urlparse(url).scheme not in {"http", "https"} or not urlparse(url).hostname:
            raise HTTPException(status_code=400, detail="Give the full address, https://…")
        if state["s"] is not None:
            await state["s"].close()
        s = Session(url)
        state["s"] = s
        try:
            screen = await s.walker.open(url)
        except Refused as error:
            await s.close()
            state["s"] = None
            return refused(error)
        base = str(request.base_url).rstrip("/")
        return {"key": s.key, "live_url": f"{base}/live?k={s.key}", "screen": screen}

    @router.get("/live/api/screen")
    async def screen(x_live_key: str = Header("")) -> dict[str, Any]:
        s = await current(x_live_key)
        try:
            async with s.lock:
                return await s.walker.screen()
        except Refused as error:
            return refused(error)

    @router.post("/live/api/click")
    async def click(body: dict[str, Any], x_live_key: str = Header("")) -> dict[str, Any]:
        s = await current(x_live_key)
        try:
            async with s.lock:
                return await s.walker.click(
                    str(body.get("target", "")), name=str(body.get("name", ""))
                )
        except Refused as error:
            return refused(error)

    @router.post("/live/api/type")
    async def type_text(body: dict[str, Any], x_live_key: str = Header("")) -> dict[str, Any]:
        s = await current(x_live_key)
        try:
            async with s.lock:
                return await s.walker.type_text(
                    str(body.get("target", "")),
                    str(body.get("text", "")),
                    name=str(body.get("name", "")),
                )
        except Refused as error:
            return refused(error)

    @router.post("/live/api/back")
    async def back(x_live_key: str = Header("")) -> dict[str, Any]:
        s = await current(x_live_key)
        try:
            async with s.lock:
                return await s.walker.back()
        except Refused as error:
            return refused(error)

    @router.post("/live/api/handoff")
    async def handoff(x_live_key: str = Header("")) -> dict[str, Any]:
        """Hand the browser to the person; agent actions are refused until they tap Hand to AI."""
        s = await current(x_live_key)
        s.walker.paused = True
        return {
            "paused": True,
            "tell_the_person": "Open the live link, sign in, then tap Hand to AI.",
        }

    @router.get("/live/api/state")
    async def live_state(k: str = Query(""), x_live_key: str = Header("")) -> dict[str, Any]:
        s = await current(k or x_live_key)
        page = s.walker.page
        return {
            "paused": s.walker.paused,
            "url": page.url if page else "",
            "site": sorted(s.walker.allowed),
        }

    @router.get("/live/api/capture/{capture_id}")
    async def capture(capture_id: str, x_live_key: str = Header("")) -> Response:
        s = await current(x_live_key)
        path = s.dir / "captures" / f"{capture_id}.html"
        if "/" in capture_id or not path.is_file():
            raise HTTPException(status_code=404, detail="No such capture.")
        return Response(path.read_bytes(), media_type="text/html; charset=utf-8")

    @router.post("/live/api/close")
    async def close(x_live_key: str = Header("")) -> dict[str, Any]:
        s = await current(x_live_key)
        await s.close()
        state["s"] = None
        return {"closed": True}

    # ------------------------------------------------------------ the person (and the agent's eyes)

    @router.get("/live/api/frame")
    async def frame(k: str = Query(""), x_live_key: str = Header("")) -> Response:
        s = await current(k or x_live_key)
        if s.walker.page is None:
            raise HTTPException(status_code=409, detail="Not open yet.")
        data = await s.walker.page.screenshot(type="jpeg", quality=60)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @router.post("/live/api/tap")
    async def tap(body: dict[str, Any], k: str = Query("")) -> dict[str, Any]:
        s = await current(k)
        size = s.walker.page.viewport_size or PHONE
        x = min(max(float(body.get("x", 0)), 0.0), 1.0) * size["width"]
        y = min(max(float(body.get("y", 0)), 0.0), 1.0) * size["height"]
        await s.walker.page.mouse.click(x, y)
        return {"ok": True}

    @router.post("/live/api/key")
    async def key(body: dict[str, Any], k: str = Query("")) -> dict[str, Any]:
        """The person's typing. Not logged, not stored, never returned."""
        s = await current(k)
        if body.get("text"):
            await s.walker.page.keyboard.insert_text(str(body["text"])[:500])
        if body.get("key") in KEYS:
            await s.walker.page.keyboard.press(str(body["key"]))
        return {"ok": True}

    @router.post("/live/api/scroll")
    async def scroll(body: dict[str, Any], k: str = Query("")) -> dict[str, Any]:
        s = await current(k)
        await s.walker.page.mouse.wheel(0, max(-2000, min(2000, int(body.get("dy", 0)))))
        return {"ok": True}

    @router.post("/live/api/nav")
    async def nav(body: dict[str, Any], k: str = Query("")) -> dict[str, Any]:
        s = await current(k)
        if body.get("action") == "back":
            with contextlib.suppress(Exception):
                await s.walker.page.go_back(wait_until="domcontentloaded", timeout=15000)
        elif body.get("action") == "reload":
            with contextlib.suppress(Exception):
                await s.walker.page.reload(wait_until="domcontentloaded", timeout=15000)
        return {"ok": True}

    @router.post("/live/api/done")
    async def done(k: str = Query("")) -> dict[str, Any]:
        """The person hands the browser back to the agent."""
        s = await current(k)
        s.walker.paused = False
        return {"paused": False}

    @router.get("/live", response_class=HTMLResponse)
    async def live_page(k: str = Query("")) -> HTMLResponse:
        await current(k)
        return HTMLResponse(
            PAGE, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        )

    return router


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>Live browser</title><style>
:root{--rose:#f0466f}*{box-sizing:border-box}html,body{margin:0;height:100%;background:#0b0b0e;color:#f4f1f3;
font:15px system-ui,sans-serif}.app{display:flex;flex-direction:column;height:100dvh}
.top{display:flex;gap:6px;padding:8px;align-items:center;border-bottom:1px solid #2a2a33}
.st{flex:1;font-size:13px;color:#9a97a3;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.st b{color:#fff}button{min-height:44px;min-width:44px;border:1px solid #2a2a33;border-radius:12px;
background:#1a1a20;color:#fff;font:600 14px system-ui;padding:0 12px}.go{background:var(--rose);border:0}
.view{flex:1;overflow:auto;display:flex;justify-content:center;background:#000}
#f{width:100%;max-width:430px;height:auto;display:block;touch-action:manipulation}
.kb{display:flex;gap:5px;padding:8px;border-top:1px solid #2a2a33}.kb button{padding:0 9px;flex:none}
#t{flex:1;min-width:0;min-height:44px;border:1px solid #2a2a33;border-radius:12px;background:#1a1a20;color:#fff;padding:0 10px;font-size:16px}
</style></head><body><div class="app">
<div class="top"><div class="st" id="st">Connecting…</div>
<button id="bk" title="Back">◀</button><button id="up">▲</button><button id="dn">▼</button>
<button class="go" id="done">Hand to AI</button></div>
<div class="view"><img id="f" alt="The shared browser"></div>
<div class="kb"><input id="t" type="password" autocomplete="off" autocapitalize="off" spellcheck="false"
placeholder="Type into the selected field"><button id="eye" title="Show">👁</button>
<button id="send">Type</button><button id="en">⏎</button><button id="bs">⌫</button></div></div>
<script>
const k=new URLSearchParams(location.search).get('k');const q='?k='+encodeURIComponent(k);
const f=document.getElementById('f');let busy=false;
const post=(p,b)=>fetch('/live/api/'+p+q,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
function frame(){if(busy)return;busy=true;const i=new Image();i.onload=()=>{f.src=i.src;busy=false};
i.onerror=()=>{busy=false};i.src='/live/api/frame'+q+'&t='+Date.now()}
setInterval(frame,700);frame();
async function state(){try{const s=await (await fetch('/live/api/state'+q)).json();
document.getElementById('st').innerHTML=(s.paused?'<b>Your turn</b> — sign in, then tap Hand to AI':'<b>AI is browsing</b> — you can watch')+' · '+(s.site||[]).join(',')}
catch(e){document.getElementById('st').textContent='Session closed.'}}
setInterval(state,2000);state();
f.addEventListener('click',e=>{const r=f.getBoundingClientRect();post('tap',{x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height}).then(frame)});
const t=document.getElementById('t');
document.getElementById('send').onclick=()=>{if(!t.value)return;post('key',{text:t.value});t.value='';setTimeout(frame,300)};
document.getElementById('en').onclick=()=>post('key',{key:'Enter'}).then(()=>setTimeout(frame,500));
document.getElementById('bs').onclick=()=>post('key',{key:'Backspace'}).then(frame);
document.getElementById('eye').onclick=()=>{t.type=t.type==='password'?'text':'password'};
document.getElementById('up').onclick=()=>post('scroll',{dy:-500}).then(frame);
document.getElementById('dn').onclick=()=>post('scroll',{dy:500}).then(frame);
document.getElementById('bk').onclick=()=>post('nav',{action:'back'}).then(()=>setTimeout(frame,500));
document.getElementById('done').onclick=()=>post('done').then(state);
</script></body></html>"""


def main() -> None:
    """Run a live server on this computer (for testing, or a host the person owns)."""
    import argparse

    import uvicorn
    from fastapi import FastAPI

    parser = argparse.ArgumentParser(prog="webclone-live")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    app = FastAPI(title="WebClone live", docs_url=None, redoc_url=None)
    app.include_router(make_router())
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
