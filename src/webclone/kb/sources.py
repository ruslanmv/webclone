"""Read pages from a MediaWiki site through its API or its article pages."""

from __future__ import annotations

import gzip
import io
import re
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, unquote, urljoin, urlsplit

from webclone.kb.http import PoliteClient, RobotsDisallowedError, WikiError
from webclone.kb.text import ParsedPage, make_soup, parse_html, parse_wikitext

_API_PATHS = ("/api.php", "/w/api.php", "/mediawiki/api.php")
_FETCH_SIZE = 50  # the API's limit for page content per request
_MAX_SITEMAP_BYTES = 200 * 1024 * 1024


@dataclass(frozen=True)
class PageRef:
    """A page known to exist; ``revision`` is empty when the site does not say."""

    key: str
    revision: str


@dataclass
class RawPage:
    """A downloaded page, parsed later so downloads are not held up."""

    key: str
    title: str
    url: str
    revision: str
    content: str
    is_html: bool
    aliases: list[str] = field(default_factory=list)

    def parse(self) -> ParsedPage:
        """Convert the content to plain-text sections."""
        if not self.is_html:
            return parse_wikitext(self.content)
        soup = make_soup(self.content)
        root = soup.select_one("#mw-content-text .mw-parser-output") or soup.select_one(
            ".mw-parser-output"
        )
        parsed = parse_html(root) if root else ParsedPage()
        parsed.categories = [a.get_text() for a in soup.select("#mw-normal-catlinks li a")]
        return parsed


@dataclass
class SiteInfo:
    """What a wiki says about itself."""

    name: str
    language: str
    license: str
    license_url: str


class Source(Protocol):
    """A way of reading one wiki."""

    site: SiteInfo
    mode: str
    batch_size: int

    async def list_pages(self, categories: list[str], limit: int | None) -> list[PageRef] | None:
        """List pages, or return None when the site offers no listing."""

    async def fetch(self, refs: list[PageRef]) -> list[RawPage]:
        """Download pages; ones that no longer exist are left out."""

    def crawl(self, limit: int) -> AsyncIterator[RawPage]:
        """Discover pages by following links."""


class ApiSource:
    """Bulk access through ``api.php``: 50 full pages per request."""

    mode = "api"

    def __init__(
        self,
        client: PoliteClient,
        api: str,
        general: dict[str, Any],
        rights: Any,
        rendered: bool = False,
    ) -> None:
        """Wrap an API endpoint whose site information was already read.

        With ``rendered`` the server expands templates, which captures generated
        tables at the cost of one request per page.
        """
        self._rendered = rendered
        self.batch_size = 1 if rendered else _FETCH_SIZE
        self._client = client
        self._api = api
        base = str(general.get("server") or "")
        base = f"https:{base}" if base.startswith("//") else base
        self._article = urljoin(api, base) + str(general.get("articlepath", "/wiki/$1"))
        self.site = SiteInfo(
            name=str(general.get("sitename", "")),
            language=str(general.get("lang", "en")),
            license=str((rights or {}).get("text", "")),
            license_url=str((rights or {}).get("url", "")),
        )

    async def _query(self, params: dict[str, str]) -> AsyncIterator[dict[str, Any]]:
        base = {"action": "query", "format": "json", "formatversion": "2", "maxlag": "5"}
        extra: dict[str, str] = {}
        while True:
            data = await self._client.get_json(self._api, {**base, **params, **extra})
            yield data.get("query", {})
            if "continue" not in data:
                return
            following = {key: str(value) for key, value in data["continue"].items()}
            if following == extra:
                raise WikiError(f"{self._api} repeated a continuation token")
            extra = following

    async def list_pages(self, categories: list[str], limit: int | None) -> list[PageRef]:
        """List article ids and current revisions, 500 per request."""
        if categories:
            queries = [
                {
                    "generator": "categorymembers",
                    "gcmtitle": f"Category:{category}",
                    "gcmnamespace": "0",
                    "gcmlimit": "500",
                }
                for category in categories
            ]
        else:
            queries = [
                {"generator": "allpages", "gapfilterredir": "nonredirects", "gaplimit": "500"}
            ]
        found: dict[str, PageRef] = {}
        for query in queries:
            async for part in self._query({**query, "prop": "info"}):
                for page in part.get("pages", []):
                    if "lastrevid" in page:
                        key = str(page["pageid"])
                        found[key] = PageRef(key, self._revision(page["lastrevid"]))
                if limit and len(found) >= limit:
                    return list(found.values())[:limit]
        return list(found.values())

    def _revision(self, revision: object) -> str:
        # Marked, so switching modes downloads the page again.
        return f"rendered-{revision}" if self._rendered else str(revision)

    async def fetch(self, refs: list[PageRef]) -> list[RawPage]:
        """Download wikitext and redirects for up to 50 pages."""
        pages: dict[str, RawPage] = {}
        aliases: dict[str, list[str]] = {}
        params = {
            "pageids": "|".join(ref.key for ref in refs),
            "prop": "revisions|redirects",
            "rvprop": "ids" if self._rendered else "content|ids",
            "rvslots": "main",
            "rdlimit": "max",
            "rdnamespace": "0",
            "rdprop": "title",
        }
        async for part in self._query(params):
            for page in part.get("pages", []):
                key = str(page.get("pageid", ""))
                aliases.setdefault(key, []).extend(r["title"] for r in page.get("redirects", []))
                for revision in page.get("revisions", []):
                    title = str(page["title"])
                    pages[key] = RawPage(
                        key=key,
                        title=title,
                        url=self._article.replace("$1", quote(title.replace(" ", "_"), "/:")),
                        revision=self._revision(revision["revid"]),
                        content=""
                        if self._rendered
                        else str(revision["slots"]["main"].get("content", "")),
                        is_html=self._rendered,
                    )
        for key, page in pages.items():
            page.aliases = aliases.get(key, [])
            if self._rendered:
                page.content = await self._render(key)
        return list(pages.values())

    async def _render(self, key: str) -> str:
        data = await self._client.get_json(
            self._api,
            {
                "action": "parse",
                "pageid": key,
                "prop": "text",
                "disableeditsection": "1",
                "format": "json",
                "formatversion": "2",
                "maxlag": "5",
            },
        )
        return str(data["parse"]["text"])

    async def crawl(self, limit: int) -> AsyncIterator[RawPage]:  # noqa: ARG002
        """Not needed: the API always lists pages."""
        raise NotImplementedError
        yield  # pragma: no cover


