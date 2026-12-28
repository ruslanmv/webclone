"""Build and refresh knowledge bases.

First build, interrupted build and refresh are one operation: list the wiki's
pages, compare revisions with what is stored, and download only the difference.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from webclone.kb.catalog import find_games
from webclone.kb.http import PoliteClient, WikiError
from webclone.kb.sources import RawPage, Source, open_source
from webclone.kb.store import KnowledgeBase, StoredPage, kb_path, slugify
from webclone.kb.text import chunk_sections

API_DELAY = 0.2
HTML_DELAY = 1.0
API_WORKERS = 2
HTML_PAGE_LIMIT = 1000  # article pages come one per second; ask before taking more


@dataclass
class BuildProgress:
    """Live state of a build."""

    phase: str = "connecting"
    done: int = 0
    total: int = 0


@dataclass(frozen=True)
class BuildResult:
    """Outcome of a build."""

    name: str
    path: str
    source: str
    mode: str
    added_or_changed: int
    unchanged: int
    removed: int
    complete: bool
    requests: int
    seconds: float
    note: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready dict."""
        return asdict(self)


def _prepare(page: RawPage) -> StoredPage:
    parsed = page.parse()
    return StoredPage(
        key=page.key,
        title=page.title,
        url=page.url,
        revision=page.revision,
        chunks=chunk_sections(parsed.sections),
        aliases=page.aliases,
        categories=parsed.categories,
    )


def _prepare_all(pages: list[RawPage]) -> list[StoredPage]:
    return [_prepare(page) for page in pages]


async def _resolve(source: str) -> tuple[str, str]:
    """Return (default name, wiki URL) for a game name or a URL."""
    if "://" in source:
        host = source.split("://", 1)[1].split("/", 1)[0]
        return host.removeprefix("www."), source
    games = await find_games(source, limit=1)
    if not games:
        raise WikiError(f"no wiki known for {source!r}; pass the wiki's URL instead")
    return games[0].name, games[0].wikis[0].url


async def build_kb(
    source: str,
    *,
    name: str | None = None,
    categories: list[str] | None = None,
    max_pages: int | None = None,
    rendered: bool | None = None,
    on_progress: Callable[[BuildProgress], None] | None = None,
    allow_private_networks: bool = False,
) -> BuildResult:
    """Create or refresh the knowledge base for a game name or wiki URL.

    Naming an existing knowledge base as ``source`` refreshes it with the same
    wiki, categories, page limit and mode it was built with.

    ``max_pages=0`` removes the limit. ``rendered`` has the wiki expand its
    templates, which captures generated tables but takes a request per page.
    """
    started = time.monotonic()
    categories = list(categories or [])
    if max_pages is not None and max_pages < 0:
        raise ValueError("max_pages must not be negative")
    path = kb_path(name or source)
    if "://" not in source and path.exists():
        with KnowledgeBase(path) as existing:
            url = existing.meta("url")
        label = name or source
    else:
        label, url = await _resolve(source)
        label = name or label
        path = kb_path(label)

    previous: dict[str, Any] = {}
    was_complete = False
    if path.exists():
        with KnowledgeBase(path) as existing:
            previous = json.loads(existing.meta("scope") or "{}")
            was_complete = existing.meta("complete") == "1"
    if rendered is None:
        rendered = bool(previous.get("rendered", False))
    if max_pages is None:
        max_pages = previous.get("max_pages")
    if previous and not categories:
        categories = previous["categories"]
        scope_categories = categories
    elif previous:
        # Adding categories widens what later refreshes cover; it never narrows it.
        old = previous["categories"]
        scope_categories = list(dict.fromkeys([*old, *categories])) if old else []
    else:
        scope_categories = categories

    progress = BuildProgress()

    def report(**changes: Any) -> None:
        for key, value in changes.items():
            setattr(progress, key, value)
        if on_progress:
            on_progress(progress)

    report()
    async with PoliteClient(
        delay=API_DELAY, allow_private_networks=allow_private_networks
    ) as client:
        wiki = await open_source(client, url, rendered)
        if wiki.mode == "html":
            client.delay = max(client.delay, HTML_DELAY)
        default_limit = HTML_PAGE_LIMIT if wiki.mode == "html" else None
        limit = default_limit if max_pages is None else (max_pages or None)
        with KnowledgeBase(path, create=True, language=wiki.site.language) as kb:
            if kb.meta("url") not in {"", url}:
                raise WikiError(
                    f"knowledge base {path.stem!r} was built from {kb.meta('url')}; "
                    "choose another name"
                )
            signals = (await client.robots(url)).content_signals
            kb.set_meta(
                url=url,
                source=url,
                site=wiki.site.name,
                license=wiki.site.license,
                license_url=wiki.site.license_url,
                content_signals=", ".join(f"{k}={v}" for k, v in signals.items()),
                scope=json.dumps(
                    {
                        "categories": scope_categories,
                        "max_pages": max_pages,
                        "rendered": rendered,
                    }
                ),
                complete="0",
            )
            changed, unchanged, removed, capped = await _sync(wiki, kb, categories, limit, report)
            report(phase="optimizing")
            if changed or removed:
                kb.optimize()
            whole = (not capped and not categories) or (was_complete and not scope_categories)
            kb.set_meta(
                complete="1" if whole else "0",
                updated=datetime.now(UTC).isoformat(timespec="seconds"),
            )
        requests = client.requests

    notes = []
    if capped:
        notes.append(
            f"stopped at the limit of {limit} pages; raise max_pages (0 = no limit) for more"
        )
    if wiki.mode == "html":
        notes.append("this wiki's robots.txt closes its bulk API, so pages were read one by one")
    report(phase="done")
    return BuildResult(
        name=slugify(label),
        path=str(path),
        source=url,
        mode=wiki.mode,
        added_or_changed=changed,
        unchanged=unchanged,
        removed=removed,
        complete=whole,
        requests=requests,
        seconds=round(time.monotonic() - started, 1),
        note="; ".join(notes),
    )


