"""Find the wiki(s) that cover a game.

The catalog comes from Wikidata (CC0), which links video games to their Fandom,
wiki.gg and Gamepedia wikis. A copy ships with the package. A short hand-checked list
takes precedence for games whose best wiki Wikidata does not know.
"""

from __future__ import annotations

import csv
import difflib
import io
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import unquote

import aiohttp

from webclone.kb.http import WikiError, default_user_agent
from webclone.kb.store import kb_dir

SPARQL_URL = "https://query.wikidata.org/sparql"
BUNDLED_CATALOG = Path(__file__).with_name("games.json")
_KINDS = {"P4073": "fandom", "P11994": "wiki.gg", "P6867": "gamepedia", "P6262": "franchise"}
_RANK = {"curated": 0, "fandom": 1, "wiki.gg": 1, "gamepedia": 2, "franchise": 3}
_LANGUAGE_SUFFIX = re.compile(r"-(de|es|fr|it|ja|ko|pl|pt|ru|zh)$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}(-[a-z]{2,4})?$")

_QUERY = """
SELECT ?g ?p ?w (SAMPLE(?l) AS ?label) (GROUP_CONCAT(DISTINCT ?a; separator="|") AS ?aliases)
WHERE {
  VALUES ?p { wdt:P4073 wdt:P6262 wdt:P11994 wdt:P6867 }
  ?g wdt:P31/wdt:P279* wd:Q7889 ; ?p ?w ; rdfs:label ?l .
  FILTER(LANG(?l) IN ("en", "mul"))
  OPTIONAL { ?g skos:altLabel ?a . FILTER(LANG(?a) IN ("en", "mul")) }
} GROUP BY ?g ?p ?w
"""


@dataclass(frozen=True)
class WikiRef:
    """One wiki covering a game."""

    url: str
    kind: str
    language: str = "en"
    note: str = ""


@dataclass
class GameEntry:
    """A game and its known wikis, best first."""

    name: str
    aliases: list[str] = field(default_factory=list)
    wikis: list[WikiRef] = field(default_factory=list)


CURATED = [
    GameEntry(
        "Genshin Impact",
        ["Genshin"],
        [WikiRef("https://genshin-impact.fandom.com", "curated")],
    ),
    GameEntry(
        "World of Warcraft",
        ["WoW", "Warcraft"],
        [
            WikiRef("https://wowpedia.fandom.com", "curated", note="allows bulk API access"),
            WikiRef(
                "https://warcraft.wiki.gg",
                "curated",
                note="robots.txt disallows the API; built page by page, so choose categories",
            ),
        ],
    ),
    GameEntry(
        "Final Fantasy XIV",
        ["FFXIV", "FF14", "Final Fantasy 14"],
        [WikiRef("https://ffxiv.consolegameswiki.com", "curated")],
    ),
    GameEntry(
        "Guild Wars 2",
        ["GW2"],
        [
            WikiRef(
                "https://wiki.guildwars2.com",
                "curated",
                note="robots.txt disallows the API; built page by page, so choose categories",
            )
        ],
    ),
    GameEntry("Lost Ark", [], [WikiRef("https://lostark.fandom.com", "curated")]),
    GameEntry("New World", [], [WikiRef("https://newworld.fandom.com", "curated")]),
    GameEntry("Minecraft", [], [WikiRef("https://minecraft.wiki", "curated")]),
    GameEntry("Stardew Valley", [], [WikiRef("https://stardewvalleywiki.com", "curated")]),
]


def normalize_name(text: str) -> str:
    """Case-, accent- and punctuation-insensitive form of a name."""
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"\w+", text))


def _wiki_url(kind: str, wiki: str) -> tuple[str, str] | None:
    """Return (URL, language) for a Wikidata wiki identifier such as ``de.wowwiki``."""
    language, _, name = wiki.rpartition(".")
    if not re.fullmatch(r"[a-z0-9-]+", name) or (language and not _LANGUAGE.match(language)):
        return None
    if kind == "gamepedia":
        host = f"{name}{'-' + language if language else ''}.gamepedia.com"
        return f"https://{host}", language or "en"
    host = f"{name}.wiki.gg" if kind == "wiki.gg" else f"{name}.fandom.com"
    return f"https://{host}{'/' + language if language else ''}", language or "en"


def _name_match(wiki: str, names: list[str]) -> int:
    """Rate how well a wiki's identifier fits a game: 0 exact, 1 partial, 2 unrelated."""
    core = re.sub(r"[^a-z0-9]", "", wiki.rpartition(".")[2])
    core = re.sub(r"(wiki|pedia)$", "", core)
    compact = [normalize_name(name).replace(" ", "") for name in names]
    if core in compact:
        return 0
    return 1 if len(core) >= 4 and any(core in name for name in compact) else 2


