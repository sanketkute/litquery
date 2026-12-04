"""The review's record store: one SQLite file per review folder.

Tables
    runs         every search run, import and citation chase (the search log)
    probes       hit counts asked for while tuning a search string
    records      one row per record per source
    run_records  which run returned which record
    dup_links    why two records were merged, or flagged as possible duplicates
    citations    which seed paper led to which record when chasing citations
    lookups      which DOIs were already asked for an abstract, and where
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .config import DB_NAME, EXPORT_DIR, RAW_DIR, ReviewError
from .models import Record
from .query import And, AndNot, Node, Phrase, QueryError, Renderer, Term, leaves, parse
from .textnorm import author_key, clean_abstract, clean_text, normalize_doi, normalize_title, shorten

SCHEMA_VERSION = 1

# Which source's record leads a group of duplicates. Imports rank after these.
SOURCE_PRIORITY = ["scopus", "wos", "ieee", "openalex", "semanticscholar", "core", "crossref"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    label TEXT,
    query TEXT,
    native_query TEXT,
    params TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    total_reported INTEGER,
    retrieved INTEGER NOT NULL DEFAULT 0,
    new_records INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    cursor TEXT,
    warnings TEXT,
    error TEXT,
    tool_version TEXT
);
CREATE TABLE IF NOT EXISTS probes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    source TEXT NOT NULL,
    query TEXT,
    native_query TEXT,
    params TEXT,
    total INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    doi TEXT,
    title TEXT,
    title_norm TEXT,
    authors TEXT,
    author_key TEXT,
    year INTEGER,
    venue TEXT,
    abstract TEXT,
    abstract_source TEXT,
    keywords TEXT,
    doc_type TEXT,
    url TEXT,
    volume TEXT,
    issue TEXT,
    pages TEXT,
    publisher TEXT,
    issn TEXT,
    isbn TEXT,
    cited_by INTEGER,
    extra TEXT,
    first_run INTEGER REFERENCES runs(id),
    cluster_id INTEGER,
    is_primary INTEGER NOT NULL DEFAULT 1,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS records_doi ON records(doi);
CREATE INDEX IF NOT EXISTS records_title ON records(title_norm);
CREATE INDEX IF NOT EXISTS records_cluster ON records(cluster_id);
CREATE TABLE IF NOT EXISTS run_records (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    record_id INTEGER NOT NULL REFERENCES records(id),
    rank INTEGER,
    PRIMARY KEY (run_id, record_id)
);
CREATE TABLE IF NOT EXISTS dup_links (
    a INTEGER NOT NULL,
    b INTEGER NOT NULL,
    rule TEXT NOT NULL,
    score REAL,
    status TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (a, b)
);
CREATE TABLE IF NOT EXISTS citations (
    seed_id INTEGER NOT NULL,
    record_id INTEGER NOT NULL,
    direction TEXT NOT NULL,
    run_id INTEGER,
    PRIMARY KEY (seed_id, record_id, direction)
);
CREATE TABLE IF NOT EXISTS lookups (
    doi TEXT NOT NULL,
    provider TEXT NOT NULL,
    at TEXT NOT NULL,
    found INTEGER NOT NULL,
    PRIMARY KEY (doi, provider)
);
"""

_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    title, abstract, keywords,
    content='records', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS records_ai AFTER INSERT ON records BEGIN
    INSERT INTO records_fts(rowid, title, abstract, keywords)
    VALUES (new.id, new.title, new.abstract, new.keywords);
END;
CREATE TRIGGER IF NOT EXISTS records_ad AFTER DELETE ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, title, abstract, keywords)
    VALUES ('delete', old.id, old.title, old.abstract, old.keywords);
END;
CREATE TRIGGER IF NOT EXISTS records_au AFTER UPDATE OF title, abstract, keywords ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, title, abstract, keywords)
    VALUES ('delete', old.id, old.title, old.abstract, old.keywords);
    INSERT INTO records_fts(rowid, title, abstract, keywords)
    VALUES (new.id, new.title, new.abstract, new.keywords);
