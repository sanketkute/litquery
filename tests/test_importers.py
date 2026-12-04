from __future__ import annotations

import hashlib

import pytest

from litquery.importers import (
    ImportFormatError,
    latex_to_text,
    load_file,
    parse_bibtex,
    parse_ris,
    read_text,
)

RIS_SAMPLE = """﻿TY  - JOUR
TI  - Digital twins for production
  planning and control
AU  - Smith, John
AU  - Doe, Jane
Y1  - 2020/05/01/
JF  - International Journal of Production Research
VL  - 58
IS  - 4
SP  - 1001
EP  - 1020
SN  - 0020-7543
N2  - An abstract that
continues on a second line.
KW  - digital twin; production planning
KW  - simulation
UR  - https://doi.org/10.1080/00207543.2020.1234567
AN  - WOS:000123
DB  - Web of Science
ER  -

TY  - CPAPER
T1  - A conference paper without ER
A1  - Brown, Bob
PY  - 2019
T2  - Proceedings of the Winter Simulation Conference
SP  - 10-20
DO  - https://doi.org/10.1109/WSC.2019.111
AB  - Main abstract.
N2  - Ignored second abstract.
TY  - CHAP
TI  - A chapter
AU  - Green, Gail
DA  - 2018///
BT  - Handbook of Things
SN  - 978-3-16-148410-0
ID  - 42
ER  -

TY  - BOOK
AU  - Nobody, Ned
PY  - 2001
ER  -

TY  - ELEC
TI  - A web page
ER  -
"""


def test_parse_ris_fields_and_fallbacks():
    records = parse_ris(RIS_SAMPLE, "wos-file")
    assert len(records) == 4  # the BOOK entry has no title and no DOI
    first, conf, chap, web = records

    assert first.source == "wos-file"
    assert first.title == "Digital twins for production planning and control"
    assert first.authors == ["Smith, John", "Doe, Jane"]
    assert first.year == 2020
    assert first.venue == "International Journal of Production Research"
    assert first.volume == "58" and first.issue == "4"
    assert first.pages == "1001-1020"
    assert first.issn == "0020-7543" and first.isbn is None
    assert first.abstract == "An abstract that continues on a second line."
    assert first.keywords == ["digital twin", "production planning", "simulation"]
    assert first.doi == "10.1080/00207543.2020.1234567"
    assert first.url == "https://doi.org/10.1080/00207543.2020.1234567"
    assert first.doc_type == "Article"
    assert first.extra == {"accession": "WOS:000123", "database": "Web of Science"}
    assert first.source_id == "doi:10.1080/00207543.2020.1234567"

    assert conf.title == "A conference paper without ER"
    assert conf.authors == ["Brown, Bob"]
    assert conf.year == 2019
    assert conf.pages == "10-20"
    assert conf.doi == "10.1109/wsc.2019.111"
    assert conf.abstract == "Main abstract."
    assert conf.doc_type == "Conference Paper"
    assert conf.venue == "Proceedings of the Winter Simulation Conference"

    assert chap.title == "A chapter"
    assert chap.year == 2018
    assert chap.venue == "Handbook of Things"
    assert chap.isbn == "978-3-16-148410-0" and chap.issn is None
    assert chap.doc_type == "Book Chapter"
    assert chap.extra == {"ris_id": "42"}
    assert chap.source_id.startswith("h:") and len(chap.source_id) == 18

    assert web.doc_type == "ELEC"


def test_ris_doi_from_other_fields_and_venue_priority():
    text = (
        "TY  - JOUR\nTI  - X\nJO  - Abbrev J\nJF  - Full Journal\n"
        "M3  - doi: 10.5555/ABC.1\nER  - \n"
    )
    record = parse_ris(text, "s")[0]
    assert record.doi == "10.5555/abc.1"
    assert record.venue == "Full Journal"
    assert record.url is None


def test_ris_title_fallback_for_books():
    record = parse_ris("TY  - BOOK\nBT  - Big Book\nPY  - 1999\nER  - \n", "s")[0]
    assert record.title == "Big Book"
    assert record.doc_type == "Book"


