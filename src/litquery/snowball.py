"""Citation chasing ("snowballing") through Semantic Scholar.

Backward: the papers a seed paper cites. Forward: the papers that cite it.
Every paper found is stored as a Semantic Scholar record, together with which
seed led to it and in which direction. One call is one run in the search log.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Iterable

from .http import ApiError
from .query import QueryError
from .sources.semanticscholar import SemanticScholar
from .store import Store, now
from .textnorm import normalize_doi

ENDPOINTS = {
    "backward": ["references"],
    "forward": ["citations"],
    "both": ["references", "citations"],
}
EDGE = {"references": "backward", "citations": "forward"}
MAX_PER_SEED = 9000  # the service does not page further than this


def _paper_id(store: Store, row: Any) -> str | None:
    """How to name this record's paper to Semantic Scholar."""
    if row["doi"]:
        return f"DOI:{row['doi']}"
    if row["source"] == "semanticscholar":
        return row["source_id"]
    if row["cluster_id"] is not None:
        sibling = store.db.execute(
            "SELECT doi, source, source_id FROM records WHERE cluster_id = ? "
            "AND (doi IS NOT NULL OR source = 'semanticscholar') ORDER BY doi IS NULL, id LIMIT 1",
            (row["cluster_id"],),
        ).fetchone()
        if sibling is not None:
            return f"DOI:{sibling['doi']}" if sibling["doi"] else sibling["source_id"]
    return None


def _resolve(
    store: Store, s2: SemanticScholar, seed: Any, run_id: int
) -> tuple[Any, str | None, str | None]:
    """Returns (record row, id for Semantic Scholar, problem)."""
    text = str(seed).strip()
    if text.isdigit():
        rows = store.get_records([int(text)])
        if not rows:
            return None, None, "there is no record with this id"
        paper_id = _paper_id(store, rows[0])
        if paper_id is None:
            return rows[0], None, "the record has no DOI, so it cannot be looked up"
        return rows[0], paper_id, None
    doi = normalize_doi(text)
    if not doi:
        return None, None, "not a record id and not a DOI"
    row = store.db.execute(
        "SELECT * FROM records WHERE doi = ? ORDER BY is_primary DESC, id LIMIT 1", (doi,)
    ).fetchone()
    if row is None:
        try:
            record = s2.paper(f"DOI:{doi}")
        except ApiError as err:
            if err.kind == "notfound":
                return None, None, "Semantic Scholar does not know this DOI"
            raise
        _new, _linked, ids = store.add_records(run_id, [record], first_rank=store.run_size(run_id) + 1)
        row = store.get_records(ids)[0]
    return row, f"DOI:{doi}", None


def snowball(
    store: Store,
    s2: SemanticScholar,
    seeds: Iterable[Any],
    *,
    direction: str = "both",
    max_per_seed: int = 1000,
    label: str | None = None,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    if direction not in ENDPOINTS:
        raise QueryError("direction must be 'backward', 'forward' or 'both'.")
    seeds = list(seeds or [])
    if not seeds:
        raise QueryError("Give at least one seed: a record id from this review, or a DOI.")
    max_per_seed = max(1, min(int(max_per_seed), MAX_PER_SEED))

    run_id = store.start_run(
        kind="snowball",
        source=s2.name,
        label=label,
        params={
            "seeds": [str(seed) for seed in seeds],
            "direction": direction,
            "max_per_seed": max_per_seed,
        },
    )
    results: list[dict[str, Any]] = []
    calls = 0
    error: str | None = None
    out_of_time = False

    for seed in seeds:
        item: dict[str, Any] = {"seed": str(seed)}
        results.append(item)
        if error or out_of_time:
            item["status"] = "not started"
            continue
        try:
            row, paper_id, problem = _resolve(store, s2, seed, run_id)
        except ApiError as err:
            error = err.message
            item["status"] = "not started"
            continue
        if row is not None:
            item["record_id"] = row["id"]
            item["title"] = row["title"]
        if problem:
            item["status"] = problem
            continue

        item["status"] = "done"
        for endpoint in ENDPOINTS[direction]:
            found = unresolved = 0
            offset: int | None = 0
            while offset is not None and found < max_per_seed:
                if deadline is not None and clock() >= deadline:
                    out_of_time = True
                    break
                try:
                    records, offset_next, missing = s2.neighbours(
                        paper_id, endpoint, offset, min(1000, max_per_seed - found)
                    )
                except ApiError as err:
                    if err.kind == "notfound":
                        item["status"] = "Semantic Scholar does not know this paper"
                    else:
                        error = err.message
                    break
                calls += 1
                _new, _linked, ids = store.add_records(
                    run_id, records, first_rank=store.run_size(run_id) + 1
                )
                for record_id in ids:
                    store.add_citation(row["id"], record_id, EDGE[endpoint], run_id)
                store.db.commit()
                found += len(records)
                unresolved += missing
                offset = offset_next
            item[EDGE[endpoint]] = found
            if unresolved:
                item[f"{EDGE[endpoint]}_without_record"] = unresolved
            if offset is not None and found >= max_per_seed:
                item["note"] = f"stopped at max_per_seed={max_per_seed}; there are more"
            if error or out_of_time or item["status"] != "done":
                break
        if out_of_time and item["status"] == "done":
            item["status"] = "stopped at the time limit"
        elif error and item["status"] == "done":
            item["status"] = "stopped by an error"

    finished = not error and not out_of_time
    retrieved = store.run_size(run_id)
    # Counted from the store, so that a seed paper fetched by its DOI is included.
    new_total = store.run_new(run_id)
    store.update_run(
        run_id,
        status="complete" if finished else "partial",
        finished_at=now(),
        retrieved=retrieved,
        new_records=new_total,
        calls=calls,
        error=error,
    )
    result: dict[str, Any] = {
        "run_id": run_id,
        "status": "complete" if finished else "partial",
        "seeds": results,
        "records_found": retrieved,
        "new_records": new_total,
    }
    if error:
        result["error"] = error
    notes = []
    if not finished:
        notes.append("Call snowball again with the seeds that were stopped or not started.")
    if new_total:
        notes.append("Run dedupe to see which of these are new works.")
    if notes:
        result["note"] = " ".join(notes)
    return result