END;
"""

_COLUMNS = [
    "source", "source_id", "doi", "title", "title_norm", "authors", "author_key", "year",
    "venue", "abstract", "keywords", "doc_type", "url", "volume", "issue", "pages",
    "publisher", "issn", "isbn", "cited_by", "extra",
]

_INSERT = (
    f"INSERT INTO records ({', '.join(_COLUMNS)}, first_run) "
    f"VALUES ({', '.join(':' + c for c in _COLUMNS)}, :first_run)"
)

_UPDATE = """
UPDATE records SET
    doi = COALESCE(:doi, doi),
    title = CASE WHEN :title != '' THEN :title ELSE title END,
    title_norm = CASE WHEN :title != '' THEN :title_norm ELSE title_norm END,
    authors = CASE WHEN :authors != '[]' THEN :authors ELSE authors END,
    author_key = CASE WHEN :authors != '[]' THEN :author_key ELSE author_key END,
    year = COALESCE(:year, year),
    venue = COALESCE(:venue, venue),
    abstract_source = CASE WHEN :abstract IS NOT NULL THEN NULL ELSE abstract_source END,
    abstract = COALESCE(:abstract, abstract),
    keywords = CASE WHEN :keywords != '[]' THEN :keywords ELSE keywords END,
    doc_type = COALESCE(:doc_type, doc_type),
    url = COALESCE(:url, url),
    volume = COALESCE(:volume, volume),
    issue = COALESCE(:issue, issue),
    pages = COALESCE(:pages, pages),
    publisher = COALESCE(:publisher, publisher),
    issn = COALESCE(:issn, issn),
    isbn = COALESCE(:isbn, isbn),
    cited_by = COALESCE(:cited_by, cited_by),
    extra = COALESCE(:extra, extra)