def parse_catalog(csv_text: str) -> list[GameEntry]:
    """Build catalog entries from the Wikidata CSV result."""
    games: dict[str, GameEntry] = {}
    fits: dict[tuple[str, str], int] = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        kind = _KINDS.get(row["p"].rsplit("/", 1)[-1])
        if kind is None or not row["label"]:
            continue
        aliases = [alias for alias in row["aliases"].split("|") if alias]
        wiki = unquote(row["w"]).strip().lower()
        if kind == "franchise":
            wiki = wiki.partition(":")[0]
        elif kind == "gamepedia" and (suffix := _LANGUAGE_SUFFIX.search(wiki)):
            wiki = f"{suffix.group(1)}.{wiki[: suffix.start()]}"
        fit = _name_match(wiki, [row["label"], *aliases])
        if kind == "franchise" and fit == 2:
            continue
        resolved = _wiki_url(kind, wiki)
        if resolved is None:
            continue
        fits.setdefault((row["g"], resolved[0]), fit)
        game = games.setdefault(row["g"], GameEntry(row["label"], aliases))
        if all(ref.url != resolved[0] for ref in game.wikis):
            game.wikis.append(WikiRef(resolved[0], kind, resolved[1]))
    for item, game in games.items():
        game.wikis.sort(
            key=lambda ref, item=item: (  # type: ignore[misc]
                ref.language != "en",
                fits[item, ref.url],
                _RANK[ref.kind],
                ref.url,
            )
        )
    return sorted(games.values(), key=lambda game: game.name.casefold())


def _merge_curated(games: list[GameEntry]) -> list[GameEntry]:
    by_name = {normalize_name(game.name): game for game in games}
    for curated in CURATED:
        known = by_name.pop(normalize_name(curated.name), None)
        urls = {ref.url for ref in curated.wikis}
        extra = [ref for ref in known.wikis if ref.url not in urls] if known else []
        aliases = list(dict.fromkeys([*curated.aliases, *(known.aliases if known else [])]))
        merged = GameEntry(curated.name, aliases, [*curated.wikis, *extra])
        games = [merged, *(game for game in games if game is not known)]
    return games


def dump_catalog(games: list[GameEntry]) -> str:
    """Serialise entries, one game per line."""
    lines = [json.dumps(asdict(game), ensure_ascii=False) for game in games]
    return "[\n" + ",\n".join(lines) + "\n]\n"


def _read_cache(path: Path) -> list[GameEntry]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [
        GameEntry(item["name"], item["aliases"], [WikiRef(**ref) for ref in item["wikis"]])
        for item in raw
    ]


async def load_catalog(*, refresh: bool = False) -> list[GameEntry]:
    """Return the game catalog: the last refreshed copy, or the one shipped with WebClone.

    ``refresh`` downloads it from Wikidata, whose policy requires a contact in the
    user agent; set ``WEBCLONE_KB_USER_AGENT``.
    """
    path = kb_dir() / "games-catalog.json"
    if refresh:
        try:
            timeout = aiohttp.ClientTimeout(total=90)
            headers = {"User-Agent": default_user_agent(), "Accept": "text/csv"}
            async with (
                aiohttp.ClientSession(timeout=timeout, headers=headers) as session,
                session.post(SPARQL_URL, data={"query": _QUERY}) as response,
            ):
                if response.status == 403:
                    raise WikiError(
                        "Wikidata requires a contact in the user agent; set WEBCLONE_KB_USER_AGENT, "
                        "for example 'my-app/1.0 (https://example.com; me@example.com)'"
                    )
                response.raise_for_status()
                games = parse_catalog(await response.text())
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise WikiError(f"could not download the game catalog: {exc}") from exc
        if not games:
            raise WikiError("Wikidata returned no games")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(dump_catalog(games), encoding="utf-8")
        temporary.replace(path)
    return _merge_curated(_read_cache(path if path.exists() else BUNDLED_CATALOG))


def match_games(games: list[GameEntry], query: str, limit: int = 10) -> list[GameEntry]:
    """Rank catalog entries against a (possibly abbreviated or misspelled) name."""
    wanted = normalize_name(query)
    if not wanted:
        return []
    scored: list[tuple[float, int, GameEntry]] = []
    matcher = difflib.SequenceMatcher(b=wanted, autojunk=False)
    for game in games:
        name = normalize_name(game.name)
        aliases = [normalize_name(alias) for alias in game.aliases]
        if wanted == name:
            score = 4.0
        elif wanted in aliases:
            score = 3.0
        elif f" {wanted} " in f" {name} ":
            score = 2.0
        elif any(f" {wanted} " in f" {alias} " for alias in aliases):
            score = 1.5
        else:
            matcher.set_seq1(name)
            if matcher.real_quick_ratio() < 0.8 or matcher.quick_ratio() < 0.8:
                continue
            score = matcher.ratio()
            if score < 0.8:
                continue
        scored.append((-score, len(name), game))
    scored.sort(key=lambda item: item[:2])
    return [game for _, _, game in scored[:limit]]


async def find_games(query: str, limit: int = 10) -> list[GameEntry]:
    """Find games by name, abbreviation or approximate spelling."""
    return match_games(await load_catalog(), query, limit)
