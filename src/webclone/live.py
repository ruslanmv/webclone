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


FOCUSED = """() => {
  let el = document.activeElement;
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  if (!el) return { editable: false };
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || 'text').toLowerCase();
  const editable = el.isContentEditable || tag === 'textarea' ||
    (tag === 'input' && !['button','submit','checkbox','radio','range','file','hidden','image','reset'].includes(type));
  if (!editable) return { editable: false };
  const label = el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
    (el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('name') || 'text field';
  return { editable: true, secret: type === 'password', label: label.replace(/\\s+/g, ' ').trim().slice(0, 40) };
}"""


async def focused_field(page: Any) -> dict[str, Any]:
    """Whether the page's focused element takes text: its label and whether it is secret, never its value."""
    try:
        return dict(await page.evaluate(FOCUSED))
    except Exception:  # noqa: BLE001 - a page mid-navigation
        return {"editable": False}


CLEAR = """() => {
  let el = document.activeElement;
  while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && el.select) { el.select(); return true; }
  return false;
}"""


async def clear_focused(page: Any) -> None:
    """Select everything in the focused field, then delete it, the way a person would: the site
    sees ordinary key events, so its own checks (and React-style inputs) stay in step."""
    selected = False
    with contextlib.suppress(Exception):
        selected = bool(await page.evaluate(CLEAR))
    if not selected:
        await page.keyboard.press("ControlOrMeta+A")
    await page.keyboard.press("Backspace")


def follow_popups(s: Session) -> None:
    """Sign-in buttons often open a pop-up window (Google, Apple): show it while it is open, then
    return to the page that opened it."""
    page = s.walker.page
    if page is None:
        return

    def opened(popup: Any) -> None:
        previous = s.walker.page
        s.walker.page = popup

        def closed(_: Any) -> None:
            if s.walker.page is popup:
                s.walker.page = previous

        popup.on("close", closed)

    page.context.on("page", opened)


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
        follow_popups(s)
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
        page = s.walker.page
        # A real phone tap (touch events) where the site expects one, else a mouse click; then say
        # whether a text field now has focus, so the person's keyboard can open for it (first live
        # test: the tap focused Google's e-mail box, but nothing on the phone invited typing).
        try:
            await page.touchscreen.tap(x, y)
        except Exception:  # noqa: BLE001 - a context without touch
            await page.mouse.click(x, y)
        await page.wait_for_timeout(250)
        return {"ok": True, **(await focused_field(page))}

    @router.post("/live/api/key")
    async def key(body: dict[str, Any], k: str = Query("")) -> dict[str, Any]:
        """The person's typing. Not logged, not stored, never returned."""
        s = await current(k)
        if body.get("clear"):
            # Empty the focused field in one go (owner, 2026-11-28: a mistyped e-mail must be easy to
            # cancel; Backspace removes one letter and cannot reach text typed before the last tap).
            await clear_focused(s.walker.page)
        if body.get("text"):
            await s.walker.page.keyboard.insert_text(str(body["text"])[:500])
        if body.get("key") in KEYS:
            for _ in range(max(1, min(int(body.get("times", 1)), 200))):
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
<div id="lab" style="display:none;padding:6px 10px 0;color:#ff8aa5;font-size:13px"></div>
<div class="kb"><input id="t" type="password" autocomplete="off" autocapitalize="off" spellcheck="false"
placeholder="Tap a field in the picture, then type"><button id="eye" title="Show">👁</button>
<button id="send" title="Next field">Next ⇥</button><button id="en">⏎</button><button id="bs">⌫</button><button id="clr" title="Clear the field">✕</button></div></div>
<script>
const k=new URLSearchParams(location.search).get('k');const q='?k='+encodeURIComponent(k);
const f=document.getElementById('f');let busy=false;
const post=(p,b)=>fetch('/live/api/'+p+q,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
function frame(){if(busy)return;busy=true;const i=new Image();i.onload=()=>{f.src=i.src;busy=false};
i.onerror=()=>{busy=false};i.src='/live/api/frame'+q+'&t='+Date.now()}
setInterval(frame,500);frame();
async function state(){try{const s=await (await fetch('/live/api/state'+q)).json();
document.getElementById('st').innerHTML=(s.paused?'<b>Your turn</b> — sign in, then tap Hand to AI':'<b>AI is browsing</b> — you can watch')+' · '+(s.site||[]).join(',')}
catch(e){document.getElementById('st').textContent='Session closed.'}}
setInterval(state,2000);state();
const view=document.querySelector('.view');const dot=document.createElement('div');
dot.style.cssText='position:fixed;width:28px;height:28px;margin:-14px 0 0 -14px;border-radius:50%;background:rgba(240,70,111,.55);pointer-events:none;display:none';
document.body.appendChild(dot);
const t=document.getElementById('t');const lab=document.getElementById('lab');let sent='';
function aim(r){if(r&&r.editable){t.type=r.secret?'password':'text';lab.textContent='Typing into: '+r.label;
lab.style.display='block';t.value='';sent='';t.focus()}else{lab.style.display='none'}}
f.addEventListener('click',async e=>{const r=f.getBoundingClientRect();dot.style.left=e.clientX+'px';dot.style.top=e.clientY+'px';
dot.style.display='block';setTimeout(()=>dot.style.display='none',400);
const res=await post('tap',{x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height});
try{aim(await res.json())}catch(x){}frame()});
// Live typing: what changes in the box is sent as it changes (back-spaces for deletions).
let tq=Promise.resolve();
t.addEventListener('input',()=>{const v=t.value;let i=0;while(i<sent.length&&i<v.length&&sent[i]===v[i])i++;
const del=sent.length-i,add=v.slice(i);sent=v;tq=tq.then(async()=>{if(del>0)await post('key',{key:'Backspace',times:del});
if(add)await post('key',{text:add})}).then(()=>setTimeout(frame,150))});
t.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();tq=tq.then(()=>post('key',{key:'Enter'}))
.then(()=>{t.value='';sent='';setTimeout(frame,600)})}});
document.getElementById('send').onclick=()=>{tq=tq.then(()=>post('key',{key:'Tab'})).then(()=>{t.value='';sent='';setTimeout(frame,300)})};
document.getElementById('en').onclick=()=>{tq=tq.then(()=>post('key',{key:'Enter'})).then(()=>{t.value='';sent='';setTimeout(frame,600)})};
document.getElementById('bs').onclick=()=>post('key',{key:'Backspace'}).then(frame);
document.getElementById('clr').onclick=()=>{tq=tq.then(()=>post('key',{clear:true})).then(()=>{t.value='';sent='';t.focus();setTimeout(frame,200)})};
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