async def _sync(
    wiki: Source,
    kb: KnowledgeBase,
    categories: list[str],
    limit: int | None,
    report: Callable[..., None],
) -> tuple[int, int, int, bool]:
    """Bring ``kb`` in line with ``wiki``: (changed, unchanged, removed, hit the limit)."""
    report(phase="listing pages")
    # One extra page tells "exactly the limit" from "cut off at the limit".
    refs = await wiki.list_pages(categories, limit + 1 if limit else None)
    if refs is None:
        count = 0
        cap = limit or sys.maxsize
        report(phase="downloading", total=limit or 0)
        async for page in wiki.crawl(cap):
            kb.write([_prepare(page)])
            count += 1
            report(done=count)
        if not count:
            raise WikiError("no readable article pages found")
        return count, 0, 0, count >= cap

    capped = bool(limit and len(refs) > limit)
    refs = refs[:limit] if limit else refs
    if not refs:
        raise WikiError(f"no pages found{f' in categories {categories}' if categories else ''}")
    stored = kb.revisions()
    todo = [ref for ref in refs if not ref.revision or stored.get(ref.key) != ref.revision]
    # Only a full listing proves that a page is gone.
    gone = [] if capped or categories else list(stored.keys() - {ref.key for ref in refs})
    if gone:
        kb.write([], delete=gone)

    report(phase="downloading", total=len(todo))
    batches = iter([todo[i : i + wiki.batch_size] for i in range(0, len(todo), wiki.batch_size)])
    ready: asyncio.Queue[tuple[int, list[RawPage]] | None] = asyncio.Queue(maxsize=4)
    workers = API_WORKERS if wiki.mode == "api" else 1
    saved = 0

    async def download() -> None:
        for batch in batches:
            await ready.put((len(batch), await wiki.fetch(batch)))
        await ready.put(None)

    async def save() -> None:
        nonlocal saved
        finished = processed = 0
        while finished < workers:
            item = await ready.get()
            if item is None:
                finished += 1
                continue
            pages = await asyncio.to_thread(_prepare_all, item[1])
            kb.write(pages)
            saved += len(pages)
            processed += item[0]
            report(done=processed)

    async with asyncio.TaskGroup() as group:
        for _ in range(workers):
            group.create_task(download())
        group.create_task(save())
    return saved, len(refs) - len(todo), len(gone), capped
