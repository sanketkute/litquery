from __future__ import annotations

import csv
import io

import pytest

from litquery.exporters import (
    EXTENSIONS,
    FORMATS,
    kind_of,
    split_pages,
    to_bibtex,
    to_csv,
    to_ris,
    write_export,
)
from litquery.importers import parse_bibtex, parse_ris


def make_row(**overrides) -> dict:
    row = {
        "id": 12,
        "source": "scopus",
        "source_id": "2-s2.0-123",
        "doi": "10.1000/xyz.123",
        "title": "Simulation of\nmanufacturing   systems",
        "authors": ["Smith, John", "Müller, Anna"],
        "year": 2021,
        "venue": "Journal of Simulation",
        "abstract": "We study things.\nLine two.",
        "abstract_source": "scopus",
        "keywords": ["simulation", "manufacturing"],
        "doc_type": "Article",
        "url": "https://example.org/paper?a=1&b=2",
        "volume": "15",
        "issue": "3",
        "pages": "123-130",
        "publisher": "Taylor & Francis",
        "issn": "1747-7778",
        "isbn": None,
        "cited_by": 7,
        "found_in": ["scopus", "wos"],
        "record_ids": [12, 40],
    }
    row.update(overrides)
    return row


def test_formats_and_extensions():
    assert FORMATS == ("ris", "bibtex", "csv")
    assert EXTENSIONS == {"ris": ".ris", "bibtex": ".bib", "csv": ".csv"}


@pytest.mark.parametrize(
    "doc_type, expected",
    [
        ("Article", "journal"),
        ("Conference Paper", "conference"),
        ("Review", "journal"),
        ("Book Chapter", "chapter"),
        ("Conferences", "conference"),
        ("Journals", "journal"),
        ("Early Access", "journal"),
        ("Magazines", "journal"),
        ("Books", "book"),
        ("Standards", "standard"),
        ("article", "journal"),
        ("book-chapter", "chapter"),
        ("preprint", "preprint"),
        ("dissertation", "thesis"),
        ("JournalArticle", "journal"),
        ("JournalArticle, Review", "journal"),
        ("Conference", "conference"),
        ("BookSection", "chapter"),
        ("journal-article", "journal"),
        ("proceedings-article", "conference"),
        ("posted-content", "preprint"),
        ("Technical Report", "report"),
        ("incollection", "chapter"),
    ],
)
def test_kind_of(doc_type, expected):
    assert kind_of(doc_type, "Some venue") == expected


def test_kind_of_unknown_depends_on_venue():
    assert kind_of(None, "Some Journal") == "journal"
    assert kind_of("Whatever", "Some Journal") == "journal"
    assert kind_of(None, None) == "other"
    assert kind_of("", "") == "other"


@pytest.mark.parametrize(
    "pages, expected",
    [
        ("123-130", ("123", "130")),
        ("123–130", ("123", "130")),
        ("123 - 130", ("123", "130")),
        ("123--130", ("123", "130")),
        ("e0123", ("e0123", "")),
        (None, ("", "")),
        ("", ("", "")),
    ],
)
def test_split_pages(pages, expected):
    assert split_pages(pages) == expected


def test_ris_tags_and_format():
    text = to_ris([make_row()])
    lines = text.split("\n")
    assert lines[0] == "TY  - JOUR"
    assert "TI  - Simulation of manufacturing systems" in lines
    assert lines.count("AU  - Smith, John") == 1
    assert "AU  - Müller, Anna" in lines
    assert "PY  - 2021" in lines
    assert "T2  - Journal of Simulation" in lines
    assert not any(line.startswith(("JO  -", "JF  -")) for line in lines)
    assert "SP  - 123" in lines and "EP  - 130" in lines
    assert "SN  - 1747-7778" in lines
    assert "DO  - 10.1000/xyz.123" in lines
    assert "AB  - We study things. Line two." in lines
    assert "KW  - simulation" in lines and "KW  - manufacturing" in lines
    assert "DB  - scopus; wos" in lines
    assert "AN  - 2-s2.0-123" in lines
    assert "N1  - litquery record 12; found in: scopus, wos" in lines
    assert "ER  - " in lines
    # Every non-empty line is a tag line.
    for line in lines:
        if line:
            assert line[2:6] == "  - ", line
    assert text.endswith("ER  - \n\n")


