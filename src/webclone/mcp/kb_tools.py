"""MCP tools for building and searching game knowledge bases."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any

from mcp.types import TextContent, Tool

from webclone.kb import BuildProgress, KnowledgeBase, build_kb, find_games, list_kbs
from webclone.kb.store import slugify

_QUICK_BUILD_SECONDS = 20.0

KB_TOOLS = [
    Tool(
        name="find_game_wiki",
        description=(
            "Find the wikis that cover a video game, by name, abbreviation or approximate "
            "spelling. Use before build_knowledge_base when the game is ambiguous."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Game name, e.g. 'Genshin' or 'FFXIV'"},
                "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
        },
    ),
    Tool(
        name="build_knowledge_base",
        description=(
            "Build a local, searchable knowledge base from a game wiki, or refresh an existing "
            "one with only the pages that changed. Large wikis continue in the background: "
            "follow them with knowledge_base_status. Already saved pages are searchable meanwhile."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Game name, wiki URL, or existing knowledge base name",
                },
                "name": {"type": "string", "description": "Name for the knowledge base"},
                "categories": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Limit to these wiki categories, e.g. ['Playable Characters']",
                },
                "max_pages": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Page limit; 0 removes it",
                },
                "rendered": {
                    "type": "boolean",
                    "description": (
                        "Expand wiki templates to capture generated tables such as talents "
                        "or drop lists. One request per page, so combine with categories."
                    ),
                },
            },
            "required": ["source"],
        },
    ),
    Tool(
        name="knowledge_base_status",
        description="List local knowledge bases and the progress of builds in this session.",
        inputSchema={"type": "object", "properties": {}},
    ),
    Tool(
        name="search_knowledge_base",
        description=(
            "Answer a question about a game from its local knowledge base. Takes a natural "
            "question or keywords and returns the best passages with source URLs to cite."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Knowledge base name"},
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
                "max_chars": {
                    "type": "integer",
                    "default": 6000,
                    "minimum": 200,
                    "description": "Upper bound on returned text, to fit a context window",
                },
            },
            "required": ["name", "query"],
        },
    ),
    Tool(
        name="get_knowledge_page",
        description="Read one whole wiki page from a knowledge base by title or alias.",
        inputSchema={
            "type": "object",
            "properties": {"name": {"type": "string"}, "title": {"type": "string"}},
            "required": ["name", "title"],
        },
    ),
]


class _Job:
    """A build running in its own thread, so searches stay responsive."""

    def __init__(self, args: dict[str, Any]) -> None:
        self.progress = BuildProgress()
        self.task = asyncio.create_task(asyncio.to_thread(self._run, args))

    def _run(self, args: dict[str, Any]) -> dict[str, Any]:
        def update(progress: BuildProgress) -> None:
            self.progress = progress

        result = asyncio.run(
            build_kb(
                args["source"],
                name=args.get("name"),
                categories=args.get("categories"),
                max_pages=args.get("max_pages"),
                rendered=args.get("rendered"),
                on_progress=update,
            )
        )
        return result.to_dict()

    def describe(self) -> dict[str, Any]:
        if not self.task.done():
            return {"status": "running", **asdict(self.progress)}
        error = self.task.exception()
        if error is None:
            return {"status": "success", **self.task.result()}
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        return {"status": "error", "error": str(error)}


_jobs: dict[str, _Job] = {}


async def _find(args: dict[str, Any]) -> dict[str, Any]:
    games = await find_games(args["query"], int(args.get("limit", 5)))
    return {"status": "success", "games": [asdict(game) for game in games]}


async def _build(args: dict[str, Any]) -> dict[str, Any]:
    label = slugify(args.get("name") or args["source"])
    job = _jobs.get(label)
    if job is None or job.task.done():
        job = _jobs[label] = _Job(args)
    await asyncio.wait({job.task}, timeout=_QUICK_BUILD_SECONDS)
    return {"job": label, **job.describe()}


async def _status(_args: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "success",
        "builds": {label: job.describe() for label, job in _jobs.items()},
        "knowledge_bases": await asyncio.to_thread(list_kbs),
    }


async def _search(args: dict[str, Any]) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        with KnowledgeBase.open(args["name"]) as kb:
            hits = kb.search(
                args["query"], int(args.get("limit", 5)), int(args.get("max_chars", 6000))
            )
            return {
                "status": "success",
                "site": kb.meta("site"),
                "license": kb.meta("license"),
                "results": [asdict(hit) for hit in hits],
            }

    return await asyncio.to_thread(run)


async def _page(args: dict[str, Any]) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        with KnowledgeBase.open(args["name"]) as kb:
            page = kb.page(args["title"])
        if page is None:
            return {"status": "error", "error": f"no page titled {args['title']!r}"}
        return {"status": "success", **page}

    return await asyncio.to_thread(run)


KB_HANDLERS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
    "find_game_wiki": _find,
    "build_knowledge_base": _build,
    "knowledge_base_status": _status,
    "search_knowledge_base": _search,
    "get_knowledge_page": _page,
}


async def call_kb_tool(name: str, args: dict[str, Any]) -> list[TextContent]:
    """Run a knowledge base tool and wrap its result, or its error, as JSON text."""
    try:
        result = await KB_HANDLERS[name](args)
    except Exception as exc:
        result = {"status": "error", "error": str(exc)}
    return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
