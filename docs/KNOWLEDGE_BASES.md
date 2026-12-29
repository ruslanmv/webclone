# Game knowledge bases

Turn a game's wiki into a local file you can search in milliseconds, then ask questions in the terminal, from an AI assistant, or from your own chatbot. No API keys, server or embedding model are needed.

## Use it from an AI assistant

The plugin needs [uv](https://docs.astral.sh/uv/getting-started/installation/), which fetches everything else by itself.

**Claude Code:** type this in a session:

```text
/plugin install webclone --marketplace ruslanmv/webclone
```

**Codex:** add the marketplace, then open `/plugins` in Codex and install WebClone:

```bash
codex plugin marketplace add ruslanmv/webclone
```

Start a new session and ask, for example, "Help me with Genshin Impact: which element beats a Hydro shield?" The assistant prepares the game's guide the first time and answers with links to the wiki.

**ChatGPT** cannot start a program on your computer. It connects only to a public HTTPS MCP server, or to a local one through OpenAI's [Secure MCP Tunnel](https://developers.openai.com/apps-sdk/deploy/connect-chatgpt). Do not put `webclone-mcp` on a public address yourself: it has no login, and its tools can download files to your computer.

**Other MCP clients** can run this command as a stdio server:

```bash
uvx --from "webclone[mcp] @ https://github.com/ruslanmv/webclone/archive/refs/heads/master.zip" webclone-mcp
```

## Use it from the terminal

```bash
webclone kb games zelda                  # find a game and its wikis
webclone kb build "Genshin Impact"       # by game name or abbreviation
webclone kb build https://eldenring.wiki.gg --name elden-ring --category Bosses
webclone kb search genshin-impact "who is the pyro archon"
webclone kb list
webclone kb export genshin-impact genshin.jsonl
```

Run `build` again with the knowledge base's name to refresh it. Only new and changed pages are downloaded. An interrupted build resumes the same way.

| Option | Effect |
|---|---|
| `--category NAME` | Only pages in this wiki category; repeat for several |
| `--max-pages N` | Page limit; `0` removes it |
| `--rendered` | Has the wiki expand its templates, which captures generated tables such as ascension materials. One request per page, so combine it with `--category` and a separate `--name` |

`export` writes one passage per line with its title, URL and license, ready to embed in a vector database.

## Use it from Python

```python
from webclone.kb import KnowledgeBase, build_kb

result = await build_kb("Genshin Impact")

with KnowledgeBase.open(result.name) as kb:
    for hit in kb.search("where to find Silk Flower", limit=5, max_chars=6000):
        print(hit.title, hit.heading, hit.url, hit.text)
```

`max_chars` caps the total text, so results fit a model's context. Open one `KnowledgeBase` per thread.

## Speed

Measured on one Windows laptop with the complete Genshin Impact wiki:

| | |
|---|---|
| Pages / passages | 42,888 / 211,227 |
| Build time | 4 min 20 s, 984 requests |
| File size | 294 MB |
| Search time | 13 ms median, 77 ms slowest |

The first search after opening a file is slower (about 0.2 s here).

## Which games

The bundled catalog holds 4,906 games and 3,669 wikis that Wikidata links together. Any other MediaWiki site works by URL. To download a newer catalog, set `WEBCLONE_KB_USER_AGENT` (see below) and run `webclone kb games --refresh`.

How fast a wiki builds depends on what its `robots.txt` allows:

| Access | Speed | Examples |
|---|---|---|
| API allowed | Up to 50 pages per request | Fandom wikis, FFXIV (consolegameswiki), Stardew Valley |
| API closed | About one page per second, 1,000 pages by default | Guild Wars 2, wiki.gg wikis, Minecraft |

World of Warcraft uses Wowpedia by default because it allows the API. For warcraft.wiki.gg, pass its URL and choose categories.

## Rules it follows

- `robots.txt` is always obeyed, including wildcards and crawl delays, and there is no switch to turn that off.
- A site that sets `Content-Signal: ai-input=no` is not read.
- Requests are spaced out, and `Retry-After` and server-lag signals are respected.

You are responsible for how you use the content. `kb list` shows the license each wiki states; some, such as Lost Ark's on Fandom, forbid commercial use, and most require attribution. Check the site's terms before publishing a product. Fandom's `robots.txt` also blocks several AI companies' crawlers by name.

## Settings

| Variable | Purpose |
|---|---|
| `WEBCLONE_KB_DIR` | Where knowledge bases are stored (default `~/.webclone/kb`) |
| `WEBCLONE_KB_USER_AGENT` | How requests identify you. Add a contact, for example `my-app/1.0 (https://example.com; me@example.com)`; Wikidata requires one |

## Limits

- Search matches words, not meaning: it corrects unknown spellings but does not know synonyms. Export to a vector store if you need that.
- Default builds read page source, so tables a wiki generates from its database are missing unless you use `--rendered`.
