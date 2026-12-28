"""Single-file SQLite knowledge base with full-text retrieval."""

from __future__ import annotations

import difflib
import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from webclone.kb.text import Section

SCHEMA_VERSION = "1"
# Written without spaces between words, so they are indexed by character trigram.
_UNSPACED_LANGUAGES = ("zh", "ja", "ko", "th")
_WEIGHTS = "10.0, 6.0, 4.0, 1.0"  # title, aliases, heading, text
_CANDIDATES = 60

_STOPWORD_TEXT = """
a an and any are as at be best by can could did do does for from get give good had has have
how i if in into is it its like list me much my need of on or please should show tell that
the their them there these they this to use used using was way we were what when where which
who whom whose why will with would you your about explain
"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())
# Translation lists repeat the page name, so they would outrank real answers.
_LOW_VALUE_HEADINGS = {"other languages", "in other languages", "trivia", "etymology"}


def kb_dir() -> Path:
    """Directory holding knowledge bases (``WEBCLONE_KB_DIR`` or ``~/.webclone/kb``)."""
    path = Path(os.environ.get("WEBCLONE_KB_DIR") or Path.home() / ".webclone" / "kb")
    path.mkdir(parents=True, exist_ok=True)
    return path


def slugify(name: str) -> str:
    """Return the file-safe identifier of a knowledge base."""
    text = unicodedata.normalize("NFKC", name).casefold()
    slug = re.sub(r"[\W_]+", "-", text).strip("-")[:80]
    if not slug:
        raise ValueError(f"not a usable knowledge base name: {name!r}")
    return slug


def kb_path(name: str) -> Path:
    """Return the database path for ``name``; never outside :func:`kb_dir`."""
    return kb_dir() / f"{slugify(name)}.db"


def list_kbs() -> list[dict[str, Any]]:
    """Describe every knowledge base on disk."""
    found = []
    for path in sorted(kb_dir().glob("*.db")):
        try:
            with KnowledgeBase(path) as kb:
                found.append(kb.info())
        except (sqlite3.DatabaseError, ValueError):
            continue
    return found


@dataclass(frozen=True)
class SearchHit:
    """One retrieved passage with its source."""

    title: str
    heading: str
    text: str
    url: str
    score: float


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"\w+", text))


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


class KnowledgeBase:
    """Read and write one knowledge base file."""

    def __init__(self, path: Path, *, create: bool = False, language: str = "en") -> None:
        """Open ``path``; with ``create`` make it (for ``language``) if absent."""
        if not create and not path.exists():
            raise FileNotFoundError(f"no knowledge base named {path.stem!r}")
        self.path = path
        self._db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self._name_tokens: dict[str, list[str]] | None = None
        try:
            if create:
                self._create(language)
            else:
                self._db.execute("PRAGMA query_only = 1")
            if self.meta("schema") != SCHEMA_VERSION:
                raise ValueError(f"{path} is not a compatible knowledge base")
            self._db.execute("PRAGMA mmap_size = 268435456")
            self._trigram = self.meta("tokenizer") == "trigram"
        except BaseException:
            self._db.close()
            raise

    @classmethod
    def open(cls, name: str) -> KnowledgeBase:
        """Open an existing knowledge base by name, read-only."""
        return cls(kb_path(name))

    def _create(self, language: str) -> None:
        if self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
            return
        trigram = language.lower().startswith(_UNSPACED_LANGUAGES)
        tokenizer = "trigram" if trigram else "porter unicode61 remove_diacritics 2"
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(
            f"""
            BEGIN;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
            CREATE TABLE pages (
                id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
                url TEXT NOT NULL, revision TEXT NOT NULL, categories TEXT NOT NULL,
                first_chunk INTEGER NOT NULL, chunk_count INTEGER NOT NULL
            );
            CREATE TABLE names (
                name TEXT NOT NULL, page_id INTEGER NOT NULL, PRIMARY KEY (name, page_id)
            ) WITHOUT ROWID;
            CREATE INDEX names_page ON names (page_id);
            CREATE INDEX pages_chunk ON pages (first_chunk);
            CREATE VIRTUAL TABLE chunks USING fts5(
                title, aliases, heading, text, tokenize = '{tokenizer}'
            );
            INSERT INTO meta VALUES ('schema', '{SCHEMA_VERSION}');
            INSERT INTO meta VALUES ('tokenizer', '{tokenizer.split()[0]}');
            COMMIT;
            """
        )

    def __enter__(self) -> KnowledgeBase:
        """Return self."""
        return self

    def __exit__(
        self,
        _type: type[BaseException] | None,
        _value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        """Close the database."""
        self.close()

    def close(self) -> None:
        """Close the database."""
        self._db.close()

    # -- metadata -----------------------------------------------------------

    def meta(self, key: str) -> str:
        """Return a metadata value, or an empty string."""
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row else ""

    def set_meta(self, **values: str) -> None:
        """Store metadata values."""
        self._db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", values.items())

    def info(self) -> dict[str, Any]:
        """Summarise the knowledge base."""
        pages, chunks = self._db.execute(
            "SELECT count(*), coalesce(sum(chunk_count), 0) FROM pages"
        ).fetchone()
        return {
            "name": self.path.stem,
            "source": self.meta("source"),
            "site": self.meta("site"),
            "license": self.meta("license"),
            "license_url": self.meta("license_url"),
            "content_signals": self.meta("content_signals"),
            "updated": self.meta("updated"),
            "complete": self.meta("complete") == "1",
            "pages": pages,
            "passages": chunks,
            "size_mb": round(self.path.stat().st_size / 1e6, 1),
        }

    # -- writing ------------------------------------------------------------

    def revisions(self) -> dict[str, str]:
        """Return the stored revision of every page key."""
        return dict(self._db.execute("SELECT key, revision FROM pages"))

    def _remove(self, key: str) -> None:
        row = self._db.execute(
            "SELECT id, first_chunk, chunk_count FROM pages WHERE key = ?", (key,)
        ).fetchone()
        if row:
            self._db.execute(
                "DELETE FROM chunks WHERE rowid >= ? AND rowid < ?", (row[1], row[1] + row[2])
            )
            self._db.execute("DELETE FROM names WHERE page_id = ?", (row[0],))
            self._db.execute("DELETE FROM pages WHERE id = ?", (row[0],))

    def write(self, pages: list[StoredPage], delete: list[str] | None = None) -> None:
        """Insert or replace pages and delete keys, in one transaction."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            for key in delete or []:
                self._remove(key)
            next_id = self._db.execute(
                "SELECT coalesce(max(first_chunk + chunk_count), 1) FROM pages"
            ).fetchone()[0]
            for page in pages:
                self._remove(page.key)
                cursor = self._db.execute(
                    "INSERT INTO pages (key, title, url, revision, categories, first_chunk,"
                    " chunk_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        page.key,
                        page.title,
                        page.url,
                        page.revision,
                        json.dumps(page.categories, ensure_ascii=False),
                        next_id,
                        len(page.chunks),
                    ),
                )
                names = {_normalize(name) for name in [page.title, *page.aliases]} - {""}
                self._db.executemany(
                    "INSERT OR IGNORE INTO names VALUES (?, ?)",
                    [(name, cursor.lastrowid) for name in names],
                )
                aliases = " | ".join(page.aliases)
                self._db.executemany(
                    "INSERT INTO chunks (rowid, title, aliases, heading, text)"
                    " VALUES (?, ?, ?, ?, ?)",
                    [
                        (next_id + offset, page.title, aliases, chunk.heading, chunk.text)
                        for offset, chunk in enumerate(page.chunks)
                    ],
                )
                next_id += len(page.chunks)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def optimize(self) -> None:
        """Merge index segments so queries touch fewer pages."""
        self._db.execute("INSERT INTO chunks(chunks) VALUES ('optimize')")
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # -- reading ------------------------------------------------------------

    def _entities(self, words: list[str]) -> list[tuple[int, int, int, int]]:
        """Find pages named in the query: (page id, first chunk, count, words matched)."""
        spans: dict[str, int] = {}
        for size in range(min(6, len(words)), 0, -1):
            for start in range(len(words) - size + 1):
                span = words[start : start + size]
                if size == 1 and (span[0] in _STOPWORDS or len(span[0]) < 3):
                    continue
                spans.setdefault(" ".join(span), size)
        if not spans:
            return []
        marks = ",".join("?" * len(spans))
        rows = self._db.execute(
            "SELECT n.name, p.id, p.first_chunk, p.chunk_count FROM names n"  # nosec B608
            f" JOIN pages p ON p.id = n.page_id WHERE n.name IN ({marks})",
            list(spans),
        ).fetchall()
        rows.sort(key=lambda row: -spans[row[0]])
        return [(row[1], row[2], row[3], spans[row[0]]) for row in rows[:8]]

    def _correct(self, word: str) -> str:
        """Map a word the index has never seen to the closest word in a page name."""
        if len(word) < 4 or word.isdigit():
            return word
        if self._db.execute(
            "SELECT 1 FROM chunks WHERE chunks MATCH ? LIMIT 1", (_quote(word),)
        ).fetchone():
            return word
        if self._name_tokens is None:
            tokens: dict[str, list[str]] = {}
            seen = {
                t for (name,) in self._db.execute("SELECT name FROM names") for t in name.split()
            }
            for token in sorted(seen):
                tokens.setdefault(token[0], []).append(token)
            self._name_tokens = tokens
        pool = [t for t in self._name_tokens.get(word[0], []) if abs(len(t) - len(word)) <= 2]
        close = difflib.get_close_matches(word, pool, n=1, cutoff=0.75)
        return close[0] if close else word

    def _match(
        self, expression: str, limit: int, first: int | None = None, count: int = 0
    ) -> list[tuple[int, str, str, str, str, float]]:
        window = "" if first is None else "AND rowid >= ? AND rowid < ?"
        bounds = [] if first is None else [first, first + count]
        return self._db.execute(
            f"SELECT rowid, title, aliases, heading, text, bm25(chunks, {_WEIGHTS}) AS rank"  # nosec B608
            f" FROM chunks WHERE chunks MATCH ? {window} ORDER BY rank LIMIT ?",
            [expression, *bounds, limit],
        ).fetchall()

    def search(self, query: str, limit: int = 5, max_chars: int = 6000) -> list[SearchHit]:
        """Return the passages that best answer a question or keyword query."""
        if self._trigram:
            rows = self._search_unspaced(query)
            ranked = [(-row[5], row) for row in rows]
        else:
            ranked = self._search_words(query)
        hits: list[SearchHit] = []
        used = 0
        per_page: dict[str, int] = {}
        for score, (rowid, title, _aliases, heading, text, _rank) in ranked:
            if len(hits) >= max(1, limit):
                break
            if per_page.get(title, 0) >= 3 or (hits and used + len(text) > max_chars):
                continue
            row = self._db.execute(
                "SELECT url FROM pages WHERE first_chunk <= ? ORDER BY first_chunk DESC,"
                " chunk_count DESC LIMIT 1",
                (rowid,),
            ).fetchone()
            per_page[title] = per_page.get(title, 0) + 1
            text = text[:max_chars]
            used += len(text)
            hits.append(SearchHit(title, heading, text, row[0] if row else "", round(score, 3)))
        return hits

    def _search_words(
        self, query: str
    ) -> list[tuple[float, tuple[int, str, str, str, str, float]]]:
        words = _normalize(query).split()[:40]
        words = [word if word in _STOPWORDS else self._correct(word) for word in words]
        terms = list(dict.fromkeys(w for w in words if w not in _STOPWORDS)) or words
        if not terms:
            return []
        expression = " OR ".join(_quote(term) for term in terms)
        rows = {row[0]: row for row in self._match(expression, _CANDIDATES)}
        bonus: dict[int, float] = {}
        for _page, first, count, size in self._entities(words):
            for row in self._match(expression, 5, first, count):
                rows[row[0]] = row
                bonus[row[0]] = max(bonus.get(row[0], 0.0), 0.35 + 0.15 * size)
        if not rows:
            return []
        top = max(-row[5] for row in rows.values()) or 1.0
        ranked = []
        for rowid, row in rows.items():
            haystack = _normalize(" ".join(row[1:5]))
            covered = sum(term[: max(4, len(term) - 2)] in haystack for term in terms) / len(terms)
            penalty = 0.6 if row[3].casefold() in _LOW_VALUE_HEADINGS else 0.0
            ranked.append((-row[5] / top + covered + bonus.get(rowid, 0.0) - penalty, row))
        ranked.sort(key=lambda item: (-item[0], item[1][0]))
        return ranked

    def _search_unspaced(self, query: str) -> list[tuple[int, str, str, str, str, float]]:
        runs = re.findall(r"\w+", unicodedata.normalize("NFKC", query))
        grams = list(dict.fromkeys(run[i : i + 3] for run in runs for i in range(len(run) - 2)))[
            :60
        ]
        rows = self._match(" OR ".join(map(_quote, grams)), _CANDIDATES) if grams else []
        if rows or not runs:
            return rows
        # Two-character names are too short for the trigram index.
        needle = max(runs, key=len)
        return self._db.execute(
            "SELECT rowid, title, aliases, heading, text, -1.0 FROM chunks"
            " WHERE instr(title, ?) OR instr(aliases, ?) OR instr(text, ?)"
            " ORDER BY instr(title, ?) = 0, length(title) LIMIT ?",
            (needle, needle, needle, needle, _CANDIDATES),
        ).fetchall()

    def page(self, title: str) -> dict[str, Any] | None:
        """Return a whole page by title or alias."""
        row = self._db.execute(
            "SELECT p.title, p.url, p.categories, p.first_chunk, p.chunk_count FROM names n"
            " JOIN pages p ON p.id = n.page_id WHERE n.name = ?"
            " ORDER BY p.title = ? DESC, p.id LIMIT 1",
            (_normalize(title), title),
        ).fetchone()
        if row is None:
            return None
        sections = self._db.execute(
            "SELECT heading, text FROM chunks WHERE rowid >= ? AND rowid < ? ORDER BY rowid",
            (row[3], row[3] + row[4]),
        ).fetchall()
        return {
            "title": row[0],
            "url": row[1],
            "categories": json.loads(row[2]),
            "sections": [{"heading": heading, "text": text} for heading, text in sections],
        }

    def export(self) -> Iterator[dict[str, Any]]:
        """Yield every passage, for loading into a vector store or another system."""
        license_name = self.meta("license")
        cursor = self._db.execute(
            "SELECT p.title, p.url, p.categories, p.revision, c.heading, c.text, c.rowid"
            " FROM pages p JOIN chunks c"
            " ON c.rowid >= p.first_chunk AND c.rowid < p.first_chunk + p.chunk_count"
        )
        for title, url, categories, revision, heading, text, rowid in cursor:
            yield {
                "id": rowid,
                "title": title,
                "heading": heading,
                "text": text,
                "url": url,
                "categories": json.loads(categories),
                "revision": revision,
                "license": license_name,
            }


@dataclass(frozen=True)
class StoredPage:
    """A page ready to be written to a knowledge base."""

    key: str
    title: str
    url: str
    revision: str
    chunks: list[Section]
    aliases: list[str]
    categories: list[str]