def test_ris_source_id_stable():
    a = parse_ris(RIS_SAMPLE, "x")
    b = parse_ris(RIS_SAMPLE, "x")
    assert [r.source_id for r in a] == [r.source_id for r in b]
    chap = a[2]
    expected = hashlib.sha1("a chapter|2018|green".encode()).hexdigest()[:16]
    assert chap.source_id == "h:" + expected


BIB_SAMPLE = r"""
@comment{This file was exported by hand.}
@preamble{"\newcommand{\noop}[1]{}"}
@string{wsc = "Proceedings of the Winter Simulation Conference"}
@string{ijpr = {International Journal of Production Research}}

@article{smith2020,
  title = {Digital {Twins} for {Production} {\&} Planning: {A} {{Nested}} Review},
  author = {M{\"u}ller, J{\"o}rg and Garc\'{\i}a, Jos\'e and {\O}stergaard, S{\o}ren and \v{S}koda, Petr},
  journal = ijpr,
  year = 2020,
  month = may,
  volume = "58",
  number = {4},
  pages = {1001--1020},
  doi = {10.1080/00207543.2020.1234567},
  keywords = {digital twin; production planning, simulation},
  abstract = "An abstract with ``quotes'' and a {braced} word and 50\% share~here.",
  issn = {0020-7543},
}

@inproceedings(brown2019,
  title = "A Conference Paper",
  author = "Brown, Bob",
  booktitle = wsc # " (WSC)",
  date = {2019-12-08},
  url = {https://doi.org/10.1109/WSC.2019.111}
)

@article{broken2018,
  title = {This entry {never closes properly,
  author = {Nobody},

@book{knuth1984,
  title = {The {\TeX}book},
  author = {Knuth, Donald E.},
  year = {1984},
  publisher = {Addison-Wesley},
  isbn = {0-201-13447-0},
  series = {Computers and Typesetting},
}

@misc{note1,
  author = {Nobody}
}

@phdthesis{stra\ss e2015,
  title = {Stra\ss e und Gr\"{u}n},
  author = {Stra{\ss}e, Hans},
  year = {2015},
  school = {TU},
}
"""


def test_parse_bibtex_entries():
    records = parse_bibtex(BIB_SAMPLE, "acm")
    titles = [r.title for r in records]
    assert titles == [
        "Digital Twins for Production & Planning: A Nested Review",
        "A Conference Paper",
        "The TeXbook",
        "Straße und Grün",
    ]
    art, conf, book, thesis = records

    assert art.source == "acm"
    assert art.authors == ["Müller, Jörg", "García, José", "Østergaard, Søren", "Škoda, Petr"]
    assert art.year == 2020
    assert art.venue == "International Journal of Production Research"
    assert art.volume == "58" and art.issue == "4"
    assert art.pages == "1001-1020"
    assert art.doi == "10.1080/00207543.2020.1234567"
    assert art.source_id == "doi:10.1080/00207543.2020.1234567"
    assert art.keywords == ["digital twin", "production planning", "simulation"]
    assert art.abstract == "An abstract with ``quotes'' and a braced word and 50% share here."
    assert art.issn == "0020-7543"
    assert art.doc_type == "Article"
    assert art.extra == {"bibtex_key": "smith2020"}

    assert conf.venue == "Proceedings of the Winter Simulation Conference (WSC)"
    assert conf.year == 2019
    assert conf.doi == "10.1109/wsc.2019.111"
    assert conf.url == "https://doi.org/10.1109/WSC.2019.111"
    assert conf.doc_type == "Conference Paper"

    assert book.venue == "Computers and Typesetting"
    assert book.isbn == "0-201-13447-0"
    assert book.publisher == "Addison-Wesley"
    assert book.doc_type == "Book"
    assert book.source_id.startswith("h:")

    assert thesis.authors == ["Straße, Hans"]
    assert thesis.doc_type == "Thesis"


def test_bibtex_other_type_capitalised():
    record = parse_bibtex("@online{k, title={Web}, year={2022}}", "s")[0]
    assert record.doc_type == "Online"
    assert record.year == 2022