class HtmlSource:
    """Article pages, for wikis whose robots.txt closes the API to crawlers."""

    mode = "html"
    batch_size = 1

    def __init__(self, client: PoliteClient, home_url: str, home_html: bytes) -> None:
        """Wrap a wiki given its downloaded main page."""
        self._client = client
        self._home_url = home_url
        self._home_html = home_html
        text = home_html.decode("utf-8", "replace")
        soup = make_soup(home_html)
        parts = urlsplit(home_url)
        prefix = parts.path.split("/wiki/")[0] if "/wiki/" in parts.path else ""
        # Nearly every wiki serves articles from /wiki/; a few use /w/.
        hrefs = [str(link["href"]) for link in soup.select("a[href]")]
        folder = max(("wiki", "w"), key=lambda name: sum(f"/{name}/" in href for href in hrefs))
        self._articles = f"{parts.scheme}://{parts.netloc}{prefix}/{folder}/"
        name = soup.select_one('meta[property="og:site_name"]')
        rights = soup.select_one('link[rel="license"], a[rel="license"], #footer-info-copyright a')
        database = re.search(r'"wgDBname":"([\w-]+)"', text)
        self._database = database.group(1) if database else ""
        title = soup.title.get_text() if soup.title else parts.netloc
        self.site = SiteInfo(
            name=str(name["content"]) if name else re.split(r" [-–—] ", title)[-1].strip(),
            language=str(soup.html.get("lang") or "en") if soup.html else "en",
            license=(rights.get_text(strip=True) or urljoin(home_url, str(rights["href"])))
            if rights
            else "",
            license_url=urljoin(home_url, str(rights["href"])) if rights else "",
        )

    def _article_key(self, url: str) -> str | None:
        """Return the title part of an article URL, or None for anything else."""
        url = url.split("#", 1)[0]
        if not url.startswith(self._articles) or "?" in url:
            return None
        key = unquote(url[len(self._articles) :])
        # "Namespace:Page" is not an article, but "Title: Subtitle" is.
        return None if not key or re.match(r"[^:]+:(?!_)", key) else key

    async def list_pages(self, categories: list[str], limit: int | None) -> list[PageRef] | None:
        """List pages from categories or from the sitemap."""
        if categories:
            found: dict[str, PageRef] = {}
            for category in categories:
                async for key in self._category(category):
                    found.setdefault(key, PageRef(key, ""))
                    if limit and len(found) >= limit:
                        return list(found.values())
            return list(found.values())
        return await self._sitemap(limit)

    async def _category(self, category: str) -> AsyncIterator[str]:
        url: str | None = f"{self._articles}Category:{quote(category.replace(' ', '_'))}"
        visited: set[str] = set()
        while url and url not in visited:
            visited.add(url)
            status, body, final = await self._client.get(url)
            if status != 200:
                raise WikiError(f"category {category!r}: HTTP {status}")
            soup = make_soup(body)
            for link in soup.select("#mw-pages li a[href]"):
                key = self._article_key(urljoin(final, str(link["href"])))
                if key:
                    yield key
            following = [
                urljoin(final, str(link["href"]))
                for link in soup.select("#mw-pages > a[href]")
                if "pagefrom=" in str(link["href"])
            ]
            url = following[0].split("#")[0] if following else None

    async def _sitemap(self, limit: int | None) -> list[PageRef] | None:
        queue = deque((await self._client.robots(self._home_url)).sitemaps)
        if not queue and self._database:
            queue.append(urljoin(self._home_url, f"/sitemaps/sitemap-index-{self._database}.xml"))
        found: dict[str, PageRef] = {}
        visited: set[str] = set()
        while queue:
            url = queue.popleft()
            # MediaWiki names sitemaps by namespace; only NS_0 holds articles.
            if url in visited or re.search(r"-NS_(?!0-)\d+-", url):
                continue
            visited.add(url)
            try:
                status, body, _ = await self._client.get(url)
            except RobotsDisallowedError:
                continue
            if status != 200:
                continue
            if body[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(body)) as archive:
                    body = archive.read(_MAX_SITEMAP_BYTES)
            text = body.decode("utf-8", "replace")
            if "<sitemapindex" in text[:2000]:
                queue.extend(re.findall(r"<loc>\s*([^<\s]+)", text))
                continue
            for entry in re.findall(r"<url>(.*?)</url>", text, re.DOTALL):
                location = re.search(r"<loc>\s*([^<\s]+)", entry)
                modified = re.search(r"<lastmod>\s*([^<\s]+)", entry)
                key = (
                    self._article_key(location.group(1).replace("&amp;", "&")) if location else None
                )
                if key:
                    found[key] = PageRef(key, modified.group(1) if modified else "")
            if limit and len(found) >= limit:
                return list(found.values())[:limit]
        return list(found.values()) or None

    async def fetch(self, refs: list[PageRef]) -> list[RawPage]:
        """Download article pages one by one."""
        pages = []
        for ref in refs:
            page, _links = await self._article(ref)
            if page:
                pages.append(page)
        return pages

    async def _article(self, ref: PageRef) -> tuple[RawPage | None, list[str]]:
        try:
            status, body, final = await self._client.get(
                self._articles + quote(ref.key.replace(" ", "_"), "/:")
            )
        except RobotsDisallowedError:
            return None, []
        if status in {404, 410}:
            return None, []
        if status != 200:
            raise WikiError(f"HTTP {status} from {final}")
        html = body.decode("utf-8", "replace")
        if "mw-parser-output" not in html:
            return None, []
        soup = make_soup(html)
        heading = soup.select_one("#firstHeading")
        title = heading.get_text(strip=True) if heading else ref.key.replace("_", " ")
        links = [
            key
            for link in soup.select(".mw-parser-output a[href]")
            if (key := self._article_key(urljoin(final, str(link["href"]))))
        ]
        alias = [] if title.replace(" ", "_") == ref.key else [ref.key.replace("_", " ")]
        page = RawPage(ref.key, title, final, ref.revision, html, True, alias)
        return page, links

    async def crawl(self, limit: int) -> AsyncIterator[RawPage]:
        """Breadth-first walk over article links from the main page."""
        soup = make_soup(self._home_html)
        queue: deque[str] = deque()
        seen: set[str] = set()

        def add(keys: list[str]) -> None:
            for key in keys:
                if key not in seen:
                    seen.add(key)
                    queue.append(key)

        add(
            [
                key
                for link in soup.select("a[href]")
                if (key := self._article_key(urljoin(self._home_url, str(link["href"]))))
            ]
        )
        fetched = 0
        while queue and fetched < limit:
            page, links = await self._article(PageRef(queue.popleft(), ""))
            add(links)
            if page:
                fetched += 1
                yield page


