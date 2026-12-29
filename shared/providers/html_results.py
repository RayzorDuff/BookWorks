#!/usr/bin/env python3
"""Shared rules for telling a genuine empty search result from a changed HTML layout."""
from __future__ import annotations

from html.parser import HTMLParser
import re

from .base import ProviderSchemaError


_HIDDEN_TAGS = {"script", "style", "template", "noscript", "title"}
_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr",
}
_NO_RESULTS = re.compile(
    r"\bno (?:matches|results|records|properties|accounts|parcels|documents)(?: were)? (?:found|returned)\b"
    r"|\bno matching (?:records|results|properties|parcels|accounts)\b"
    r"|(?<![\d,.])0 (?:records|results|matches) (?:found|returned)\b",
    flags=re.IGNORECASE,
)
_NONZERO_RESULTS = re.compile(
    r"(?<![\d,.])[1-9][\d,]* (?:records?|results?|matches|match) (?:found|returned)\b",
    flags=re.IGNORECASE,
)


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _VOID_TAGS:
            return
        values = dict(attrs)
        style = str(values.get("style") or "").replace(" ", "").casefold()
        if self._hidden or tag in _HIDDEN_TAGS or "hidden" in values or "display:none" in style:
            self._hidden.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._hidden:
            while self._hidden.pop() != tag:
                pass

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.extend(data.split())


def visible_text(html: str) -> str:
    """Return page text a reader would see, excluding scripts and hidden elements."""
    parser = _VisibleTextParser()
    parser.feed(html)
    return " ".join(parser.parts)


def says_no_results(text: str) -> bool:
    return bool(_NO_RESULTS.search(text))


def claims_results(text: str) -> bool:
    return bool(_NONZERO_RESULTS.search(text))


def has_data_table(tables: list[list[list[str]]]) -> bool:
    """True when a table looks like it carries records (two or more rows of three or more cells)."""
    return any(sum(1 for row in table if len(row) >= 3) >= 2 for table in tables)


def result_table_rows(
    tables: list[list[list[str]]],
    *,
    required: list[str],
    keys: list[str],
    html: str,
    label: str,
) -> list[dict[str, str]]:
    """Read rows from the results table whose header holds every ``required`` column.

    An empty list is returned only for a recognised table without data rows, or
    for a page that says it found nothing and has no unrecognised data table.
    """
    text = visible_text(html)
    rows: list[dict[str, str]] = []
    recognised = False
    unreadable = 0
    for table in tables:
        if not table:
            continue
        header = [cell.strip().casefold() for cell in table[0]]
        if not all(name in header for name in required):
            continue
        recognised = True
        indexes = {name: header.index(name) for name in required}
        for cells in table[1:]:
            if len(cells) == 1 and says_no_results(cells[0]):
                continue
            if len(cells) <= max(indexes.values()):
                unreadable += 1
                continue
            row = {name: cells[index].strip() for name, index in indexes.items()}
            if all(row[name] for name in keys):
                rows.append(row)
            else:
                unreadable += 1
    if rows:
        return rows
    if recognised:
        if unreadable:
            raise ProviderSchemaError(f"{label} results table has rows but none could be read")
        if claims_results(text):
            raise ProviderSchemaError(f"{label} reports results but the results table has no rows")
        return rows
    if has_data_table(tables):
        raise ProviderSchemaError(
            f"{label} results table is not recognised; expected columns: {', '.join(required)}"
        )
    if not says_no_results(text) or claims_results(text):
        raise ProviderSchemaError(f"{label} shows neither a recognised results table nor a no-results message")
    return rows
