"""robots.txt evaluation following RFC 9309.

``urllib.robotparser`` is not usable here: it keeps only the first
``User-agent: *`` group and ignores wildcards. Several large game wikis put a
CDN-managed ``*`` group before their own, so it reports disallowed API
endpoints as allowed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)
    signals: dict[str, str] = field(default_factory=dict)
    crawl_delay: float | None = None


def _pattern_matches(pattern: str, target: str) -> bool:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = ".*".join(re.escape(part) for part in re.split(r"\*+", body))
    return re.match(regex + ("$" if anchored else ""), target, re.DOTALL) is not None


class RobotsPolicy:
    """The rules of one robots.txt that apply to one user agent."""

    def __init__(self, text: str, user_agent: str) -> None:
        """Parse ``text`` and keep the groups that apply to ``user_agent``."""
        self.sitemaps: list[str] = []
        token = re.split(r"[/\s]", user_agent.strip().lower(), maxsplit=1)[0]
        groups = self._parse(text)
        # Every group naming the agent is merged; "*" applies only without one.
        chosen = [g for g in groups if token in g.agents] or [g for g in groups if "*" in g.agents]
        self._rules = [rule for group in chosen for rule in group.rules]
        self.content_signals: dict[str, str] = {}
        for group in chosen:
            self.content_signals.update(group.signals)
        delays = [g.crawl_delay for g in chosen if g.crawl_delay is not None]
        self.crawl_delay = max(delays, default=0.0)

    def _parse(self, text: str) -> list[_Group]:
        groups: list[_Group] = []
        in_header = False
        for raw in text.lstrip("\ufeff").splitlines():
            key, separator, value = raw.split("#", 1)[0].partition(":")
            if not separator:
                continue
            key, value = key.strip().lower(), value.strip()
            if key == "sitemap":
                self.sitemaps.append(value)
                continue
            if key == "user-agent":
                if not in_header:
                    groups.append(_Group())
                in_header = True
                groups[-1].agents.append(value.lower())
                continue
            if not groups:
                continue
            in_header = False
            if key in {"allow", "disallow"} and value:
                groups[-1].rules.append((key == "allow", value))
            elif key == "content-signal":
                for item in value.split(","):
                    name, _, setting = item.partition("=")
                    if setting:
                        groups[-1].signals[name.strip().lower()] = setting.strip().lower()
            elif key == "crawl-delay":
                try:
                    groups[-1].crawl_delay = float(value)
                except ValueError:
                    continue
        return groups

    def allows(self, url: str) -> bool:
        """Return True when ``url`` may be fetched (longest match, Allow wins ties)."""
        parts = urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best = (-1, True)
        for allowed, pattern in self._rules:
            if _pattern_matches(pattern, target):
                best = max(best, (len(pattern), allowed))
        return best[1]

    @property
    def forbids_ai_input(self) -> bool:
        """True when the site reserves its content against use as AI input (RAG)."""
        return self.content_signals.get("ai-input") == "no"