def test_ris_skips_empty_and_types():
    row = make_row(doc_type="Conferences", issn=None, isbn="978-3-16-148410-0", abstract=None,
                   keywords=[], pages="42", found_in=[], volume="")
    lines = to_ris([row]).split("\n")
    assert lines[0] == "TY  - CPAPER"
    assert "SN  - 978-3-16-148410-0" in lines
    assert "SP  - 42" in lines
    assert not any(line.startswith(("EP", "AB", "KW", "VL")) for line in lines)
    assert "DB  - scopus" in lines
    minimal = to_ris([{"id": 1, "title": "Only a title"}])
    assert minimal.startswith("TY  - GEN\nTI  - Only a title\n")


@pytest.mark.parametrize(
    "doc_type, ty",
    [("Book Chapter", "CHAP"), ("Books", "BOOK"), ("dissertation", "THES"),
     ("Technical Report", "RPRT"), ("Standards", "STAND"), ("preprint", "GEN")],
)
def test_ris_type_codes(doc_type, ty):
    assert to_ris([make_row(doc_type=doc_type)]).startswith(f"TY  - {ty}\n")


def test_ris_file_crlf_utf8_no_bom(tmp_path):
    path = tmp_path / "out.ris"
    assert write_export([make_row(), make_row(id=13)], "ris", path) == 2
    data = path.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert "Müller".encode("utf-8") in data
    assert data.startswith(b"TY  - JOUR\r\n")


def test_write_export_unknown_format(tmp_path):
    with pytest.raises(ValueError):
        write_export([make_row()], "xml", tmp_path / "x.xml")


def test_bibtex_key_and_fields():
    text = to_bibtex([make_row()])
    assert text.startswith("@article{smith2021simulation,\n")
    assert "  author = {Smith, John and Müller, Anna}" in text
    assert "  journal = {Journal of Simulation}" in text
    assert "  pages = {123--130}" in text
    assert "  number = {3}" in text
    assert "  publisher = {Taylor \\& Francis}" in text
    assert "  keywords = {simulation, manufacturing}" in text
    assert "  note = {found in: scopus, wos}" in text
    # No escaping inside doi and url.
    assert "  doi = {10.1000/xyz.123}" in text
    assert "  url = {https://example.org/paper?a=1&b=2}" in text
    assert "\r" not in text


def test_bibtex_key_skips_stopwords_and_accents():
    row = make_row(authors=["José Ñúñez-García"], title="The art of 3D printing", year=2020)
    assert to_bibtex([row]).startswith("@article{nunezgarcia2020art,")


def test_bibtex_key_fallback_and_uniqueness():
    rows = [
        make_row(id=1),
        make_row(id=2),
        make_row(id=3),
        make_row(id=99, authors=[], title="", doi="10.1/a"),
    ]
    text = to_bibtex(rows)
    assert "@article{smith2021simulation," in text
    assert "@article{smith2021simulationa," in text
    assert "@article{smith2021simulationb," in text
    assert "{ref99," in text


def test_bibtex_escaping():
    row = make_row(
        title="Costs of 50% & $5 for #1 item_x {braces} back\\slash ~tilde ^hat",
        doi="10.1000/a_b%c",
        url="https://x.org/a_b#frag",
    )
    text = to_bibtex([row])
    assert "title = {Costs of 50\\% \\& \\$5 for \\#1 item\\_x braces backslash tilde hat}" in text
    assert "doi = {10.1000/a_b%c}" in text
    assert "url = {https://x.org/a_b#frag}" in text


def test_bibtex_entry_types():
    kinds = {
        "Conference Paper": ("inproceedings", "booktitle"),
        "Book Chapter": ("incollection", "booktitle"),
        "Books": ("book", None),
        "dissertation": ("phdthesis", None),
        "Technical Report": ("techreport", None),
        "preprint": ("misc", None),
    }
    for doc_type, (entry, venue_field) in kinds.items():
        text = to_bibtex([make_row(doc_type=doc_type)])
        assert text.startswith(f"@{entry}{{"), doc_type
        if venue_field:
            assert f"  {venue_field} = {{Journal of Simulation}}" in text
        assert "  journal = " not in text


