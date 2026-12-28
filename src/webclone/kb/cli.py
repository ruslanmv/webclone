"""``webclone kb`` commands."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, TypeVar

import typer
from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeRemainingColumn
from rich.table import Table

from webclone.kb.builder import BuildProgress, BuildResult, build_kb
from webclone.kb.catalog import CURATED, load_catalog, match_games
from webclone.kb.http import WikiError
from webclone.kb.store import KnowledgeBase, list_kbs

kb_app = typer.Typer(help="🎮 Build and search local knowledge bases from game wikis")
console = Console()
T = TypeVar("T")


def _fail(error: BaseException) -> typer.Exit:
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    console.print(f"[red]Error:[/red] {escape(str(error))}")
    return typer.Exit(1)


def _run(work: Coroutine[Any, Any, T]) -> T:
    try:
        return asyncio.run(work)
    except* (WikiError, ValueError, OSError) as group:
        raise _fail(group) from None


def _open(name: str) -> KnowledgeBase:
    try:
        return KnowledgeBase.open(name)
    except (FileNotFoundError, ValueError) as exc:
        raise _fail(exc) from None


@kb_app.command("games")
def games(
    query: str | None = typer.Argument(None, help="Game name or abbreviation"),
    limit: int = typer.Option(20, help="Maximum games to show"),
    refresh: bool = typer.Option(False, "--refresh", help="Download the catalog again"),
    as_json: bool = typer.Option(False, "--json", help="Print JSON"),
) -> None:
    """Find games that have a wiki."""
    catalog = _run(load_catalog(refresh=refresh))
    found = match_games(catalog, query, limit) if query else catalog[: max(limit, len(CURATED))]
    if as_json:
        rows = [{"name": g.name, "wikis": [ref.url for ref in g.wikis]} for g in found]
        typer.echo(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    table = Table(title=f"{len(catalog):,} games in the catalog")
    table.add_column("Game")
    table.add_column("Wikis (best first)", overflow="fold")
    for game in found:
        urls = "\n".join(ref.url for ref in game.wikis[:3])
        table.add_row(escape(game.name), urls)
    console.print(table)


@kb_app.command("build")
def build(
    source: str = typer.Argument(..., help="Game name, wiki URL, or existing knowledge base"),
    name: str | None = typer.Option(None, help="Name of the knowledge base"),
    category: list[str] | None = typer.Option(None, help="Only this wiki category (repeatable)"),
    max_pages: int | None = typer.Option(None, min=0, help="Page limit; 0 removes it"),
    rendered: bool | None = typer.Option(
        None,
        "--rendered/--fast",
        help="Expand templates (captures generated tables; one request per page)",
    ),
) -> None:
    """Create a knowledge base, resume one, or refresh it with changed pages only."""
    with Progress(
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as bar:
        task = bar.add_task("connecting", total=None)

        def show(progress: BuildProgress) -> None:
            bar.update(
                task,
                description=progress.phase,
                completed=progress.done,
                total=progress.total or None,
            )

        result: BuildResult = _run(
            build_kb(
                source,
                name=name,
                categories=category,
                max_pages=max_pages,
                rendered=rendered,
                on_progress=show,
            )
        )
    console.print(
        f"[green]Ready:[/green] {result.name} - {result.added_or_changed:,} pages saved, "
        f"{result.unchanged:,} unchanged, {result.removed:,} removed "
        f"in {result.seconds}s ({result.requests:,} requests)"
    )
    if result.note:
        console.print(f"[yellow]Note:[/yellow] {escape(result.note)}")


@kb_app.command("search")
def search(
    name: str = typer.Argument(..., help="Knowledge base"),
    query: str = typer.Argument(..., help="Question or keywords"),
    limit: int = typer.Option(5, min=1, max=50),
    as_json: bool = typer.Option(False, "--json", help="Print JSON"),
) -> None:
    """Search a knowledge base."""
    with _open(name) as kb:
        started = time.perf_counter()
        hits = kb.search(query, limit)
        elapsed = (time.perf_counter() - started) * 1000
    if as_json:
        typer.echo(json.dumps([hit.__dict__ for hit in hits], ensure_ascii=False, indent=2))
        return
    for hit in hits:
        heading = f" > {hit.heading}" if hit.heading else ""
        console.print(f"[bold cyan]{escape(hit.title + heading)}[/bold cyan]  [dim]{hit.url}[/dim]")
        console.print(escape(hit.text[:600]) + "\n")
    console.print(f"[dim]{len(hits)} results in {elapsed:.1f} ms[/dim]")


@kb_app.command("list")
def list_command() -> None:
    """List knowledge bases."""
    table = Table()
    for column in ("Name", "Pages", "Passages", "MB", "Complete", "Updated", "License"):
        table.add_column(column)
    for info in list_kbs():
        table.add_row(
            info["name"],
            f"{info['pages']:,}",
            f"{info['passages']:,}",
            str(info["size_mb"]),
            "yes" if info["complete"] else "partial",
            info["updated"] or "unfinished",
            escape(info["license"] or "not stated"),
        )
    console.print(table)


@kb_app.command("export")
def export(
    name: str = typer.Argument(..., help="Knowledge base"),
    output: Path = typer.Argument(..., help="JSONL file to write"),
) -> None:
    """Export passages as JSONL, for example to embed them in a vector database."""
    count = 0
    with _open(name) as kb, output.open("w", encoding="utf-8") as file:
        for record in kb.export():
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
            count += 1
    console.print(f"[green]Wrote[/green] {count:,} passages to {escape(str(output))}")
