"""Write stored records as RIS, BibTeX or CSV for reference managers and screening tools."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any, Iterable

from .textnorm import author_key, strip_accents

FORMATS = ("ris", "bibtex", "csv")
EXTENSIONS = {"ris": ".ris", "bibtex": ".bib", "csv": ".csv"}

CSV_COLUMNS = (
    "id", "title", "authors", "year", "venue", "doi", "doc_type", "abstract", "keywords",
    "url", "volume", "issue", "pages", "publisher", "issn", "isbn", "cited_by", "found_in",
    "source", "source_id", "abstract_source", "record_ids",
)

_WS = re.compile(r"\s+")
_PAGE_SPLIT = re.compile(r"\s*(?:-+|–|—)\s*")
_STOPWORDS = {"a", "an", "the", "on", "of", "for", "and", "in", "to"}

RIS_TYPES = {
    "journal": "JOUR",
    "conference": "CPAPER",
    "chapter": "CHAP",
    "book": "BOOK",
    "thesis": "THES",
    "report": "RPRT",
    "standard": "STAND",
    "preprint": "GEN",
    "other": "GEN",
}

BIBTEX_TYPES = {
    "journal": "article",
    "conference": "inproceedings",
    "chapter": "incollection",
    "book": "book",
    "thesis": "phdthesis",
    "report": "techreport",
    "standard": "misc",
    "preprint": "misc",
    "other": "misc",
}


# ---------------------------------------------------------------- shared helpers

def _one_line(value: Any) -> str:
    """Value as a single line of text, or "" when empty."""
    if value is None:
        return ""
    return _WS.sub(" ", str(value)).strip()


def _as_list(value: Any) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def kind_of(doc_type: Any, venue: Any = None) -> str:
    """Sort a database's document type into one of a few broad kinds.

    Returns journal, conference, chapter, book, thesis, report, standard, preprint or other.
    """
    text = _one_line(doc_type).lower()
    if text:
        # Order matters: "book chapter" is a chapter, "proceedings-article" is a conference paper.
        if any(word in text for word in ("chapter", "booksection", "incollection", "inbook")):
            return "chapter"
        if any(word in text for word in ("conference", "proceeding", "inproceedings")):
            return "conference"
        if any(word in text for word in ("thesis", "dissertation")):
            return "thesis"
        if "standard" in text:
            return "standard"
        if "report" in text:
            return "report"
        if any(word in text for word in ("preprint", "posted-content", "posted content")):
            return "preprint"
        if "book" in text:
            return "book"
        if any(word in text for word in (
            "article", "journal", "review", "early access", "magazine", "letter", "editorial",
        )):
            return "journal"
    return "journal" if _one_line(venue) else "other"


def split_pages(pages: Any) -> tuple[str, str]:
    """Split "123-130" or "123–130" into start and end; a single value is the start."""
    text = _one_line(pages)
    if not text:
        return "", ""
    parts = [part for part in _PAGE_SPLIT.split(text, maxsplit=1) if part]
    if len(parts) == 2:
        return parts[0], parts[1]
    return text, ""


def _found_in(row: dict) -> list[str]:
    found = [str(item) for item in _as_list(row.get("found_in")) if item]
    if not found and row.get("source"):
        found = [str(row["source"])]
    return found


# ---------------------------------------------------------------- RIS

def to_ris(rows: Iterable[dict]) -> str:
    """RIS text with LF line endings (write_export turns them into CRLF)."""
    out: list[str] = []
    for row in rows:
        lines: list[str] = []

        def tag(name: str, value: Any) -> None:
            text = _one_line(value)
            if text:
                lines.append(f"{name}  - {text}")

        kind = kind_of(row.get("doc_type"), row.get("venue"))
        lines.append(f"TY  - {RIS_TYPES[kind]}")
        tag("TI", row.get("title"))
        for author in _as_list(row.get("authors")):
            tag("AU", author)
        tag("PY", row.get("year"))
        tag("T2", row.get("venue"))
        tag("VL", row.get("volume"))
        tag("IS", row.get("issue"))
        start, end = split_pages(row.get("pages"))
        tag("SP", start)
        tag("EP", end)
        tag("PB", row.get("publisher"))
        tag("SN", row.get("issn") or row.get("isbn"))
        tag("DO", row.get("doi"))
        tag("UR", row.get("url"))
        tag("AB", row.get("abstract"))
        for keyword in _as_list(row.get("keywords")):
            tag("KW", keyword)
        found = _found_in(row)
        tag("DB", "; ".join(found))
        tag("AN", row.get("source_id"))
        note = f"litquery record {row.get('id')}"
        if found:
            note += "; found in: " + ", ".join(found)
        tag("N1", note)
        lines.append("ER  - ")
        lines.append("")
        out.extend(lines)
    return "\n".join(out) + ("\n" if out else "")


# ---------------------------------------------------------------- BibTeX

def _bib_text(value: Any) -> str:
    """Escape a text value for BibTeX; braces, backslashes, ~ and ^ are dropped."""
    text = _one_line(value)
    text = text.replace("\\", "").replace("{", "").replace("}", "")
    text = text.replace("~", " ").replace("^", "")
    text = re.sub(r"([&%$#_])", r"\\\1", text)
    return _WS.sub(" ", text).strip()


def _bib_raw(value: Any) -> str:
    """DOI and URL go in unescaped; only braces are removed so the entry stays balanced."""
    return _one_line(value).replace("{", "").replace("}", "")


def _title_word(title: Any) -> str:
    words = re.split(r"[^a-z0-9]+", strip_accents(_one_line(title)).lower())
    for word in words:
        word = re.sub(r"[^a-z]", "", word)
        if word and word not in _STOPWORDS:
            return word
    return ""


def bibtex_key(row: dict) -> str:
    """Citation key like smith2021simulation, or ref<id> when nothing usable is there."""
    name = author_key(_as_list(row.get("authors")))
    year = row.get("year")
    word = _title_word(row.get("title"))
    key = f"{name}{year if year else ''}{word}"
    if not name and not word:
        key = f"ref{row.get('id')}"
    return key


def _unique_key(key: str, used: set[str]) -> str:
    if key not in used:
        used.add(key)
        return key
    suffix = 0
    while True:
        letters = ""
        n = suffix
        while True:
            letters = chr(ord("a") + n % 26) + letters
            n = n // 26 - 1
            if n < 0:
                break
        candidate = key + letters
        if candidate not in used:
            used.add(candidate)
            return candidate
        suffix += 1


def to_bibtex(rows: Iterable[dict]) -> str:
    entries: list[str] = []
    used: set[str] = set()
    for row in rows:
        kind = kind_of(row.get("doc_type"), row.get("venue"))
        entry_type = BIBTEX_TYPES[kind]
        key = _unique_key(bibtex_key(row), used)
        fields: list[tuple[str, str]] = []

        def add(name: str, value: str) -> None:
            if value:
                fields.append((name, value))

        add("title", _bib_text(row.get("title")))
        authors = [_bib_text(a) for a in _as_list(row.get("authors"))]
        add("author", " and ".join(a for a in authors if a))
        add("year", _bib_text(row.get("year")))
        venue = _bib_text(row.get("venue"))
        if entry_type == "article":
            add("journal", venue)
        elif entry_type in ("inproceedings", "incollection"):
            add("booktitle", venue)
        elif entry_type == "misc":
            add("howpublished", venue)
        add("volume", _bib_text(row.get("volume")))
        add("number", _bib_text(row.get("issue")))
        pages = _one_line(row.get("pages"))
        add("pages", _bib_text(_PAGE_SPLIT.sub("--", pages)) if pages else "")
        add("publisher", _bib_text(row.get("publisher")))
        add("doi", _bib_raw(row.get("doi")))
        add("url", _bib_raw(row.get("url")))
        add("issn", _bib_text(row.get("issn")))
        add("isbn", _bib_text(row.get("isbn")))
        add("abstract", _bib_text(row.get("abstract")))
        keywords = [_bib_text(k) for k in _as_list(row.get("keywords"))]
        add("keywords", ", ".join(k for k in keywords if k))
        found = _found_in(row)
        add("note", _bib_text("found in: " + ", ".join(found)) if found else "")

        body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields)
        entries.append(f"@{entry_type}{{{key},\n{body}\n}}\n" if body else f"@{entry_type}{{{key}\n}}\n")
    return "\n".join(entries)


# ---------------------------------------------------------------- CSV

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: Any) -> Any:
    """Plain numbers stay numbers; text that a spreadsheet would run as a formula gets a quote."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(item) for item in value if item is not None and item != "")
    text = str(value)
    if text.startswith(_FORMULA_START):
        text = "'" + text
    return text


def to_csv(rows: Iterable[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow([_csv_cell(row.get(column)) for column in CSV_COLUMNS])
    return buffer.getvalue()


# ---------------------------------------------------------------- files

def write_export(rows: list[dict], fmt: str, path: Path) -> int:
    """Write rows to path in the given format and return how many were written."""
    fmt = (fmt or "").lower()
    if fmt not in FORMATS:
        raise ValueError(f"Unknown export format {fmt!r}; use one of: {', '.join(FORMATS)}.")
    path = Path(path)
    if fmt == "ris":
        text = to_ris(rows).replace("\n", "\r\n")
        path.write_bytes(text.encode("utf-8"))
    elif fmt == "bibtex":
        path.write_bytes(to_bibtex(rows).encode("utf-8"))
    else:
        path.write_bytes(to_csv(rows).encode("utf-8-sig"))
    return len(rows)
