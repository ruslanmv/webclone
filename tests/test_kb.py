"""Tests for game wiki knowledge bases, run against a fake local wiki."""

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from webclone.kb import KnowledgeBase, build_kb, list_kbs
from webclone.kb.catalog import find_games, match_games, parse_catalog
from webclone.kb.http import PoliteClient, RobotsDisallowedError, WikiError
from webclone.kb.robots import RobotsPolicy
from webclone.kb.store import StoredPage, kb_path
from webclone.kb.text import Section, chunk_sections, make_soup, parse_html, parse_wikitext


@pytest.fixture(autouse=True)
def isolated_kb_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("WEBCLONE_KB_DIR", str(tmp_path / "kb"))
    monkeypatch.setattr("webclone.kb.builder.API_DELAY", 0.0)
    monkeypatch.setattr("webclone.kb.builder.HTML_DELAY", 0.0)
    yield tmp_path / "kb"


class FakeWiki:
    """A tiny MediaWiki: API with paging and revisions, plus article pages."""

    def __init__(self) -> None:
        self.robots = ""
        self.pages: dict[int, tuple[str, int, str]] = {
            1: ("Hu Tao", 10, "{{Infobox|name=Hu Tao|weapon=Polearm|birthday=July 15th}} Pyro."),
            2: ("Vaporize", 20, "Triggered when Pyro meets Hydro. [[Hu Tao]]"),
            3: ("Mondstadt", 30, "City of freedom."),
        }
        self.content_requests = 0
        self.fail_once = False

    async def api(self, request: web.Request) -> web.Response:
        query = request.query
        if query.get("meta") == "siteinfo":
            general = {"sitename": "Fake", "lang": "en", "server": "", "articlepath": "/wiki/$1"}
            return web.json_response(
                {"query": {"general": general, "rightsinfo": {"text": "CC BY-SA", "url": "u"}}}
            )
        if query.get("action") == "parse":
            html = f"<div class='mw-parser-output'><p>rendered {query['pageid']}</p></div>"
            return web.json_response({"parse": {"text": html}})
        if "generator" in query:
            if self.fail_once:
                self.fail_once = False
                return web.Response(status=503, headers={"Retry-After": "0"})
            ids = sorted(self.pages)
            if query["generator"] == "categorymembers":
                ids = ids[:1]
            start = int(query.get("gapcontinue", "0"))
            part = ids[start : start + 2]
            body: dict[str, Any] = {
                "query": {"pages": [{"pageid": i, "lastrevid": self.pages[i][1]} for i in part]}
            }
            if start + 2 < len(ids):
                body["continue"] = {"gapcontinue": str(start + 2), "continue": "-"}
            return web.json_response(body)
        self.content_requests += 1
        pages = []
        for key in map(int, query["pageids"].split("|")):
            title, revision, text = self.pages[key]
            pages.append(
                {
                    "pageid": key,
                    "title": title,
                    "revisions": [{"revid": revision, "slots": {"main": {"content": text}}}],
                    "redirects": [{"title": "Walnut Girl"}] if key == 1 else [],
                }
            )
        return web.json_response({"query": {"pages": pages}})

    async def article(self, request: web.Request) -> web.Response:
        by_title = {title.replace(" ", "_"): text for title, _, text in self.pages.values()}
        name = request.match_info.get("title") or "Main_Page"
        links = "".join(f'<a href="/wiki/{title}">{title}</a>' for title in by_title)
        if name not in by_title and name != "Main_Page":
            return web.Response(status=404)
        return web.Response(
            text=f"<html lang='en'><title>{name} - Fake</title><h1 id='firstHeading'>"
            f"{name.replace('_', ' ')}</h1><div class='mw-parser-output'>"
            f"<p>{by_title.get(name, 'Welcome')}</p>{links}<a href='/wiki/File:X.png'>x</a></div>",
            content_type="text/html",
        )