def test_csv_header_lists_and_numbers():
    text = to_csv([make_row()])
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    assert header == [
        "id", "title", "authors", "year", "venue", "doi", "doc_type", "abstract", "keywords",
        "url", "volume", "issue", "pages", "publisher", "issn", "isbn", "cited_by", "found_in",
        "source", "source_id", "abstract_source", "record_ids",
    ]
    row = dict(zip(header, next(reader)))
    assert row["id"] == "12"
    assert row["year"] == "2021"
    assert row["cited_by"] == "7"
    assert row["authors"] == "Smith, John; Müller, Anna"
    assert row["keywords"] == "simulation; manufacturing"
    assert row["found_in"] == "scopus; wos"
    assert row["record_ids"] == "12; 40"
    assert row["isbn"] == ""


def test_csv_formula_guard():
    row = make_row(
        title="=HYPERLINK(\"http://evil\")",
        abstract="+1 plus",
        venue="-minus",
        publisher="@SUM(A1)",
        volume="\tTab",
        issue="\rcr",
        keywords=["=cmd"],
        year=2021,
    )
    reader = csv.DictReader(io.StringIO(to_csv([row]), newline=""))
    out = next(reader)
    assert out["title"] == "'=HYPERLINK(\"http://evil\")"
    assert out["abstract"] == "'+1 plus"
    assert out["venue"] == "'-minus"
    assert out["publisher"] == "'@SUM(A1)"
    assert out["volume"] == "'\tTab"
    assert out["issue"] == "'\rcr"
    assert out["keywords"] == "'=cmd"
    assert out["year"] == "2021"


def test_csv_file_has_bom(tmp_path):
    path = tmp_path / "out.csv"
    assert write_export([make_row()], "csv", path) == 1
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbfid,title,")
    assert "Müller".encode("utf-8") in data


def test_bibtex_file_utf8_lf(tmp_path):
    path = tmp_path / "out.bib"
    write_export([make_row()], "bibtex", path)
    data = path.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in data
    assert "Müller".encode("utf-8") in data


def _check_round_trip(record, row):
    assert record.title == "Simulation of manufacturing systems"
    assert record.authors == row["authors"]
    assert record.year == row["year"]
    assert record.doi == row["doi"]
    assert record.venue == row["venue"]
    assert record.pages == "123-130"
    assert record.abstract == "We study things. Line two."
    assert record.keywords == row["keywords"]
    assert record.volume == "15"
    assert record.issue == "3"


def test_round_trip_ris():
    row = make_row()
    records = parse_ris(to_ris([row, make_row(id=13, doi="10.1000/other")]), "file")
    assert len(records) == 2
    _check_round_trip(records[0], row)
    assert records[0].doc_type == "Article"
    assert records[0].issn == "1747-7778"
    assert records[0].publisher == "Taylor & Francis"
    assert records[0].extra["database"] == "scopus; wos"


def test_round_trip_bibtex():
    row = make_row()
    records = parse_bibtex(to_bibtex([row, make_row(id=13, doi="10.1000/other")]), "file")
    assert len(records) == 2
    _check_round_trip(records[0], row)
    assert records[0].publisher == "Taylor & Francis"
    assert records[0].url == row["url"]
    assert records[0].extra["bibtex_key"] == "smith2021simulation"
    assert records[1].extra["bibtex_key"] == "smith2021simulationa"


def test_round_trip_conference_bibtex_and_ris():
    row = make_row(doc_type="proceedings-article", venue="Proc. Winter Simulation Conference")
    rec_bib = parse_bibtex(to_bibtex([row]), "f")[0]
    rec_ris = parse_ris(to_ris([row]), "f")[0]
    for rec in (rec_bib, rec_ris):
        assert rec.doc_type == "Conference Paper"
        assert rec.venue == "Proc. Winter Simulation Conference"
