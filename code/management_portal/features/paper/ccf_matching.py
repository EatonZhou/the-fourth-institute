"""DBLP registration candidates, computed against a single Paper index snapshot."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
import re


_TITLE_SEPARATORS = re.compile(r"\W+")
_DOI = re.compile(r"doi\.org/(.+)$", re.I)
_MIN_CONTAINED = 40
_ANCHOR = 24


def _tokens(paper: dict):
    identifiers = paper.get("identifiers")
    values = [paper.get(key) for key in ("id", "slug", "title", "pdf_path", "analysis_path")]
    if isinstance(identifiers, dict):
        values.extend(identifiers.values())
    for value in values:
        token = str(value or "").strip()
        if token:
            yield token.casefold()
            if match := _DOI.search(token):
                yield match[1].strip().casefold()


def registration_candidates(entries: list[dict], papers: Iterable[dict]) -> list[list[str]]:
    """Rank candidates before authorization, retaining alternatives for hidden matches."""
    keys = [
        (tuple(str(item.get(field) or "").casefold() for field in ("doi", "dblp_key", "dblp_url")),
         _TITLE_SEPARATORS.sub("", str(item.get("title") or "").casefold()))
        for item in entries
    ]
    tokens = {token: set() for fields, _ in keys for token in fields if token}
    titles = {title: [] for _, title in keys if title}
    need_fuzzy = any(len(title) >= _MIN_CONTAINED for title in titles)
    anchors = defaultdict(list)
    for paper in papers:
        folded = str(paper.get("title") or "").casefold()
        # Ordinary Paper discovery orders equal-scoring records by folded title and ID.
        rank = (folded.strip(), paper["id"])
        if tokens:
            for token in _tokens(paper):
                if token in tokens:
                    tokens[token].add(rank)
        if titles:
            title = _TITLE_SEPARATORS.sub("", folded)
            if title in titles:
                titles[title].append(rank)
            if need_fuzzy and len(title) >= _MIN_CONTAINED:
                # A 75%-length substring of a title with length L covers its middle
                # 2*ceil(.75L)-L characters. For shorter length >= 40 the overlap
                # is at least 27. In either containment direction one centered
                # 24-character anchor per local title suffices.
                start = (len(title) - _ANCHOR) // 2
                anchors[title[start:start + _ANCHOR]].append((title, rank))

    def candidates(fields, title):
        for token in fields:
            yield from sorted(tokens.get(token, ()))
        yield from sorted(titles.get(title, ()))
        if len(title) < _MIN_CONTAINED:
            return
        partial = set()
        for gram in {title[i:i + _ANCHOR] for i in range(len(title) - _ANCHOR + 1)}:
            for other, rank in anchors.get(gram, ()):
                shorter, longer = sorted((len(title), len(other)))
                if shorter * 4 >= longer * 3 and (title in other or other in title):
                    partial.add(rank)
        yield from sorted(partial)

    return [list(dict.fromkeys(rid for _, rid in candidates(*key))) for key in keys]