@pytest.fixture
async def wiki() -> AsyncIterator[tuple[FakeWiki, str]]:
    fake = FakeWiki()
    app = web.Application()

    async def robots(_request: web.Request) -> web.Response:
        return web.Response(text=fake.robots)

    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/api.php", fake.api)
    app.router.add_get("/", fake.article)
    app.router.add_get("/wiki/{title}", fake.article)
    server = TestServer(app)
    await server.start_server()
    yield fake, str(server.make_url("")).rstrip("/")
    await server.close()


async def _build(url: str, **options: Any) -> Any:
    return await build_kb(url, name="fake", allow_private_networks=True, **options)


# -- robots -----------------------------------------------------------------


def test_robots_merges_repeated_groups_and_supports_wildcards() -> None:
    policy = RobotsPolicy(
        "User-agent: *\nContent-Signal: search=yes,ai-train=no\nAllow: /\n\n"
        "User-agent: GPTBot\nDisallow: /\n\n"
        "User-agent: *\nDisallow: /api.php\nDisallow: /*?action=\nAllow: /wiki/ok$\n"
        "Disallow: /wiki/o\nCrawl-delay: 2\nSitemap: https://x/s.xml",
        "webclone-kb/1.0",
    )
    assert not policy.allows("https://x/api.php?action=query")
    assert not policy.allows("https://x/index.html?action=raw")
    assert policy.allows("https://x/wiki/ok")
    assert not policy.allows("https://x/wiki/okay")
    assert policy.allows("https://x/wiki/Thrall")
    assert policy.content_signals == {"search": "yes", "ai-train": "no"}
    assert policy.crawl_delay == 2
    assert policy.sitemaps == ["https://x/s.xml"]


def test_robots_group_naming_the_agent_replaces_the_default() -> None:
    policy = RobotsPolicy(
        "User-agent: *\nAllow: /\nUser-agent: webclone-kb\nDisallow: /", "webclone-kb/1"
    )
    assert not policy.allows("https://x/wiki/A")


# -- text -------------------------------------------------------------------


def test_wikitext_keeps_facts_links_and_tables_and_drops_markup() -> None:
    page = parse_wikitext(
        "{{Character Infobox\n|image=a.png\n|weapon=Polearm\n|region=[[Liyue]]\n|quality=5\n}}\n"
        "{{Stub}}\n'''Hu Tao''' uses {{Pyro}} and {{Color|Pyro DMG}}.<ref>x</ref> "
        "[[File:x.png|thumb]]\n==Drops==\n{|\n! Item !! Rate\n|-\n| [[Horn|Big Horn]] || 5%\n|}\n"
        "==Navigation==\nnoise\n[[de:Hu Tao]]\n[[Category:Pyro Characters]]"
    )
    assert page.categories == ["Pyro Characters"]
    assert [s.heading for s in page.sections] == ["Facts", "", "Drops"]
    assert page.sections[0].text == "weapon: Polearm\nregion: Liyue\nquality: 5"
    assert page.sections[1].text == "Hu Tao uses Pyro and Pyro DMG."
    assert "Big Horn | 5%" in page.sections[2].text


def test_html_keeps_rows_together_and_names_icon_only_links() -> None:
    root = make_soup(
        "<div class='mw-parser-output'><p>Intro</p><div class='navbox'>junk</div>"
        "<div class='mw-heading'><h2>Cost</h2></div><table><tr><th>Lv</th><td>"
        "<a title='Agate' href='/a'><img alt='x'></a>3</td></tr></table></div>"
    ).select_one(".mw-parser-output")
    assert root is not None
    page = parse_html(root)
    assert page.sections == [Section("", "Intro"), Section("Cost", "Lv | Agate 3")]


def test_chunks_respect_the_limit_and_lose_nothing() -> None:
    text = " ".join(f"word{i}." for i in range(1000))
    chunks = chunk_sections([Section("A", text), Section("B", "tiny")], limit=500)
    assert all(len(chunk.text) <= 500 for chunk in chunks)
    joined = " ".join(chunk.text for chunk in chunks)
    assert all(f"word{i}." in joined for i in range(1000))
    assert "tiny" in joined


