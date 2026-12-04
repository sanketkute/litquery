"""Find records that describe the same work and group them.

Three rules, from strongest to weakest:

1. the same DOI
2. the same title once case, accents and punctuation are ignored, with
   publication years at most one apart and at least one author name in common
3. almost the same title (spelling variants, typos), under the same conditions

Two records with different DOIs are never merged automatically, and neither
are records whose authors cannot be compared because one of them names none.
Such pairs, and other near matches, are listed as possible duplicates for a
person to decide. A pair a person has decided is not listed again. Every
merge and every flag is kept in the dup_links table with the rule that
caused it.
"""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from itertools import combinations
from typing import Any, Iterable

from rapidfuzz import fuzz

from .config import EXPORT_DIR, ReviewError
from .store import Store, now, source_rank
from .textnorm import NAME_PARTICLES, strip_accents, surname

MERGE_SCORE = 95.0  # similar titles at or above this are merged
FLAG_SCORE = 88.0  # similar titles at or above this are listed as possible duplicates
MIN_TITLE_CHARS = 15
MIN_TITLE_WORDS = 3
MIN_FUZZY_CHARS = 25
MAX_BLOCK = 3000
POSSIBLE_FILE = "possible-duplicates.csv"

RULE_LABELS = {
    "doi": "same DOI",
    "title": "same title",
    "similar": "similar title",
    "manual": "your decision",
}
_ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"}
_NAME_TOKEN = re.compile(r"[a-z]{3,}")
_NAME_WORD = re.compile(r"[a-z]{2,}")
_NAME_FILLERS = NAME_PARTICLES | {"and", "the"}
_DIGITS = re.compile(r"\d+")


def name_tokens(authors_json: str | None) -> frozenset[str]:
    """Name parts of all authors, for the question 'do two records share an author?'.

    Every name part of three letters or more counts, because sources order and
    shorten names differently. Family names count from two letters ("Li", "Wu").
    """
    try:
        authors = json.loads(authors_json or "[]")
    except ValueError:
        authors = []
    tokens: set[str] = set()
    for author in authors if isinstance(authors, list) else []:
        text = str(author)
        tokens.update(set(_NAME_TOKEN.findall(strip_accents(text).lower())) - _NAME_FILLERS)
        family = _NAME_WORD.findall(strip_accents(surname(text)).lower())
        while len(family) > 1 and family[0] in NAME_PARTICLES:
            family.pop(0)
        tokens.update(family)
    return frozenset(tokens)


def years_close(a: int | None, b: int | None) -> bool:
    return a is None or b is None or abs(a - b) <= 1


def only_small_edits(a: str, b: str) -> bool:
    """True when two normalised titles differ only in spelling, not in a word or number."""
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    words_a, words_b = a.split(), b.split()
    set_a, set_b = set(words_a), set(words_b)
    only_a = [w for w in words_a if w not in set_b]
    only_b = [w for w in words_b if w not in set_a]
    if len(only_a) != len(only_b):
        return False
    for x, y in zip(only_a, only_b):
        if _DIGITS.findall(x) != _DIGITS.findall(y):
            return False  # 2020/2021, MPEG2/MPEG4: another number is another work
        if x in _ROMAN or y in _ROMAN:
            return False
        if fuzz.ratio(x, y) < 80:
            return False
    return True


class _Groups:
    """Union-find over record ids that knows which merges are not allowed."""

    def __init__(self, dois: dict[int, str | None], apart: set[frozenset[int]]):
        self.parent = {i: i for i in dois}
        self.dois = {i: ({doi} if doi else set()) for i, doi in dois.items()}
        self.members = {i: [i] for i in dois}
        self.apart = apart

    def find(self, x: int) -> int:
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def kept_apart(self, a: int, b: int) -> bool:
        """Has a person decided that the groups of a and b are different works?"""
        if not self.apart:
            return False
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        return any(
            frozenset((x, y)) in self.apart for x in self.members[ra] for y in self.members[rb]
        )

    def conflict(self, a: int, b: int) -> str | None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return None
        if self.dois[ra] and self.dois[rb] and self.dois[ra].isdisjoint(self.dois[rb]):
            return "different DOIs"
        if self.kept_apart(a, b):
            return "kept apart by an earlier decision"
        return None

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.dois[ra] |= self.dois.pop(rb)
        self.members[ra].extend(self.members.pop(rb))


