"""Local, search-ready knowledge bases built from game wikis.

Typical use::

    from webclone.kb import KnowledgeBase, build_kb

    result = await build_kb("Genshin Impact")
    with KnowledgeBase.open(result.name) as kb:
        hits = kb.search("which reaction does pyro and hydro cause")
"""

from webclone.kb.builder import BuildProgress, BuildResult, build_kb
from webclone.kb.catalog import GameEntry, WikiRef, find_games, load_catalog
from webclone.kb.store import KnowledgeBase, SearchHit, kb_dir, list_kbs

__all__ = [
    "BuildProgress",
    "BuildResult",
    "GameEntry",
    "KnowledgeBase",
    "SearchHit",
    "WikiRef",
    "build_kb",
    "find_games",
    "kb_dir",
    "list_kbs",
    "load_catalog",
]