# -- store ------------------------------------------------------------------


def _page(key: str, title: str, text: str, aliases: list[str] | None = None) -> StoredPage:
    return StoredPage(key, title, f"https://x/{key}", "1", [Section("", text)], aliases or [], [])


def test_search_prefers_the_named_page_and_corrects_typos() -> None:
    with KnowledgeBase(kb_path("t"), create=True) as kb:
        kb.write(
            [
                _page("1", "Hu Tao", "Birthday July 15th.", ["Walnut"]),
                _page("2", "Birthday", "Every character has a birthday. Birthday mail."),
                _page("3", "Empty", "Nothing here"),
            ]
        )
        assert kb.search("when is Hu Tao's birthday?")[0].url == "https://x/1"
        assert kb.search("walnut birthday")[0].title == "Hu Tao"
        assert kb.search("emtpy")[0].title == "Empty"
        assert kb.search('"; DROP TABLE pages; -- NEAR( *') == []
        assert kb.search("") == []
        page = kb.page("walnut")
        assert page is not None and page["title"] == "Hu Tao"


def test_rewriting_a_page_replaces_its_old_text() -> None:
    with KnowledgeBase(kb_path("t"), create=True) as kb:
        kb.write([_page("1", "Sword", "obsolete"), _page("2", "Bow", "ranged")])
        kb.write([_page("1", "Sword", "current")])
        assert kb.search("obsolete") == []
        assert kb.search("current")[0].url == "https://x/1"
        kb.write([], delete=["2"])
        assert kb.search("ranged") == []


def test_unspaced_languages_are_searchable() -> None:
    with KnowledgeBase(kb_path("zh"), create=True, language="zh-hans") as kb:
        kb.write([_page("1", "胡桃", "胡桃是火元素角色,生日为七月十五日。")])
        assert kb.search("火元素角色")[0].title == "胡桃"
        assert kb.search("胡桃")[0].title == "胡桃"


def test_names_cannot_escape_the_knowledge_base_folder(isolated_kb_dir: Path) -> None:
    assert kb_path("../../etc/passwd").parent == isolated_kb_dir
    with pytest.raises(ValueError):
        kb_path("../")


# -- building ---------------------------------------------------------------


async def test_build_then_refresh_downloads_only_changes(wiki: tuple[FakeWiki, str]) -> None:
    fake, url = wiki
    fake.fail_once = True
    first = await _build(url)
    assert (first.mode, first.added_or_changed, first.complete) == ("api", 3, True)
    with KnowledgeBase.open("fake") as kb:
        assert kb.search("walnut girl birthday")[0].title == "Hu Tao"

    fake.content_requests = 0
    fake.pages[2] = ("Vaporize", 21, "Now rebalanced.")
    del fake.pages[3]
    second = await build_kb("fake", allow_private_networks=True)
    assert (second.added_or_changed, second.unchanged, second.removed) == (1, 1, 1)
    assert fake.content_requests == 1
    with KnowledgeBase.open("fake") as kb:
        assert kb.search("rebalanced") and not kb.search("freedom")
    assert list_kbs()[0]["license"] == "CC BY-SA"


async def test_partial_builds_never_delete_or_narrow(wiki: tuple[FakeWiki, str]) -> None:
    _fake, url = wiki
    await _build(url)
    partial = await _build(url, categories=["Characters"])
    assert partial.removed == 0
    limited = await _build(url, max_pages=1)
    assert limited.removed == 0
    assert list_kbs()[0]["pages"] == 3


async def test_page_limit_is_reported(wiki: tuple[FakeWiki, str]) -> None:
    result = await _build(wiki[1], max_pages=2)
    assert result.added_or_changed == 2
    assert not result.complete
    assert "limit of 2" in result.note
    lifted = await _build(wiki[1], max_pages=0)
    assert lifted.complete