def _contradiction(decisions: dict[tuple[int, int], str]) -> tuple[int, int] | None:
    """A pair that is to be kept apart although the merge decisions put it in one group."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for (a, b), status in decisions.items():
        if status == "merged":
            parent[find(a)] = find(b)
    for (a, b), status in decisions.items():
        if status == "distinct" and find(a) == find(b):
            return a, b
    return None


def record_decisions(
    store: Store,
    merge: Iterable[Iterable[int]] | None = None,
    keep_apart: Iterable[Iterable[int]] | None = None,
) -> int:
    """Store a person's decisions about pairs of records. They outlive later dedupe runs.

    All pairs are checked first; if one is wrong, none is saved.
    """
    known = {row[0] for row in store.db.execute("SELECT id FROM records")}
    decided: dict[tuple[int, int], str] = {}
    for pairs, status in ((merge, "merged"), (keep_apart, "distinct")):
        for pair in pairs or []:
            try:
                a, b = (int(x) for x in pair)
            except (TypeError, ValueError):
                raise ReviewError("Each pair must be two record ids, for example [12, 57].") from None
            if a == b or a not in known or b not in known:
                raise ReviewError(f"[{a}, {b}] is not a pair of two different records in this review.")
            key = (min(a, b), max(a, b))
            if decided.get(key, status) != status:
                raise ReviewError(
                    f"Records {key[0]} and {key[1]} are listed both to merge and to keep apart."
                )
            decided[key] = status
    if not decided:
        return 0
    everything = {
        (row["a"], row["b"]): row["status"]
        for row in store.db.execute("SELECT a, b, status FROM dup_links WHERE rule = 'manual'")
    }
    everything.update(decided)
    clash = _contradiction(everything)
    if clash:
        raise ReviewError(
            f"These decisions contradict each other: records {clash[0]} and {clash[1]} are to be "
            "kept apart, but the merge decisions (these or earlier ones) put them in one group. "
            "Nothing was saved."
        )
    stamp = f"decided {now()}"
    store.db.executemany(
        "INSERT OR REPLACE INTO dup_links (a, b, rule, score, status, note) "
        "VALUES (?, ?, 'manual', NULL, ?, ?)",
        [(a, b, status, stamp) for (a, b), status in decided.items()],
    )
    store.db.commit()
    return len(decided)


def _safe_cell(value: Any) -> Any:
    """Keep a spreadsheet from reading a title as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def dedupe(store: Store) -> dict[str, Any]:
    db = store.db
    rows = db.execute(
        "SELECT id, source, doi, title, title_norm, authors, author_key, year FROM records ORDER BY id"
    ).fetchall()
    by_id = {row["id"]: row for row in rows}
    manual = db.execute("SELECT a, b, status FROM dup_links WHERE rule = 'manual'").fetchall()
    manual = [m for m in manual if m["a"] in by_id and m["b"] in by_id]
    apart = {frozenset((m["a"], m["b"])) for m in manual if m["status"] == "distinct"}
    groups = _Groups({row["id"]: row["doi"] for row in rows}, apart)
    tokens = {row["id"]: name_tokens(row["authors"]) for row in rows}
    ordered = sorted(rows, key=lambda r: (source_rank(r["source"]), r["id"]))

    # (lower id, higher id) -> (rule, score, status, note)
    links: dict[tuple[int, int], tuple[str, float | None, str, str | None]] = {}

    def consider(a: Any, b: Any, rule: str, score: float, exact: bool) -> None:
        ia, ib = a["id"], b["id"]
        if groups.find(ia) == groups.find(ib) or groups.kept_apart(ia, ib):
            return  # already together, or a person has decided to keep them apart
        if not years_close(a["year"], b["year"]):
            why = "publication years differ"
        elif not tokens[ia] or not tokens[ib]:
            why = "no author names to compare"
        elif not (tokens[ia] & tokens[ib]):
            why = "no author in common"
        elif not exact and score < MERGE_SCORE:
            why = "titles are similar, not the same"
        elif not exact and not only_small_edits(a["title_norm"], b["title_norm"]):
            why = "titles differ in a word or a number"
        else:
            why = groups.conflict(ia, ib)
        key = (min(ia, ib), max(ia, ib))
        if why is None:
            groups.union(ia, ib)
            links[key] = (rule, score, "merged", None)
        elif key not in links:
            links[key] = (rule, score, "possible", why)

    # Decisions made by a person come first. Only a merge that joins two groups is counted,
    # so that the numbers per rule add up to the number of duplicates removed.
    manual_merges = 0
    for m in manual:
        if m["status"] != "merged" or groups.find(m["a"]) == groups.find(m["b"]):
            continue
        if groups.kept_apart(m["a"], m["b"]):
            continue  # contradicts a decision to keep apart; record_decisions refuses these
        groups.union(m["a"], m["b"])
        manual_merges += 1

    # 1. Same DOI. Every pair is tried, so that one record that must stay apart
    #    does not keep the others of its DOI from joining each other.
    by_doi: dict[str, list[Any]] = defaultdict(list)
    for row in ordered:
        if row["doi"]:
            by_doi[row["doi"]].append(row)
    for same in by_doi.values():
        for first, other in combinations(same, 2):
            if groups.find(first["id"]) == groups.find(other["id"]):
                continue
            if groups.conflict(first["id"], other["id"]) is None:
                groups.union(first["id"], other["id"])
                key = (min(first["id"], other["id"]), max(first["id"], other["id"]))
                links[key] = ("doi", 100.0, "merged", None)

    # 2. Same title.
    by_title: dict[str, list[Any]] = defaultdict(list)
    for row in ordered:
        title = row["title_norm"] or ""
        if len(title) >= MIN_TITLE_CHARS and title.count(" ") + 1 >= MIN_TITLE_WORDS:
            by_title[title].append(row)
    for same in by_title.values():
        for a, b in combinations(same, 2):
            consider(a, b, "title", 100.0, exact=True)

    # 3. Similar titles, compared only within blocks to keep the work small.
    blocks: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for row in ordered:
        title = row["title_norm"] or ""
        if len(title) < MIN_FUZZY_CHARS:
            continue
        if row["author_key"]:
            blocks[("author", row["author_key"])].append(row)
        blocks[("title", title[:20])].append(row)
    skipped_blocks = 0
    compared: set[tuple[int, int]] = set()
    for block in blocks.values():
        if len(block) < 2:
            continue
        if len(block) > MAX_BLOCK:
            skipped_blocks += 1
            continue
        for a, b in combinations(block, 2):
            ta, tb = a["title_norm"], b["title_norm"]
            if ta == tb or not years_close(a["year"], b["year"]):
                continue
            la, lb = len(ta), len(tb)
            if 200.0 * min(la, lb) / (la + lb) < FLAG_SCORE:
                continue  # too different in length to reach the threshold
            key = (min(a["id"], b["id"]), max(a["id"], b["id"]))
            if key in compared or groups.find(a["id"]) == groups.find(b["id"]):
                continue
            compared.add(key)
            score = fuzz.ratio(ta, tb, score_cutoff=FLAG_SCORE)
            if score >= FLAG_SCORE:
                consider(a, b, "similar", round(score, 1), exact=False)

    # Write the groups back.
    clusters: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        clusters[groups.find(row["id"])].append(row)
    updates: list[tuple[int | None, int, int]] = []
    duplicate_groups = 0
    per_source: dict[str, dict[str, int]] = defaultdict(lambda: {"records": 0, "found_only_here": 0})
    for members in clusters.values():
        sources = {m["source"] for m in members}
        for m in members:
            per_source[m["source"]]["records"] += 1
        if len(sources) == 1:
            per_source[next(iter(sources))]["found_only_here"] += 1
        if len(members) == 1:
            updates.append((None, 1, members[0]["id"]))
            continue
        duplicate_groups += 1
        members.sort(key=lambda r: (source_rank(r["source"]), r["id"]))
        cluster_id = min(m["id"] for m in members)
        for position, m in enumerate(members):
            updates.append((cluster_id, 1 if position == 0 else 0, m["id"]))
    db.executemany("UPDATE records SET cluster_id = ?, is_primary = ? WHERE id = ?", updates)

    # A flagged pair is settled when it ended up in one group through another route,
    # or when its two groups turned out to be ones a person keeps apart.
    kept = {
        key: link
        for key, link in links.items()
        if link[2] == "merged"
        or (groups.find(key[0]) != groups.find(key[1]) and not groups.kept_apart(*key))
    }
    db.execute("DELETE FROM dup_links WHERE rule != 'manual'")
    db.executemany(
        "INSERT OR IGNORE INTO dup_links (a, b, rule, score, status, note) VALUES (?, ?, ?, ?, ?, ?)",
        [(a, b, rule, score, status, note) for (a, b), (rule, score, status, note) in kept.items()],
    )
    store.set_meta("dedupe_at", now())
    store.set_meta("dedupe_stale", "0")
    db.commit()

    merged_by: dict[str, int] = defaultdict(int)
    for rule, _score, status, _note in kept.values():
        if status == "merged":
            merged_by[RULE_LABELS[rule]] += 1
    if manual_merges:
        merged_by[RULE_LABELS["manual"]] = manual_merges

    possible = sorted(
        ((key, link) for key, link in kept.items() if link[2] == "possible"),
        key=lambda item: (-(item[1][1] or 0), item[0]),
    )

    def brief(record_id: int) -> dict[str, Any]:
        row = by_id[record_id]
        return {
            "id": row["id"],
            "source": row["source"],
            "year": row["year"],
            "doi": row["doi"],
            "title": row["title"],
        }

    possible_file = None
    notes: list[str] = []
    path = store.review_dir / EXPORT_DIR / POSSIBLE_FILE
    if not possible:
        # The file always shows what is open now: an old list of settled pairs goes.
        try:
            path.unlink(missing_ok=True)
        except OSError:
            if path.is_file():
                notes.append(
                    f"No possible duplicates are left, but the old list in {path} could not be "
                    "removed. If it is open in another program, close it there; its pairs are settled."
                )
    else:
        try:
            path.parent.mkdir(exist_ok=True)
            with path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(
                    ["id_a", "source_a", "year_a", "doi_a", "title_a",
                     "id_b", "source_b", "year_b", "doi_b", "title_b", "score", "why_not_merged"]
                )
                for (a, b), (_rule, score, _status, note) in possible:
                    ra, rb = by_id[a], by_id[b]
                    writer.writerow(
                        [_safe_cell(v) for v in (
                            ra["id"], ra["source"], ra["year"], ra["doi"], ra["title"],
                            rb["id"], rb["source"], rb["year"], rb["doi"], rb["title"], score, note,
                        )]
                    )
            possible_file = str(path)
        except OSError:
            # The grouping itself is already saved; only the list for reading could not be written.
            notes.append(
                f"The list of possible duplicates could not be written to {path}. If the file is "
                "open in another program, such as Excel, close it there and run dedupe again."
            )

    result: dict[str, Any] = {
        "records": len(rows),
        "unique_records": len(clusters),
        "duplicates_removed": len(rows) - len(clusters),
        "duplicate_groups": duplicate_groups,
        "merged_by": dict(merged_by),
        "by_source": {name: dict(per_source[name]) for name in sorted(per_source)},
        "possible_duplicates": len(possible),
        "possible_examples": [
            {"a": brief(a), "b": brief(b), "score": score, "why_not_merged": note}
            for (a, b), (_rule, score, _status, note) in possible[:10]
        ],
        "possible_file": possible_file,
    }
    if skipped_blocks:
        notes.append(
            f"{skipped_blocks} very large group(s) of records sharing a first author or a title "
            "start were not compared for similar titles."
        )
    if notes:
        result["note"] = " ".join(notes)
    return result
