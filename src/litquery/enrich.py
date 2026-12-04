"""Fill in abstracts that a source did not deliver.

Web of Science's Starter API has no abstracts at all, and Scopus gives them
only to subscribers. A missing abstract is taken, in this order, from another
record of the same work already in the store, then by DOI from Semantic
Scholar, OpenAlex and Crossref. Each abstract remembers where it came from,
and each DOI is asked only once per service unless a retry is requested.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .http import ApiError
from .query import QueryError
from .sources import Source
from .store import Store
from .textnorm import clean_abstract

PROVIDERS = ("semanticscholar", "openalex", "crossref")
BATCH = {"semanticscholar": 500, "openalex": 50, "crossref": 1}
FROM_SIBLING = "another record of the same work"
MIN_LENGTH = 40
# Errors that concern one request, not the service as a whole.
_LOCAL_ERRORS = {"query", "notfound", "error"}


def usable(text: Any) -> str | None:
    """The cleaned abstract, or None for empty text, placeholders and scraps too short to be one."""
    text = clean_abstract(text)
    if not text or len(text) < MIN_LENGTH:
        return None
    return text


def copy_from_siblings(store: Store) -> int:
    """Give records without an abstract the one from another record of the same work."""
    db = store.db
    filled = 0
    donors = db.execute(
        "SELECT doi, abstract, source, abstract_source FROM records "
        "WHERE abstract IS NOT NULL AND doi IN "
        "(SELECT doi FROM records WHERE abstract IS NULL AND doi IS NOT NULL) ORDER BY id"
    ).fetchall()
    done: set[Any] = set()
    for donor in donors:
        if donor["doi"] in done:
            continue
        done.add(donor["doi"])
        filled += store.set_abstract_by_doi(
            donor["doi"], donor["abstract"], donor["abstract_source"] or donor["source"]
        )
    donors = db.execute(
        "SELECT cluster_id, abstract, source, abstract_source FROM records "
        "WHERE abstract IS NOT NULL AND cluster_id IN "
        "(SELECT cluster_id FROM records WHERE abstract IS NULL AND cluster_id IS NOT NULL) "
        "ORDER BY is_primary DESC, id"
    ).fetchall()
    done = set()
    for donor in donors:
        if donor["cluster_id"] in done:
            continue
        done.add(donor["cluster_id"])
        cur = db.execute(
            "UPDATE records SET abstract = ?, abstract_source = ? "
            "WHERE cluster_id = ? AND abstract IS NULL",
            (donor["abstract"], donor["abstract_source"] or donor["source"], donor["cluster_id"]),
        )
        filled += cur.rowcount
    db.commit()
    return filled


def _ask(source: Source, name: str, dois: list[str]) -> dict[str, str]:
    """Ask one service for a batch of DOIs. A batch the service rejects is split to find the culprit."""
    try:
        if name == "crossref":
            text = source.abstract_by_doi(dois[0])  # type: ignore[attr-defined]
            return {dois[0]: text} if text else {}
        return source.abstracts_by_doi(dois)  # type: ignore[attr-defined]
    except ApiError as err:
        if err.kind not in _LOCAL_ERRORS:
            raise
        if len(dois) == 1:
            return {}
        half = len(dois) // 2
        found = _ask(source, name, dois[:half])
        found.update(_ask(source, name, dois[half:]))
        return found


def _count(store: Store, where: str) -> int:
    return int(store.db.execute(f"SELECT COUNT(*) FROM records WHERE {where}").fetchone()[0])


def fill_abstracts(
    store: Store,
    sources: dict[str, Source],
    *,
    providers: list[str] | None = None,
    retry: bool = False,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    chosen = list(providers or PROVIDERS)
    for name in chosen:
        if name not in PROVIDERS:
            raise QueryError(f"'{name}' cannot supply abstracts. Choose from: {', '.join(PROVIDERS)}.")
    missing_before = _count(store, "abstract IS NULL")
    if retry:
        store.forget_lookups()
        store.db.commit()

    filled: dict[str, int] = {}
    copied = copy_from_siblings(store)
    errors: dict[str, str] = {}
    out_of_time = False

    for name in chosen:
        if out_of_time:
            break
        asked = store.already_asked(name)
        todo = [doi for doi in store.dois_without_abstract() if doi not in asked]
        size = BATCH[name]
        got = 0
        try:
            for start in range(0, len(todo), size):
                if deadline is not None and clock() >= deadline:
                    out_of_time = True
                    break
                batch = todo[start : start + size]
                wanted = set(batch)
                found = {}
                for doi, text in _ask(sources[name], name, batch).items():
                    text = usable(text)
                    if text and doi in wanted:
                        found[doi] = text
                for doi, text in found.items():
                    got += store.set_abstract_by_doi(doi, text, name)
                store.mark_asked(name, batch, found)
                store.db.commit()
        except ApiError as err:
            errors[name] = err.message
        if got:
            filled[name] = got

    copied += copy_from_siblings(store)
    if copied:
        filled = {FROM_SIBLING: copied, **filled}

    still = _count(store, "abstract IS NULL")
    without_doi = _count(store, "abstract IS NULL AND doi IS NULL")
    waiting = 0
    if out_of_time or errors:
        asked_by = {name: store.already_asked(name) for name in chosen}
        waiting = sum(
            1 for doi in store.dois_without_abstract() if any(doi not in asked_by[n] for n in chosen)
        )
    result: dict[str, Any] = {
        "missing_before": missing_before,
        "filled": missing_before - still,
        "filled_from": filled,
        "still_missing": still,
        "still_missing_without_doi": without_doi,
        "finished": not out_of_time and not errors,
    }
    notes = []
    if out_of_time:
        notes.append("Stopped at the time limit. Call fill_abstracts again to continue where it stopped.")
    if errors:
        result["errors"] = errors
        notes.append("A service failed; call fill_abstracts again later to ask it for the rest.")
    if waiting:
        result["dois_still_to_ask"] = waiting
    if without_doi:
        notes.append("Records without a DOI cannot be looked up.")
    if notes:
        result["note"] = " ".join(notes)
    return result
