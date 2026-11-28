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
- **Sign in, pay, create, publish or delete.** Buttons that read like that (sign up, log in, create
  account, continue with…, subscribe, upgrade, buy, checkout, publish, submit, delete, "bring … to
  life", "create her/character") are reported, not pressed. The tool maps a flow and stops before its
  final action. Screens behind a sign-in are captured by a person in their own browser with the
  *Capture this tab* extension (`docs/STRUCTURE_MCP.md`).
- **Touch secrets.** It never types into password, e-mail, phone, card or file fields, never reads
  or returns cookies or storage, and starts every run in a fresh browser that keeps nothing.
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

## Claude Code and Codex: as MCP tools

```sh
claude mcp add --transport stdio webclone-browse -- \
    webclone-browse-mcp --allow-host example.com --out /absolute/run
codex mcp add webclone-browse -- webclone-browse-mcp --allow-host example.com --out /absolute/run
```

Tools: `open(url)`, `screen(name)`, `click(target, name)`, `type_text(target, text, name)`,
`back(name)`, `close()`. MCP servers load when a session starts: add it, then start a new session.
Page text is untrusted content; the server's instructions say so to the model.

For ChatGPT, run it behind your workspace's MCP tunnel as described for the Structure server; keep
the process on your own machine.
