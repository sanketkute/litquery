"""Read RIS and BibTeX files exported by hand from databases without an API."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from .models import Record
from .textnorm import author_key, clean_text, normalize_doi, normalize_title, year_of


class ImportFormatError(ValueError):
    """The file is not RIS or BibTeX, or holds no usable records."""


_WS = re.compile(r"\s+")
_ISSN = re.compile(r"\b\d{4}-\d{3}[\dXx]\b")
_RIS_TAG = re.compile(r"^([A-Z][A-Z0-9])  -(?: (.*))?$")
_RIS_SNIFF = re.compile(r"^\s*TY  -", re.MULTILINE)
_BIB_SNIFF = re.compile(r"^\s*@\s*[A-Za-z]+\s*[{(]", re.MULTILINE)


def read_text(path: Path) -> str:
    """File contents as text: UTF-8 (with or without BOM), UTF-16 with BOM, else Windows-1252."""
    data = Path(path).read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # some Windows programs save "Unicode" files this way
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _source_id(title: str, year: int | None, authors: list[str], doi: str | None) -> str:
    """Stable id, so importing the same file twice creates no duplicates."""
    if doi:
        return "doi:" + doi
    basis = f"{normalize_title(title)}|{year or ''}|{author_key(authors)}"
    return "h:" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


def _split_keywords(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        for part in re.split(r"[;\n]", value):
            part = _WS.sub(" ", part).strip()
            if part and part not in out:
                out.append(part)
    return out


def _issn_or_isbn(value: str | None) -> tuple[str | None, str | None]:
    if not value:
        return None, None
    match = _ISSN.search(value)
    if match:
        return match.group(0).upper(), None
    return None, value


# ---------------------------------------------------------------- RIS

RIS_DOC_TYPES = {
    "JOUR": "Article", "EJOUR": "Article", "MGZN": "Article", "NEWS": "Article", "ABST": "Article",
    "CONF": "Conference Paper", "CPAPER": "Conference Paper",
    "CHAP": "Book Chapter", "ECHAP": "Book Chapter",
    "BOOK": "Book", "EBOOK": "Book", "EDBOOK": "Book",
    "THES": "Thesis",
    "RPRT": "Report",
    "STAND": "Standard",
}


def _ris_entries(text: str) -> list[dict[str, list[str]]]:
    """Group RIS lines into one dict of tag -> values per record."""
    entries: list[dict[str, list[str]]] = []
    current: dict[str, list[str]] | None = None
    last_tag: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.lstrip("\ufeff \t").rstrip()
        match = _RIS_TAG.match(line)
        if not match:
            # A plain line continues the previous field.
            if current is not None and last_tag and line:
                values = current[last_tag]
                values[-1] = (values[-1] + "\n" + line).strip() if values[-1] else line
            continue
        tag, value = match.group(1), (match.group(2) or "").strip()
        if tag == "ER":
            if current is not None:
                entries.append(current)
            current, last_tag = None, None
            continue
        if tag == "TY":
            if current is not None:
                entries.append(current)
            current = {}
        if current is None:
            current = {}
        current.setdefault(tag, []).append(value)
        last_tag = tag
    if current is not None:
        entries.append(current)
    return entries


def _ris_record(fields: dict[str, list[str]], source: str) -> Record | None:
    def first(*tags: str) -> str | None:
        for tag in tags:
            for value in fields.get(tag, []):
                text = clean_text(value)
                if text:
                    return text
        return None

    def every(*tags: str) -> list[str]:
        out: list[str] = []
        for tag in tags:
            out.extend(fields.get(tag, []))
        return out

    title = first("TI", "T1") or first("CT", "BT") or ""
    doi = normalize_doi(first("DO"))
    if not doi:
        for value in every("UR", "M3", "L3", "N1", "L2"):
            doi = normalize_doi(value)
            if doi:
                break
    if not title and not doi:
        return None

    authors = [a for a in (clean_text(v) for v in every("AU", "A1")) if a]
    year = None
    for value in every("PY", "Y1", "DA"):
        year = year_of(value)
        if year:
            break

    start, end = first("SP"), first("EP")
    pages = None
    if start and end and not re.search(r"[-\u2013]", start):
        pages = f"{start}-{end}"
    elif start:
        pages = start
    elif end:
        pages = end

    issn, isbn = _issn_or_isbn(first("SN"))
    ty = (first("TY") or "").upper()
    extra: dict[str, str] = {}
    for tag, key in (("AN", "accession"), ("ID", "ris_id"), ("DB", "database")):
        value = first(tag)
        if value:
            extra[key] = value

    return Record(
        source=source,
        source_id=_source_id(title, year, authors, doi),
        title=title,
        authors=authors,
        year=year,
        venue=first("T2", "JF", "JO", "BT", "J2", "T3"),
        doi=doi,
        abstract=first("AB") or first("N2"),
        keywords=_split_keywords(every("KW")),
        doc_type=RIS_DOC_TYPES.get(ty, ty or None),
        url=first("UR"),
        volume=first("VL"),
        issue=first("IS"),
        pages=pages,
        publisher=first("PB"),
        issn=issn,
        isbn=isbn,
        extra=extra,
    )


def parse_ris(text: str, source: str) -> list[Record]:
    records = []
    for fields in _ris_entries(text):
        record = _ris_record(fields, source)
        if record is not None:
            records.append(record)
    return records


# ---------------------------------------------------------------- BibTeX

MONTHS = {
    "jan": "January", "feb": "February", "mar": "March", "apr": "April", "may": "May",
    "jun": "June", "jul": "July", "aug": "August", "sep": "September", "oct": "October",
    "nov": "November", "dec": "December",
}

# Combining marks for LaTeX accent commands.
_ACCENTS = {
    '"': "\u0308", "'": "\u0301", "`": "\u0300", "^": "\u0302", "~": "\u0303",
    "=": "\u0304", ".": "\u0307", "u": "\u0306", "v": "\u030c", "H": "\u030b",
    "c": "\u0327", "k": "\u0328", "r": "\u030a",
}
# Letter commands without arguments.
_LETTERS = {
    "ss": "ß", "o": "ø", "O": "Ø", "aa": "å", "AA": "Å", "ae": "æ", "AE": "Æ",
    "oe": "œ", "OE": "Œ", "l": "ł", "L": "Ł", "i": "ı", "j": "ȷ",
}

_ACCENT_CMD = re.compile(
    r"\\([\"'`^~=.])\s*(?:\{\s*(\\?[A-Za-z])\s*\}|(\\?[A-Za-z]))"
    r"|\\([uvHckr])(?:\s*\{\s*(\\?[A-Za-z])\s*\}|\s+(\\?[A-Za-z]))"
)
_LETTER_CMD = re.compile(r"\\(ss|aa|AA|ae|AE|oe|OE|o|O|l|L|i|j)(?![A-Za-z])\s*(?:\{\})?")


def _accent(match: re.Match) -> str:
    accent = match.group(1) or match.group(4)
    base = match.group(2) or match.group(3) or match.group(5) or match.group(6) or ""
    if base in ("\\i", "\\j"):
        base = base[1]
    base = base.lstrip("\\")
    return unicodedata.normalize("NFC", base + _ACCENTS[accent])


def latex_to_text(value: str) -> str:
    """Turn common LaTeX markup into plain Unicode text."""
    text = _ACCENT_CMD.sub(_accent, value)
    text = _LETTER_CMD.sub(lambda m: _LETTERS[m.group(1)], text)
    text = re.sub(r"\\([&%$#_{}])", r"\1", text)
    text = text.replace("---", "\u2014").replace("--", "-")
    text = re.sub(r"(?<!\\)~", " ", text)
    text = re.sub(r"\\(LaTeX|TeX)(?![A-Za-z])", r"\1", text)
    # Drop remaining commands such as \emph or \textit but keep their argument.
    text = re.sub(r"\\[A-Za-z]+\s*", "", text)
    text = text.replace("\\", "")
    text = text.replace("{", "").replace("}", "")
    return _WS.sub(" ", text).strip()


class _BibParser:
    """Small tolerant BibTeX reader: walks the text one character at a time."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.macros: dict[str, str] = dict(MONTHS)

    def skip_ws(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def read_name(self) -> str:
        start = self.pos
        while self.pos < len(self.text) and (
            self.text[self.pos].isalnum() or self.text[self.pos] in "_-:.+/'"
        ):
            self.pos += 1
        return self.text[start:self.pos]

    def read_braced(self) -> str:
        """Read {...} with nested braces; the outer braces are not returned."""
        assert self.peek() == "{"
        depth = 0
        start = self.pos + 1
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    self.pos += 1
                    return self.text[start:self.pos - 1]
            elif ch == "@" and self.text[self.pos - 1] == "\n":
                # A new entry starts inside an unclosed value: give up on this one.
                raise ValueError("unbalanced braces")
            self.pos += 1
        raise ValueError("unbalanced braces")

    def read_quoted(self) -> str:
        assert self.peek() == '"'
        self.pos += 1
        start = self.pos
        depth = 0
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch == '"' and depth <= 0:
                self.pos += 1
                return self.text[start:self.pos - 1]
            elif ch == "\n" and self.text.startswith("@", self.pos + 1):
                raise ValueError("unterminated quote")
            self.pos += 1
        raise ValueError("unterminated quote")

    def read_value(self) -> str:
        """A value: pieces in braces, quotes, numbers or macro names joined by #."""
        parts: list[str] = []
        while True:
            self.skip_ws()
            ch = self.peek()
            if ch == "{":
                parts.append(self.read_braced())
            elif ch == '"':
                parts.append(self.read_quoted())
            else:
                name = self.read_name()
                if not name:
                    raise ValueError("missing value")
                if name.isdigit():
                    parts.append(name)
                else:
                    parts.append(self.macros.get(name.lower(), name))
            self.skip_ws()
            if self.peek() == "#":
                self.pos += 1
                continue
            return "".join(parts)

    def read_fields(self, close: str) -> dict[str, str]:
        fields: dict[str, str] = {}
        while True:
            self.skip_ws()
            ch = self.peek()
            if ch == close:
                self.pos += 1
                return fields
            if ch == ",":
                self.pos += 1
                continue
            if not ch:
                raise ValueError("unexpected end of file")
            name = self.read_name().lower()
            if not name:
                raise ValueError(f"unexpected character {ch!r}")
            self.skip_ws()
            if self.peek() != "=":
                raise ValueError("expected '='")
            self.pos += 1
            fields[name] = self.read_value()

    def entries(self) -> list[tuple[str, str, dict[str, str]]]:
        out: list[tuple[str, str, dict[str, str]]] = []
        while True:
            at = self.text.find("@", self.pos)
            if at < 0:
                return out
            self.pos = at + 1
            self.skip_ws()
            entry_type = self.read_name().lower()
            self.skip_ws()
            opener = self.peek()
            if not entry_type or opener not in "{(" or not opener:
                continue
            close = "}" if opener == "{" else ")"
            body_start = self.pos
            self.pos += 1
            try:
                if entry_type == "comment":
                    self.pos = body_start
                    if opener == "{":
                        self.read_braced()
                    continue
                if entry_type == "preamble":
                    self.skip_ws()
                    self.read_value()
                    self.skip_ws()
                    if self.peek() == close:
                        self.pos += 1
                    continue
                if entry_type == "string":
                    for name, value in self.read_fields(close).items():
                        self.macros[name] = value
                    continue
                self.skip_ws()
                key_start = self.pos
                while self.pos < len(self.text) and self.text[self.pos] not in ",\n" + close:
                    self.pos += 1
                key = self.text[key_start:self.pos].strip()
                if self.peek() == close:
                    self.pos += 1
                    out.append((entry_type, key, {}))
                    continue
                fields = self.read_fields(close)
                out.append((entry_type, key, fields))
            except ValueError:
                # Garbled entry: skip it and look for the next one after its start.
                self.pos = body_start + 1


BIBTEX_DOC_TYPES = {
    "article": "Article",
    "inproceedings": "Conference Paper", "conference": "Conference Paper", "proceedings": "Conference Paper",
    "incollection": "Book Chapter", "inbook": "Book Chapter",
    "book": "Book",
    "phdthesis": "Thesis", "mastersthesis": "Thesis", "thesis": "Thesis",
    "techreport": "Report", "report": "Report",
}


def _bib_record(entry_type: str, key: str, raw: dict[str, str], source: str) -> Record | None:
    fields = {name: latex_to_text(value) for name, value in raw.items()}

    def get(*names: str) -> str | None:
        for name in names:
            value = clean_text(fields.get(name))
            if value:
                return value
        return None

    title = get("title") or ""
    doi = normalize_doi(get("doi"))
    url = get("url")
    if not doi and url and "doi.org/" in url.lower():
        doi = normalize_doi(url)
    if not title and not doi:
        return None

    authors = [
        name for name in (a.strip() for a in re.split(r"\s+and\s+", get("author") or "")) if name
    ]
    year = year_of(get("year")) or year_of(get("date"))
    keywords = [k for k in (part.strip() for part in re.split(r"[,;]", get("keywords") or "")) if k]
    issn, _ = _issn_or_isbn(get("issn"))
    extra = {"bibtex_key": key} if key else {}

    return Record(
        source=source,
        source_id=_source_id(title, year, authors, doi),
        title=title,
        authors=authors,
        year=year,
        venue=get("journal", "journaltitle", "booktitle", "series"),
        doi=doi,
        abstract=get("abstract"),
        keywords=keywords,
        doc_type=BIBTEX_DOC_TYPES.get(entry_type, entry_type.capitalize()),
        url=url,
        volume=get("volume"),
        issue=get("number"),
        pages=get("pages"),
        publisher=get("publisher"),
        issn=issn or get("issn"),
        isbn=get("isbn"),
        extra=extra,
    )


def parse_bibtex(text: str, source: str) -> list[Record]:
    records = []
    for entry_type, key, fields in _BibParser(text).entries():
        record = _bib_record(entry_type, key, fields, source)
        if record is not None:
            records.append(record)
    return records


# ---------------------------------------------------------------- files

def _detect_format(path: Path, text: str) -> str:
    suffix = path.suffix.lower()
    if suffix == ".ris":
        return "ris"
    if suffix in (".bib", ".bibtex"):
        return "bibtex"
    if _RIS_SNIFF.search(text):
        return "ris"
    if _BIB_SNIFF.search(text):
        return "bibtex"
    raise ImportFormatError(
        f"Could not tell whether {path.name} is RIS or BibTeX. "
        "Save it as .ris or .bib, or name the format explicitly."
    )


def load_file(path: Path, source: str, fmt: str | None = None) -> tuple[str, list[Record]]:
    """Read a RIS or BibTeX file and return (format name, records)."""
    path = Path(path)
    text = read_text(path)
    if fmt is None:
        fmt = _detect_format(path, text)
    fmt = fmt.lower()
    if fmt == "ris":
        records = parse_ris(text, source)
    elif fmt == "bibtex":
        records = parse_bibtex(text, source)
    else:
        raise ImportFormatError(f"Unknown import format {fmt!r}; use 'ris' or 'bibtex'.")
    if not records:
        raise ImportFormatError(f"No records with a title or DOI found in {path.name}.")
    return fmt, records