WHERE id = :id
"""


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------- text typed into find()

_OPERATOR_WORDS = {"AND", "OR", "NOT"}


def text_query(text: str) -> tuple[Node, str | None]:
    """Read the text given to find(). Returns the parsed tree and a note, if there is one.

    The same syntax as for searches applies: AND, OR, NOT, "phrases", brackets, prefix*.
    Plain words without operators must all be present.
    """
    try:
        node, _warnings = parse(text)
        return node, None
    except QueryError:
        words = [word for word in re.split(r'[\s()"]+', text) if word]
        if not words or any(word.upper() in _OPERATOR_WORDS for word in words):
            raise  # an expression with operators must be right, or its meaning would change
    node = Term(words[0]) if len(words) == 1 else And(tuple(Term(word) for word in words))
    if re.search(r'[()"]', text):
        return node, "Brackets or quotation marks did not pair up, so the text was matched word by word."
    return node, None


class _FtsRenderer(Renderer):
    """The parsed text as an FTS5 expression. Every term is quoted, so punctuation does no harm."""

    not_op = " NOT "

    @staticmethod
    def _quote(text: str) -> str:
        prefix = text.endswith("*")
        core = text.rstrip("*").replace('"', '""')
        return f'"{core}"*' if prefix else f'"{core}"'

    def term(self, node: Term) -> str:
        return self._quote(node.text)

    def phrase(self, node: Phrase) -> str:
        return self._quote(node.text)


def _needs_plain_matching(node: Node) -> bool:
    """The full-text index only knows a * at the end; other wildcards need LIKE."""
    return any("?" in leaf.text or "*" in leaf.text.rstrip("*") for leaf in leaves(node))


def _like_clause(node: Node) -> tuple[str, list[str]]:
    """The parsed text as SQL over title, abstract and keywords, operators kept."""
    if isinstance(node, (Term, Phrase)):
        text = node.text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = "%" + text.replace("*", "%").replace("?", "_") + "%"
        # COALESCE matters: with a NULL field, "NOT (...)" would be NULL and drop the record.
        clause = (
            "(COALESCE(r.title, '') LIKE ? ESCAPE '\\' OR COALESCE(r.abstract, '') LIKE ? ESCAPE '\\' "
            "OR COALESCE(r.keywords, '') LIKE ? ESCAPE '\\')"
        )
        return clause, [like, like, like]
    if isinstance(node, AndNot):
        left, left_args = _like_clause(node.left)
        right, right_args = _like_clause(node.right)
        return f"({left} AND NOT {right})", left_args + right_args
    parts: list[str] = []
    args: list[str] = []
    for item in node.items:
        clause, more = _like_clause(item)
        parts.append(clause)
        args.extend(more)
    joiner = " AND " if isinstance(node, And) else " OR "
    return "(" + joiner.join(parts) + ")", args


def source_rank(source: str) -> int:
    try:
        return SOURCE_PRIORITY.index(source)
    except ValueError:
        return len(SOURCE_PRIORITY)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def record_values(rec: Record) -> dict[str, Any]:
    title = clean_text(rec.title) or ""
    authors = [a for a in (clean_text(a) for a in rec.authors) if a]
    keywords = [k for k in (clean_text(k) for k in rec.keywords) if k]
    return {
        "source": rec.source,
        "source_id": str(rec.source_id),
        "doi": normalize_doi(rec.doi),
        "title": title,
        "title_norm": normalize_title(title),
        "authors": json.dumps(authors, ensure_ascii=False),
        "author_key": author_key(authors),
        "year": rec.year,
        "venue": clean_text(rec.venue),
        "abstract": clean_abstract(rec.abstract),
        "keywords": json.dumps(keywords, ensure_ascii=False),
        "doc_type": clean_text(rec.doc_type),
        "url": _text(rec.url),
        "volume": _text(rec.volume),
        "issue": _text(rec.issue),
        "pages": _text(rec.pages),
        "publisher": clean_text(rec.publisher),
        "issn": _text(rec.issn),
        "isbn": _text(rec.isbn),
        "cited_by": rec.cited_by,
        "extra": json.dumps(rec.extra, ensure_ascii=False) if rec.extra else None,
    }


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def public_record(row: sqlite3.Row | dict, full: bool = False) -> dict[str, Any]:
    """A record as shown to the caller. Short by default to keep answers small."""
    authors = _loads(row["authors"], [])
    shown = authors if full or len(authors) <= 3 else authors[:3] + ["et al."]
    out: dict[str, Any] = {
        "id": row["id"],
        "source": row["source"],
        "title": row["title"],
        "authors": shown,
        "year": row["year"],
        "venue": row["venue"],
        "doi": row["doi"],
        "doc_type": row["doc_type"],
        "abstract": row["abstract"] if full else shorten(row["abstract"], 300),
    }
    if full:
        out.update(
            {
                "source_id": row["source_id"],
                "keywords": _loads(row["keywords"], []),
                "url": row["url"],
                "volume": row["volume"],
                "issue": row["issue"],
                "pages": row["pages"],
                "publisher": row["publisher"],
                "cited_by": row["cited_by"],
                "abstract_source": row["abstract_source"],
                "cluster_id": row["cluster_id"],
                "is_primary": bool(row["is_primary"]),
            }
        )
    return out


class Store:
    def __init__(self, review_dir: Path, db: sqlite3.Connection):
        self.review_dir = review_dir
        self.db = db

    # ------------------------------------------------------------------ open

    @staticmethod
    def db_path(review_dir: Path) -> Path:
        return Path(review_dir) / DB_NAME

    @classmethod
    def exists(cls, review_dir: Path) -> bool:
        return cls.db_path(review_dir).is_file()

    @classmethod
    def _connect(cls, review_dir: Path) -> sqlite3.Connection:
        # The command line and the MCP server may use one review at the same time:
        # wait for the other one's short writes instead of failing at once.
        db = sqlite3.connect(cls.db_path(review_dir), timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @classmethod
    def create(cls, review_dir: Path, name: str | None = None) -> "Store":
        """Create the review folder and its store. Safe to call again."""
        review_dir = Path(review_dir)
        review_dir.mkdir(parents=True, exist_ok=True)
        (review_dir / RAW_DIR).mkdir(exist_ok=True)
        (review_dir / EXPORT_DIR).mkdir(exist_ok=True)
        fresh = not cls.exists(review_dir)
        store = cls(review_dir, cls._connect(review_dir))
        store.db.executescript(_SCHEMA)
        try:
            store.db.executescript(_FTS)
            fts = "1"
        except sqlite3.OperationalError:
            fts = "0"
        if fresh:
            store.set_meta("schema_version", str(SCHEMA_VERSION))
            store.set_meta("created_at", now())
            store.set_meta("tool_version", __version__)
            store.set_meta("name", name or review_dir.name)
        elif name:
            store.set_meta("name", name)
        store.set_meta("fts", fts)
        store.db.commit()
        return store

    @classmethod
    def open(cls, review_dir: Path) -> "Store":
        review_dir = Path(review_dir)
        if not cls.exists(review_dir):
            raise ReviewError(
                f"No review store in {review_dir}. Create one first with init_review "
                "(command line: litquery init)."
            )
        return cls(review_dir, cls._connect(review_dir))

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------ meta

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    @property
    def has_fts(self) -> bool:
        return self.get_meta("fts", "0") == "1"

    # ------------------------------------------------------------------ runs

    def start_run(
        self,
        *,
        kind: str,
        source: str,
        label: str | None = None,
        query: str | None = None,
        native_query: str | None = None,
        params: dict[str, Any] | None = None,
        warnings: list[str] | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO runs (kind, source, label, query, native_query, params, started_at, "
            "status, warnings, tool_version) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)",
            (
                kind,
                source,
                label,
                query,
                native_query,
                json.dumps(params or {}, ensure_ascii=False),
                now(),
                json.dumps(warnings or [], ensure_ascii=False),
                __version__,
            ),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def update_run(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return
        if "cursor" in fields and fields["cursor"] is not None and not isinstance(fields["cursor"], str):
            fields["cursor"] = json.dumps(fields["cursor"])
        if "warnings" in fields and not isinstance(fields["warnings"], str):
            fields["warnings"] = json.dumps(fields["warnings"], ensure_ascii=False)
        sets = ", ".join(f"{name} = ?" for name in fields)
        self.db.execute(f"UPDATE runs SET {sets} WHERE id = ?", (*fields.values(), run_id))
        self.db.commit()

    def get_run(self, run_id: int) -> dict[str, Any]:
        row = self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise ReviewError(f"There is no run {run_id} in this review.")
        return self._run_dict(row)

    @staticmethod
    def _run_dict(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["params"] = _loads(out.get("params"), {})
        out["warnings"] = _loads(out.get("warnings"), [])
        out["cursor"] = _loads(out.get("cursor"), None)
        return out

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM runs ORDER BY id").fetchall()
        return [self._run_dict(row) for row in rows]

    def run_size(self, run_id: int) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) FROM run_records WHERE run_id = ?", (run_id,)
        ).fetchone()
        return int(row[0])

    def run_new(self, run_id: int) -> int:
        """How many records this run was the first to bring into the review."""
        row = self.db.execute("SELECT COUNT(*) FROM records WHERE first_run = ?", (run_id,)).fetchone()
        return int(row[0])

    # ---------------------------------------------------------------- probes

    def log_probe(
        self,
        *,
        source: str,
        query: str | None,
        native_query: str | None,
        params: dict[str, Any] | None,
        total: int | None,
        error: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO probes (at, source, query, native_query, params, total, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now(), source, query, native_query, json.dumps(params or {}), total, error),
        )
        self.db.commit()

    def list_probes(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM probes ORDER BY id").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["params"] = _loads(item.get("params"), {})
            out.append(item)
        return out

    # --------------------------------------------------------------- records

    def add_records(
        self, run_id: int, records: Iterable[Record], first_rank: int = 1, commit: bool = True
    ) -> tuple[int, int, list[int]]:
        """Store records for a run. Returns (new, linked to this run, record ids).

        With commit=False the caller commits, so that the records and the run's
        progress are saved together.
        """
        new = linked = 0
        ids: list[int] = []
        cur = self.db.cursor()
        rank = first_rank
        for rec in records:
            if not rec.source_id:
                continue
            values = record_values(rec)
            row = cur.execute(
                "SELECT id FROM records WHERE source = ? AND source_id = ?",
                (values["source"], values["source_id"]),
            ).fetchone()
            if row is None:
                cur.execute(_INSERT, {**values, "first_run": run_id})
                record_id = int(cur.lastrowid)
                new += 1
            else:
                record_id = int(row[0])
                cur.execute(_UPDATE, {**values, "id": record_id})
            cur.execute(
                "INSERT OR IGNORE INTO run_records (run_id, record_id, rank) VALUES (?, ?, ?)",
                (run_id, record_id, rank),
            )
            if cur.rowcount:  # a record the run already has keeps its first rank
                linked += 1
                rank += 1
            ids.append(record_id)
        if new:
            self.set_meta("dedupe_stale", "1")
        if commit:
            self.db.commit()
        return new, linked, ids

    def get_records(self, ids: Iterable[int]) -> list[sqlite3.Row]:
        ids = list(ids)
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return self.db.execute(f"SELECT * FROM records WHERE id IN ({marks})", ids).fetchall()

    def missing_abstracts(self, limit: int | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM records WHERE abstract IS NULL ORDER BY id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.execute(sql).fetchall()

    def set_abstract(self, record_id: int, abstract: str, source: str) -> int:
        cur = self.db.execute(
            "UPDATE records SET abstract = ?, abstract_source = ? WHERE id = ? AND abstract IS NULL",
            (abstract, source, record_id),
        )
        return cur.rowcount

    def set_abstract_by_doi(self, doi: str, abstract: str, source: str) -> int:
        """Give the abstract to every record with this DOI that has none. Returns how many."""
        cur = self.db.execute(
            "UPDATE records SET abstract = ?, abstract_source = ? WHERE doi = ? AND abstract IS NULL",
            (abstract, source, doi),
        )
        return cur.rowcount

    def dois_without_abstract(self) -> list[str]:
        rows = self.db.execute(
            "SELECT DISTINCT doi FROM records WHERE abstract IS NULL AND doi IS NOT NULL ORDER BY doi"
        ).fetchall()
        return [row[0] for row in rows]

    def already_asked(self, provider: str) -> set[str]:
        rows = self.db.execute("SELECT doi FROM lookups WHERE provider = ?", (provider,)).fetchall()
        return {row[0] for row in rows}

    def mark_asked(self, provider: str, dois: Iterable[str], found: Iterable[str]) -> None:
        found = set(found)
        stamp = now()
        self.db.executemany(
            "INSERT OR REPLACE INTO lookups (doi, provider, at, found) VALUES (?, ?, ?, ?)",
            [(doi, provider, stamp, 1 if doi in found else 0) for doi in dois],
        )

    def forget_lookups(self) -> None:
        self.db.execute("DELETE FROM lookups")

    def add_citation(self, seed_id: int, record_id: int, direction: str, run_id: int) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO citations (seed_id, record_id, direction, run_id) "
            "VALUES (?, ?, ?, ?)",
            (seed_id, record_id, direction, run_id),
        )

    # ------------------------------------------------------------------ find

    def find(
        self,
        *,
        text: str | None = None,
        ids: list[int] | None = None,
        source: str | None = None,
        run_id: int | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        has_abstract: bool | None = None,
        unique_only: bool = False,
        limit: int = 20,
        offset: int = 0,
        sample: bool = False,
    ) -> tuple[int, list[sqlite3.Row], str | None]:
        """Returns (total matches, page of rows, note about how text was matched)."""
        joins: list[str] = []
        where: list[str] = []
        args: list[Any] = []
        order = "r.id"
        if run_id is not None:
            joins.append("JOIN run_records rr ON rr.record_id = r.id")
            where.append("rr.run_id = ?")
            args.append(run_id)
            order = "rr.rank"
        if ids:
            where.append(f"r.id IN ({','.join('?' * len(ids))})")
            args.extend(ids)
        if source:
            where.append("r.source = ?")
            args.append(source)
        if year_from is not None:
            where.append("r.year >= ?")
            args.append(year_from)
        if year_to is not None:
            where.append("r.year <= ?")
            args.append(year_to)
        if has_abstract is True:
            where.append("r.abstract IS NOT NULL")
        elif has_abstract is False:
            where.append("r.abstract IS NULL")
        if unique_only:
            where.append("r.is_primary = 1")
        if sample:
            order = "RANDOM()"

        def run(extra_joins: list[str], extra_where: list[str], extra_args: list[Any], order_by: str):
            clause = " ".join(joins + extra_joins)
            cond = " AND ".join(where + extra_where) or "1 = 1"
            params = args + extra_args
            total = self.db.execute(
                f"SELECT COUNT(*) FROM records r {clause} WHERE {cond}", params
            ).fetchone()[0]
            rows = self.db.execute(
                f"SELECT r.* FROM records r {clause} WHERE {cond} ORDER BY {order_by} LIMIT ? OFFSET ?",
                params + [int(limit), int(offset)],
            ).fetchall()
            return int(total), rows

        if not text:
            total, rows = run([], [], [], order)
            return total, rows, None
        node, note = text_query(text)
        if self.has_fts and not _needs_plain_matching(node):
            try:
                fts_order = order if (sample or run_id is not None) else "f.rank"
                total, rows = run(
                    ["JOIN records_fts f ON f.rowid = r.id"],
                    ["records_fts MATCH ?"],
                    [_FtsRenderer().render(node)],
                    fts_order,
                )
                return total, rows, note
            except sqlite3.OperationalError:
                pass
        clause, like_args = _like_clause(node)
        total, rows = run([], [clause], like_args, order)
        plain = "The text was matched as plain text (parts of words count too), not through the full-text index."
        return total, rows, f"{note} {plain}" if note else plain

    # ----------------------------------------------------------------- stats

    def stats(self) -> dict[str, Any]:
        db = self.db
        total = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        unique = db.execute("SELECT COUNT(*) FROM records WHERE is_primary = 1").fetchone()[0]
        with_abs = db.execute("SELECT COUNT(*) FROM records WHERE abstract IS NOT NULL").fetchone()[0]
        by_source = {
            row[0]: {"records": row[1], "with_abstract": row[2]}
            for row in db.execute(
                "SELECT source, COUNT(*), SUM(abstract IS NOT NULL) FROM records GROUP BY source ORDER BY source"
            )
        }
        runs = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        deduped = self.get_meta("dedupe_at")
        return {
            "name": self.get_meta("name"),
            "folder": str(self.review_dir),
            "records": int(total),
            "unique_records": int(unique) if deduped else None,
            "with_abstract": int(with_abs),
            "by_source": by_source,
            "runs": int(runs),
            "deduplicated_at": deduped,
            "new_records_since_dedupe": self.get_meta("dedupe_stale", "0") == "1" and bool(total),
        }

    # ---------------------------------------------------------------- merged

    def export_rows(self, scope: str | int = "unique") -> list[dict[str, Any]]:
        """Rows for export. 'unique' merges each group of duplicates into one row."""
        if isinstance(scope, int) or (isinstance(scope, str) and scope.isdigit()):
            rows = self.db.execute(
                "SELECT r.* FROM records r JOIN run_records rr ON rr.record_id = r.id "
                "WHERE rr.run_id = ? ORDER BY rr.rank",
                (int(scope),),
            ).fetchall()
            return [self._export_dict(row, [row]) for row in rows]
        rows = self.db.execute("SELECT * FROM records ORDER BY id").fetchall()
        if scope == "all":
            return [self._export_dict(row, [row]) for row in rows]
        if scope != "unique":
            raise ReviewError("scope must be 'unique', 'all' or a run id.")
        groups: dict[int, list[sqlite3.Row]] = {}
        for row in rows:
            key = row["cluster_id"] if row["cluster_id"] is not None else row["id"]
            groups.setdefault(key, []).append(row)
        out = []
        for members in groups.values():
            members.sort(key=lambda r: (0 if r["is_primary"] else 1, source_rank(r["source"]), r["id"]))
            out.append(self._export_dict(members[0], members))
        out.sort(key=lambda item: item["id"])
        return out

    @staticmethod
    def _export_dict(primary: sqlite3.Row, members: list[sqlite3.Row]) -> dict[str, Any]:
        merged = dict(primary)
        merged["authors"] = _loads(primary["authors"], [])
        merged["keywords"] = _loads(primary["keywords"], [])
        for other in members[1:]:
            for field in (
                "doi", "title", "year", "venue", "abstract", "doc_type", "url", "volume",
                "issue", "pages", "publisher", "issn", "isbn",
            ):
                if not merged.get(field) and other[field]:
                    merged[field] = other[field]
                    if field == "abstract":
                        merged["abstract_source"] = other["abstract_source"] or other["source"]
            if not merged["authors"]:
                merged["authors"] = _loads(other["authors"], [])
            if not merged["keywords"]:
                merged["keywords"] = _loads(other["keywords"], [])
        sources: list[str] = []
        for member in members:
            if member["source"] not in sources:
                sources.append(member["source"])
        merged["found_in"] = sources
        merged["record_ids"] = [member["id"] for member in members]
        return merged