async def open_source(client: PoliteClient, url: str, rendered: bool = False) -> Source:
    """Detect how the wiki at ``url`` may be read and return a source for it."""
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    path = re.sub(r"/(w/|mediawiki/)?(api|index)\.php$", "", parts.path)
    prefix = path.split("/wiki/")[0].removesuffix("/wiki").rstrip("/")
    root = f"{parts.scheme}://{parts.netloc}{prefix}"
    policy = await client.robots(root)
    if policy.forbids_ai_input:
        raise RobotsDisallowedError(
            f"{root} does not permit AI input (Content-Signal: ai-input=no)"
        )

    info = {
        "action": "query",
        "meta": "siteinfo",
        "siprop": "general|rightsinfo",
        "format": "json",
        "formatversion": "2",
    }
    for path in _API_PATHS:
        if not policy.allows(f"{root}{path}?action=query"):
            continue
        try:
            data = await client.get_json(root + path, info)
            query = data["query"]
            return ApiSource(
                client, root + path, query["general"], query.get("rightsinfo"), rendered
            )
        except (WikiError, KeyError):
            continue
    status, body, final = await client.get(root + "/")
    if status != 200:
        raise WikiError(f"{root} returned HTTP {status}")
    if urlsplit(final).netloc != parts.netloc:
        return await open_source(
            client, final, rendered
        )  # the wiki moved, e.g. Gamepedia to Fandom
    if b"mw-parser-output" not in body and b"MediaWiki" not in body:
        raise WikiError(f"{root} does not look like a MediaWiki site")
    return HtmlSource(client, final, body)
