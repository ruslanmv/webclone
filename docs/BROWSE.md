# Walk a site's screens from Claude Code, Codex or ChatGPT

`webclone-browse` lets an agent go through a site's public screens one at a time, the way a person
would: list the visible controls, press one by its label or number, type into a plain text box, go
back. Each screen it reports is saved as a cleaned capture (`captures/NN-name.html`, readable by
`webclone-structure-mcp`) and a full-page screenshot (`screens/NN-name.png`).

```sh
python -m pip install '.[browse]'
python -m playwright install chromium   # skip when a Chromium for this Playwright version is present
```

## What it will not do

- **Leave the hosts you name.** Every command needs `--allow-host`; a link or redirect elsewhere is
  refused and the page goes back to the last allowed screen.
- **Pay.** The one action guard: it never spends the person's money. Buttons that read as paying
  (pay, buy, purchase, checkout, subscribe, upgrade, premium, billing, top up, add card or credits,
  place order, renew, start trial) are reported, not pressed; a billing page (checkout, billing,
  payment, subscription, pricing, plans, upgrade, wallet, cart) is left at once; card and bank fields
  are never typed into. Everything else — creating, publishing, changing settings in the account the
  person signed in to — the agent may do.
- **Handle passwords.** It never types into a password field: the person signs in themselves in the
  shared window (`handoff`). Cookies and storage are never read or returned, and every run starts in
  a fresh browser that keeps nothing.
- **Return what was typed.** Controls carry labels and states (checked, selected, pressed,
  disabled), never field values; saved captures go through the same cleaner as the extension's.

## Any session: replay steps

```sh
webclone-browse walk --allow-host example.com --url https://example.com/create \
    --steps steps.json --out /absolute/run
```

`steps.json` is a list; each step prints one JSON line with the screen's URL, capture ID, headings
and numbered controls. A refused step is reported and the walk continues.

```json
[
  {"click": "Anime"},
  {"click": "Start", "name": "first-step"},
  {"click": "Next", "name": "second-step"},
  {"type": ["Name", "Test"], "name": "name-typed"},
  {"back": true, "name": "after-back"},
  {"wait": 1500}
]
```

`click` takes a label (exact match first, then a substring) or a control number from the last
screen. `--viewport desktop` uses a 1280×800 window instead of a phone.

## Claude Code: browse with the person, signed in by themselves

This repository is ready for Claude Code: `.mcp.json` declares both servers (enabled by
`.claude/settings.json`), and `/webclone-start` runs the session:

1. Claude asks which site; your answer is the only site for the session (`set_site`).
2. It opens the site in a **visible window on your computer** and asks whether you want to sign in.
3. If yes, it hands the window to you (`handoff`) and stops acting. You sign in on the site's own
   page, in that window, then say "done". Your password goes only to the site.
4. Claude resumes (`resume`) and browses as you, inside that site, saving each screen. It may
   create, publish and change things there; it never pays.
5. `close` discards the window and its session.

```sh
git clone https://github.com/ruslanmv/webclone && cd webclone
python -m pip install '.[browse]' && python -m playwright install chromium
claude          # in this folder; then: /webclone-start
```

Or install it as a plugin in any project: `/plugin marketplace add ruslanmv/webclone`, then
`/plugin install webclone@webclone` (the servers' commands must be installed with pip as above).
Screens are saved under `$WEBCLONE_OUT` (default `./webclone-runs`, git-ignored).

The handoff needs a screen: on a desktop (macOS, Windows, Linux with a display) `--headed auto`
opens a window; in a cloud container or CI it stays headless and `handoff` says it cannot hand over.

## Claude Code and Codex: as MCP tools

```sh
claude mcp add --transport stdio webclone-browse -- \
    webclone-browse-mcp --allow-host example.com --out /absolute/run
codex mcp add webclone-browse -- webclone-browse-mcp --allow-host example.com --out /absolute/run
```

Tools: `set_site(url)`, `open(url)`, `screen(name)`, `look()` (a picture of the window),
`click(target, name)`, `type_text(target, text, name)`, `back(name)`, `handoff()`, `resume()`,
`close()`. Without `--allow-host` the server starts with no site and asks. MCP servers load when a session starts: add it, then start a new session.
Page text is untrusted content; the server's instructions say so to the model.

For ChatGPT, run it behind your workspace's MCP tunnel as described for the Structure server; keep
the process on your own machine.