@pytest.mark.parametrize(
    "latex, text",
    [
        (r"\"a", "ä"),
        (r"{\"a}", "ä"),
        (r"\"{a}", "ä"),
        (r"\'e", "é"),
        (r"\`e", "è"),
        (r"\^o", "ô"),
        (r"\~n", "ñ"),
        (r"\c{c}", "ç"),
        (r"\v{s}", "š"),
        (r"\ss", "ß"),
        (r"{\o}", "ø"),
        (r"\aa", "å"),
        (r"\ae", "æ"),
        (r"\l", "ł"),
        (r"\'{\i}", "í"),
        (r"\& \% \$ \# \_", "& % $ # _"),
        ("1--2", "1-2"),
        ("a~b", "a b"),
        ("{A}  {{B}}\n c", "A B c"),
    ],
)
def test_latex_to_text(latex, text):
    assert latex_to_text(latex) == text


def test_bibtex_source_id_stable_without_doi():
    a = parse_bibtex(BIB_SAMPLE, "s")
    b = parse_bibtex(BIB_SAMPLE, "other")
    assert [r.source_id for r in a] == [r.source_id for r in b]
    expected = hashlib.sha1("the texbook|1984|knuth".encode()).hexdigest()[:16]
    assert a[2].source_id == "h:" + expected


def test_same_doi_same_id_across_formats():
    ris = parse_ris("TY  - JOUR\nTI  - One\nDO  - 10.1000/ABC\nER  - \n", "s")[0]
    bib = parse_bibtex("@article{x, title={Other title}, doi={https://doi.org/10.1000/abc}}", "s")[0]
    assert ris.source_id == bib.source_id == "doi:10.1000/abc"


def test_load_file_detection(tmp_path):
    ris_path = tmp_path / "export.ris"
    ris_path.write_text(RIS_SAMPLE, encoding="utf-8")
    fmt, records = load_file(ris_path, "x")
    assert fmt == "ris" and len(records) == 4

    bib_path = tmp_path / "export.bib"
    bib_path.write_text(BIB_SAMPLE, encoding="utf-8")
    assert load_file(bib_path, "x")[0] == "bibtex"

    bibtex_path = tmp_path / "export.bibtex"
    bibtex_path.write_text(BIB_SAMPLE, encoding="utf-8")
    assert load_file(bibtex_path, "x")[0] == "bibtex"

    txt_ris = tmp_path / "ris.txt"
    txt_ris.write_text(RIS_SAMPLE, encoding="utf-8")
    assert load_file(txt_ris, "x")[0] == "ris"

    txt_bib = tmp_path / "bib.txt"
    txt_bib.write_text(BIB_SAMPLE, encoding="utf-8")
    assert load_file(txt_bib, "x")[0] == "bibtex"

    # An explicit format wins over the extension.
    assert load_file(txt_bib, "x", fmt="bibtex")[0] == "bibtex"


def test_load_file_unknown_format(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("just some notes\nnothing here\n", encoding="utf-8")
    with pytest.raises(ImportFormatError):
        load_file(path, "x")


def test_load_file_zero_records(tmp_path):
    path = tmp_path / "empty.ris"
    path.write_text("TY  - JOUR\nAU  - Nobody\nER  - \n", encoding="utf-8")
    with pytest.raises(ImportFormatError):
        load_file(path, "x")
    bib = tmp_path / "empty.bib"
    bib.write_text("% nothing\n", encoding="utf-8")
    with pytest.raises(ImportFormatError):
        load_file(bib, "x")


def test_read_text_cp1252_fallback(tmp_path):
    path = tmp_path / "legacy.ris"
    path.write_bytes("TY  - JOUR\nTI  - Café “quoted”\nER  - \n".encode("cp1252"))
    text = read_text(path)
    assert "Café “quoted”" in text
    fmt, records = load_file(path, "x")
    assert records[0].title == "Café “quoted”"


def test_read_text_utf8_bom(tmp_path):
    path = tmp_path / "bom.ris"
    path.write_bytes("TY  - JOUR\nTI  - Müller\nER  - \n".encode("utf-8-sig"))
    assert read_text(path).startswith("TY  - JOUR")


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_read_text_utf16_with_bom(tmp_path, encoding):
    text = "TY  - JOUR\r\nTI  - Müller über Größen\r\nER  - \r\n"
    bom = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}.get(encoding, b"")
    path = tmp_path / "unicode.ris"
    path.write_bytes(bom + text.encode(encoding))
    fmt, records = load_file(path, "x")
    assert fmt == "ris"
    assert records[0].title == "Müller über Größen"
