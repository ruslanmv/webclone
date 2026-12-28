"""Turn wikitext or rendered wiki HTML into titled plain-text sections."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import mwparserfromhell
from bs4 import BeautifulSoup
from bs4.element import NavigableString, PageElement, Tag
from mwparserfromhell import nodes

MAX_CHUNK = 1200
_SMALL_SECTION = 200
_MAX_DEPTH = 40

_DROP_TAGS = {"ref", "gallery", "script", "style", "noinclude", "templatestyles", "math"}
_MEDIA = re.compile(r"^\s*:?(?:file|image|category|media)\s*:", re.I)
_INTERLANGUAGE = re.compile(r"^\s*[a-z]{2,3}(-[a-z]{2,8})?:(?! )", re.I)
_SKIP_SECTIONS = {
    "navigation",
    "references",
    "gallery",
    "external links",
    "change history",
    "notes and references",
}
_CATEGORY = re.compile(r"\[\[\s*category\s*:\s*([^\]|]+)", re.I)
_SKIP_TEMPLATES = re.compile(
    r"^(icon|clear|clr|stub|cite|ref|reflist|references|navbox|toc|main|about|for|see also|"
    r"quote needed|citation|.*navbox|.* nav|.* tabs|tabs)(\b|/|$)",
    re.I,
)
_LAST_ARG_TEMPLATES = re.compile(r"^(w|wp|wikipedia|color|colour|c|lang|link)$", re.I)
_SKIP_FACTS = re.compile(
    r"image|icon|gallery|caption|^file|^audio|width|height|^style|^class", re.I
)


@dataclass(frozen=True)
class Section:
    """One heading and its text."""

    heading: str
    text: str


@dataclass
class ParsedPage:
    """Plain-text form of a wiki page."""

    sections: list[Section] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)


def _tidy(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u200b", "")
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines())
    lines = (re.sub(r"^(?:- ){2,}", "- ", line) for line in lines)
    lines = (re.sub(r"^=+\s*(.*?)\s*=+$", r"\1", line) for line in lines)
    return "\n".join(line for line in lines if line.strip("|*#:;-–—•., "))


class _WikitextRenderer:
    """Flatten a parsed wikitext tree; infobox-like templates become facts."""

    def __init__(self) -> None:
        self.facts: list[str] = []

    def render(self, code: Any, depth: int = 0) -> str:
        if code is None or depth > _MAX_DEPTH:
            return ""
        return "".join(self._node(node, depth) for node in code.nodes)

    def _node(self, node: Any, depth: int) -> str:
        if isinstance(node, nodes.Text):
            return str(node.value)
        if isinstance(node, nodes.Wikilink):
            title = str(node.title)
            if _MEDIA.match(title) or (node.text is None and _INTERLANGUAGE.match(title)):
                return ""
            target = node.text if node.text is not None else node.title
            return self.render(target, depth + 1)
        if isinstance(node, nodes.ExternalLink):
            return self.render(node.title, depth + 1)
        if isinstance(node, nodes.HTMLEntity):
            try:
                return str(node.normalize())
            except (ValueError, OverflowError):
                return ""
        if isinstance(node, nodes.Template):
            return self._template(node, depth)
        if isinstance(node, nodes.Tag):
            return self._tag(node, depth)
        return ""  # comments, arguments, headings (split out earlier)

    def _tag(self, node: Any, depth: int) -> str:
        tag = str(node.tag).strip().lower()
        if tag in _DROP_TAGS:
            return ""
        if tag == "br":
            return " "
        if tag == "li":
            return "- " if node.wiki_markup else f"\n- {self.render(node.contents, depth + 1)}"
        inner = self.render(node.contents, depth + 1)
        if tag in {"td", "th"}:
            return re.sub(r"\s*\n\s*", " ", inner).strip() + " | "
        if tag in {"tr", "table", "p", "div"}:
            return f"\n{inner}\n"
        return inner

    def _template(self, node: Any, depth: int) -> str:
        name = str(node.name).strip()
        if name.startswith("#") or ":" in name or _SKIP_TEMPLATES.match(name):
            return ""
        named, positional = [], []
        for param in node.params:
            value = _tidy(self.render(param.value, depth + 1))
            if not value:
                continue
            if param.showkey:
                named.append((str(param.name).strip(), value))
            else:
                positional.append(value)
        if len(named) >= 3:
            facts = [
                f"{key.replace('_', ' ')}: {'; '.join(value.splitlines())}"
                for key, value in named
                if not _SKIP_FACTS.search(key)
            ]
            if depth == 0 and "infobox" in name.lower():
                self.facts.extend(facts)
                return ""
            return "\n" + "\n".join([*positional, *facts]) + "\n"
        if positional:
            if _LAST_ARG_TEMPLATES.match(name):
                return positional[-1]
            return " ".join(dict.fromkeys(positional))
        # {{Pyro}} reads as "Pyro" mid-sentence; block-level ones are dropped later.
        return f"\x00{name}\x00" if not node.params and len(name) <= 40 else ""


def _resolve_bare_templates(text: str) -> str:
    text = re.sub(r"(?m)^[ \t]*(?:\x00[^\x00\n]*\x00[ \t]*)+$", "", text)
    return text.replace("\x00", "")


def parse_wikitext(source: str) -> ParsedPage:
    """Convert raw wikitext into sections."""
    renderer = _WikitextRenderer()
    page = ParsedPage(categories=[c.strip() for c in _CATEGORY.findall(source)])
    heading = ""
    buffer: list[str] = []
    body: list[Section] = []

    def flush() -> None:
        text = _tidy(_resolve_bare_templates("".join(buffer)))
        if text and heading.casefold() not in _SKIP_SECTIONS:
            body.append(Section(heading, text))
        buffer.clear()

    for node in mwparserfromhell.parse(source).nodes:
        if isinstance(node, nodes.Heading):
            flush()
            heading = _tidy(renderer.render(node.title).replace("\x00", ""))
        else:
            buffer.append(renderer._node(node, 0))
    flush()
    facts = _tidy("\n".join(renderer.facts).replace("\x00", ""))
    if facts:
        page.sections.append(Section("Facts", facts))
    page.sections.extend(body)
    return page


_HTML_DROP = (
    "script, style, noscript, sup.reference, .mw-editsection, .toc, #toc, .navbox, .noprint, "
    ".mw-references-wrap, .references, .gallery, .printfooter, .catlinks, audio, video, "
    ".mw-empty-elt, .metadata"
)
_BLOCKS = {"p", "div", "ul", "ol", "dl", "table", "section", "aside", "blockquote", "figure", "pre"}


def _html_text(element: PageElement, depth: int = 0) -> str:
    if isinstance(element, NavigableString):
        return re.sub(r"\s+", " ", element) if type(element) is NavigableString else ""
    if not isinstance(element, Tag):
        return ""
    if depth > 150:
        return element.get_text(" ")
    if element.name == "br":
        return " "
    if element.name == "a" and element.img and not element.get_text(strip=True):
        # Item icons in tables carry the item's name only as a link title.
        return f" {element.get('title') or ''} "
    if element.name == "tr":
        cells = [
            re.sub(r"\s+", " ", _html_text(cell, depth + 1)).strip()
            for cell in element.find_all(["td", "th"], recursive=False)
        ]
        return "\n" + " | ".join(cell for cell in cells if cell) + "\n"
    if element.get("data-source") and element.select_one(".pi-data-label"):
        label = element.select_one(".pi-data-label")
        value = element.select_one(".pi-data-value")
        if label and value:
            return f"\n{label.get_text(' ', strip=True)}: {value.get_text(' ', strip=True)}\n"
    inner = "".join(_html_text(child, depth + 1) for child in element.children)
    if element.name == "li":
        return f"\n- {inner.strip()}\n"
    if element.name in _BLOCKS or element.name in {"dt", "dd"}:
        return f"\n{inner}\n"
    return inner


def parse_html(root: Tag) -> ParsedPage:
    """Convert a rendered ``.mw-parser-output`` element into sections."""
    for junk in root.select(_HTML_DROP):
        junk.decompose()
    # Mark headings so nested wrappers do not matter, then split on the marks.
    for title in root.find_all(["h2", "h3", "h4", "h5"]):
        label = title.get_text(" ", strip=True).replace("\x00", "")
        title.replace_with(NavigableString(f"\x00{label}\x00"))
    parts = _html_text(root).split("\x00")
    page = ParsedPage()
    for heading, raw in zip(["", *parts[1::2]], parts[0::2], strict=False):
        text = _tidy(raw)
        if text and heading.casefold() not in _SKIP_SECTIONS:
            page.sections.append(Section(heading, text))
    return page


def make_soup(html: bytes | str) -> BeautifulSoup:
    """Parse HTML with the project's standard parser."""
    return BeautifulSoup(html, "lxml")


def _split_long(text: str, limit: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for line in text.splitlines():
        while len(line) > limit:
            cut = max(line.rfind(". ", 0, limit) + 1, line.rfind("。", 0, limit) + 1)
            if cut < limit // 3:
                cut = line.rfind(" ", 0, limit)
            if cut < limit // 3:
                cut = limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(line[:cut].strip())
            line = line[cut:].strip()
        if current and len(current) + len(line) + 1 > limit:
            pieces.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        pieces.append(current)
    return pieces


def chunk_sections(sections: list[Section], limit: int = MAX_CHUNK) -> list[Section]:
    """Split long sections and fold tiny ones into their predecessor."""
    chunks: list[Section] = []
    for section in sections:
        previous = chunks[-1] if chunks else None
        if (
            previous
            and previous.heading != "Facts"
            and len(section.text) < _SMALL_SECTION
            and len(previous.text) + len(section.text) + len(section.heading) + 3 <= limit
        ):
            chunks[-1] = Section(
                previous.heading, f"{previous.text}\n{section.heading}: {section.text}"
            )
            continue
        chunks.extend(Section(section.heading, piece) for piece in _split_long(section.text, limit))
    return chunks
