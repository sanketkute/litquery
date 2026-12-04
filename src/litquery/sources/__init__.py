"""The services this tool can talk to."""

from __future__ import annotations

from ..http import Http
from ..keys import KeyStore
from .base import FIELD_LABELS, FIELDS, Source, TranslationError
from .core import Core
from .crossref import Crossref
from .ieee import Ieee
from .openalex import OpenAlex
from .scopus import Scopus
from .semanticscholar import SemanticScholar
from .wos import Wos

# Shown in this order: main databases first.
SOURCE_CLASSES = [Scopus, Wos, Ieee, SemanticScholar, OpenAlex, Core, Crossref]
MAIN_SOURCES = [cls.name for cls in SOURCE_CLASSES if cls.role == "main"]
SEARCHABLE = [cls.name for cls in SOURCE_CLASSES if cls.searchable]


def build_sources(http: Http, keys: KeyStore) -> dict[str, Source]:
    return {cls.name: cls(http, keys) for cls in SOURCE_CLASSES}


__all__ = [
    "FIELDS",
    "FIELD_LABELS",
    "MAIN_SOURCES",
    "SEARCHABLE",
    "SOURCE_CLASSES",
    "Source",
    "TranslationError",
    "build_sources",
]
