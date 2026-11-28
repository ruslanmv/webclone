# Copy this screen (bookmarklet, for phones)

Phones have no browser extensions, so this does what *Capture this tab* does as a bookmark: on the
screen you are looking at, it lists the headings and every visible control with its label and
state (checked, selected, pressed, disabled, a slider's range) as plain text, in a box with
**Copy** and **Close**. Paste the text into your chat with the agent.

It never includes what you typed, password fields, hidden fields, cookies or storage, and masks
e-mail addresses. Names shown as text on the page can remain: read before you paste.

## Add it once

1. Copy the whole line in `bookmarklet.url.txt` (it starts with `javascript:`).
2. Bookmark any page, edit the bookmark, name it `Copy this screen`, and replace its address with
   the copied line.
3. On a screen you want: **Chrome (Android)** type `Copy this screen` in the address bar and tap the
   bookmark suggestion; **Safari (iPhone)** open Bookmarks and tap it.

`bookmarklet.js` is the readable source; `node make.cjs > bookmarklet.url.txt` rebuilds the line.