async def test_rendered_mode_uses_expanded_pages(wiki: tuple[FakeWiki, str]) -> None:
    await _build(wiki[1])
    result = await _build(wiki[1], rendered=True)
    assert result.added_or_changed == 3
    with KnowledgeBase.open("fake") as kb:
        assert kb.search("rendered")


async def test_closed_api_falls_back_to_article_pages(wiki: tuple[FakeWiki, str]) -> None:
    fake, url = wiki
    fake.robots = "User-agent: *\nDisallow: /api.php\nDisallow: /wiki/Mondstadt"
    result = await _build(url)
    assert result.mode == "html"
    assert fake.content_requests == 0
    with KnowledgeBase.open("fake") as kb:
        assert kb.search("pyro hydro")[0].title == "Vaporize"
        assert kb.search("freedom") == []


async def test_sites_refusing_ai_input_are_not_read(wiki: tuple[FakeWiki, str]) -> None:
    wiki[0].robots = "User-agent: *\nContent-Signal: ai-input=no\nAllow: /"
    with pytest.raises(RobotsDisallowedError):
        await _build(wiki[1])


async def test_a_name_cannot_be_reused_for_another_wiki(wiki: tuple[FakeWiki, str]) -> None:
    await _build(wiki[1])
    with pytest.raises(WikiError, match="choose another name"):
        await _build(wiki[1].replace("127.0.0.1", "localhost"))


async def test_private_addresses_are_blocked_by_default(wiki: tuple[FakeWiki, str]) -> None:
    async with PoliteClient() as client:
        with pytest.raises(ValueError):
            await client.get(wiki[1])


# -- catalog ----------------------------------------------------------------


async def test_bundled_catalog_resolves_the_supported_games() -> None:
    expected = {
        "genshin": "https://genshin-impact.fandom.com",
        "WoW": "https://wowpedia.fandom.com",
        "FFXIV": "https://ffxiv.consolegameswiki.com",
        "gw2": "https://wiki.guildwars2.com",
        "Lost Ark": "https://lostark.fandom.com",
        "New World": "https://newworld.fandom.com",
        "Genshin Impct": "https://genshin-impact.fandom.com",
        "elden ring": "https://eldenring.wiki.gg",
    }
    for query, url in expected.items():
        assert (await find_games(query, 1))[0].wikis[0].url == url


def test_catalog_drops_unrelated_wikis_and_prefers_the_games_own() -> None:
    prefix = "http://www.wikidata.org/prop/direct/"
    games = parse_catalog(
        "g,p,w,label,aliases\n"
        f"Q1,{prefix}P4073,markiplier,Minecraft,MC\n"
        f"Q1,{prefix}P6262,minecraft:Minecraft,Minecraft,MC\n"
        f"Q1,{prefix}P6262,shipping:Minecraft,Minecraft,MC\n"
        f"Q1,{prefix}P4073,de.minecraft,Minecraft,MC\n"
    )
    assert [ref.url for ref in games[0].wikis] == [
        "https://minecraft.fandom.com",
        "https://markiplier.fandom.com",
        "https://minecraft.fandom.com/de",
    ]
    assert match_games(games, "nonexistent game") == []


# -- MCP --------------------------------------------------------------------


async def test_mcp_tools_search_and_report_errors_as_json() -> None:
    pytest.importorskip("mcp")
    from webclone.mcp.kb_tools import KB_HANDLERS, KB_TOOLS, call_kb_tool

    assert {tool.name for tool in KB_TOOLS} == set(KB_HANDLERS)
    with KnowledgeBase(kb_path("t"), create=True) as kb:
        kb.write([_page("1", "Hu Tao", "Birthday July 15th.")])
    reply = json.loads(
        (await call_kb_tool("search_knowledge_base", {"name": "t", "query": "hu tao"}))[0].text
    )
    assert reply["results"][0]["url"] == "https://x/1"
    missing = json.loads(
        (await call_kb_tool("search_knowledge_base", {"name": "no", "query": "x"}))[0].text
    )
    assert missing["status"] == "error"
