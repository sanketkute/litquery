"""Plain data shapes shared by every part of the tool."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Record:
    """One bibliographic record as returned by one source."""

    source: str
    source_id: str
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    abstract: str | None = None
    keywords: list[str] = field(default_factory=list)
    doc_type: str | None = None
    url: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    issn: str | None = None
    isbn: str | None = None
    cited_by: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Translation:
    """A search string in one database's own syntax, ready to send."""

    native: str
    params: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    approximate: bool = False


@dataclass
class Page:
    """One page of results from a source."""

    records: list[Record]
    total: int | None
    next_state: dict[str, Any] | None
    raw: Any = None
    warnings: list[str] = field(default_factory=list)
