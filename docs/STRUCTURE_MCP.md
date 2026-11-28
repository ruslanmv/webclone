# Use WebClone captures in ChatGPT, Codex, or Claude Code

The Structure MCP server compares screens from an approved set of saved HTML captures.
It returns ordered headings, labels, buttons, tabs, and named dialogs, with a bounded reply.
It does not visit websites, sign in, follow links, execute scripts, download assets, or read
browser session state. The existing WebClone CLI and legacy local MCP server remain separate.

To have an agent walk a site's public screens and save these captures itself, see
[webclone-browse](BROWSE.md).

## Prepare captures

Open the authorized site in your own browser and sign in on the original site's page if needed.
Save one UTF-8 HTML capture per screen using an approved capture workflow. Review the content and
stage only the files you intend to share in a dedicated folder, with names such as
`01-basics.html`, `02-face.html`, and `03-review.html`. Don't put cookies, HAR files,
browser profiles, or other private files in this folder. Review visible headings and labels
for account data before sharing; this is a structure extractor, not an anonymizer.
CSS and JavaScript are not evaluated, so this is not a pixel-perfect visibility report.

### Capture this tab (one click per screen)

The quickest approved workflow: browse as usual, signed in by yourself, and press one button on each
screen you want to share. Nothing in WebClone signs in, clicks, navigates or reads cookies.

1. Start the local receiver; it prints a pairing code:

   ```sh
   webclone-capture-receiver --capture-dir /absolute/captures
   ```

2. In Chrome or Edge, open `chrome://extensions`, turn on **Developer mode**, choose **Load unpacked**
   and select `extensions/capture-tab` from this checkout. Open the extension, paste the pairing
   code under **Receiver** and press **Save**.
3. On each screen, open the extension, optionally name the screen (`basics-age`), and press
   **Capture**. It is saved as `01-basics-age.html`, `02-…`, in the order you capture.

What a capture contains: the screen as rendered, with elements that are not on screen (inactive tabs,
closed menus) left out and the choices you made kept as `checked`/`selected`. Before anything is
written, the receiver removes scripts, styles, frames, media, field values, URLs, `data-*`
attributes, event handlers and meta contents, and masks e-mail addresses. Names or other account
details shown as text can remain: review the folder before sharing it.

The extension uses `activeTab` (the tab you clicked on, only when you click) and talks only to
`127.0.0.1`. The receiver listens only on loopback, accepts captures only from an extension origin
with the pairing code, refuses bodies over 10 MB, never overwrites a capture and logs no content.

Install from this checkout:

```sh
python -m pip install '.[structure]'
```

## Claude Code and Codex (local)

Use the absolute path to the executable if your client does not inherit your shell's environment.

```sh
claude mcp add --transport stdio webclone-structure -- webclone-structure-mcp --capture-dir /absolute/captures
codex mcp add webclone-structure -- webclone-structure-mcp --capture-dir /absolute/captures
```

Open the client and ask: “Compare the approved captures and list the controls on each screen in order.”
`compare_captures` discovers and summarizes the first four screens in one call, with `next_offset`
for the next page. To compare specific screens, pass up to six IDs in the desired order. A missing
capture is reported inline without discarding the other results. Each summary removes duplicate
controls, keeps explicit selection states, and lists up to 24 items. Choice controls (radio,
option, checkbox, switch, and labels of checked native radios and checkboxes) report whether they
are chosen, and sliders report their declared range (`"range": "21-45"`); typed or chosen values,
including a slider's current position, are never returned. Call `inspect_capture` for a
detailed view when a screen is marked `truncated`.

## ChatGPT (including when using Codex in ChatGPT)

Where your plan and workspace allow custom MCP servers, use [Secure MCP Tunnel](https://developers.openai.com/plugins/deploy/connect-chatgpt)
with the same stdio command, or point an authorized tunnel at a local Streamable HTTP server:

```sh
webclone-structure-mcp --capture-dir /absolute/captures --transport streamable-http
```

The HTTP server listens on `127.0.0.1:8765` at `/mcp`. The process does not authenticate users;
keep it on loopback and configure connection access through the workspace tunnel. Don't publish
private captures behind a public, unauthenticated endpoint. In ChatGPT, select **Plugins → Add custom
MCP server**, choose the configured tunnel, and confirm that `list_captures`, `inspect_capture`,
and `compare_captures` appear. In a new chat, select the plugin and request the structure you need.
There is no website sign-in or credential entry in this connector.
