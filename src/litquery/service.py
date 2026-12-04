"""Everything the tool can do, as plain methods that take and return plain data.

The command line and the MCP server are thin wrappers around Service, so both
behave the same. Nothing here prints, and no method returns a key value.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import __version__, enrich, exporters, importers
from . import dedupe as dedupe_mod
from . import snowball as snowball_mod
from .config import EXPORT_DIR, RAW_DIR, ReviewError, resolve_review_dir
from .http import ApiError, Http, scrub
from .keys import KEYS, KeyStore, KeyStoreError
from .models import Record, Translation
from .query import QueryError, canonical, parse
from .sources import FIELD_LABELS, MAIN_SOURCES, SEARCHABLE, Source, build_sources
from .sources.base import check_fields, check_years
from .store import Store, now, public_record
from .textnorm import clean_abstract, clean_text, normalize_doi, shorten

# What the wrappers show to the person as a plain message instead of a traceback.
USER_ERRORS = (QueryError, ReviewError, ApiError, KeyStoreError, importers.ImportFormatError)

ALIASES = {
    "s2": "semanticscholar",
    "semantic_scholar": "semanticscholar",
    "semantic-scholar": "semanticscholar",
    "web_of_science": "wos",
    "web-of-science": "wos",
    "webofscience": "wos",
    "ieeexplore": "ieee",
    "ieee_xplore": "ieee",
    "ieee-xplore": "ieee",
    "xplore": "ieee",
    "open_alex": "openalex",
}
# A run stopped by one of these can be continued later.
RESUMABLE = {"quota", "rate", "network", "server"}
UNFINISHED = ("queued", "running", "partial")
DEFAULT_MAX_RECORDS = 5000
MAX_IMPORT_BYTES = 100 * 1024 * 1024
_NAME_OK = re.compile(r"[^a-z0-9_-]+")


def _message(err: Exception) -> str:
    return err.message if isinstance(err, ApiError) else str(err)


def _file_problem(doing: str, path: Path, err: OSError) -> ReviewError:
    reason = err.strerror or type(err).__name__
    return ReviewError(
        f"Could not {doing} {path} ({reason}). If the file is open in another program, "
        "such as Excel, close it there and try again."
    )


def _years_label(year_from: int | None, year_to: int | None) -> str | None:
    if year_from is None and year_to is None:
        return None
    if year_from is not None and year_to is not None:
        return f"{year_from}-{year_to}"
    return f"from {year_from}" if year_from is not None else f"up to {year_to}"


def _brief(rec: Record) -> dict[str, Any]:
    """A record straight from a source, shortened for showing."""
    authors = [a for a in (clean_text(a) for a in rec.authors) if a]
    abstract = clean_abstract(rec.abstract)
    return {
        "title": clean_text(rec.title),
        "authors": authors if len(authors) <= 3 else authors[:3] + ["et al."],
        "year": rec.year,
        "venue": clean_text(rec.venue),
        "doi": normalize_doi(rec.doi),
        "doc_type": clean_text(rec.doc_type),
        "abstract": shorten(abstract, 400),
    }


def _run_summary(run: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "run_id": run["id"],
        "source": run["source"],
        "status": run["status"],
        "hits_reported": run["total_reported"],
        "retrieved": run["retrieved"],
        "new_records": run["new_records"],
        "native_query": run["native_query"],
    }
    if run.get("label"):
        out["label"] = run["label"]
    if run.get("warnings"):
        out["warnings"] = run["warnings"]
    if run.get("error"):
        out["error"] = run["error"]
    return out


def _slug(text: str | None) -> str:
    slug = _NAME_OK.sub("-", (text or "").lower()).strip("-")
    return slug[:40] or "review"


class Service:
    def __init__(
        self,
        http: Http | None = None,
        keys: KeyStore | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.http = http or Http()
        self.keys = keys or KeyStore()
        self.sources: dict[str, Source] = build_sources(self.http, self.keys)
        self._clock = clock

    def close(self) -> None:
        self.http.close()

    # -------------------------------------------------------------- helpers

    @contextmanager
    def _review(self, review_dir: str | None) -> Iterator[Store]:
        store = Store.open(resolve_review_dir(review_dir))
        try:
            yield store
        finally:
            store.close()

    def _optional_review(self, review_dir: str | None) -> Store | None:
        """The review store when one is known. Counting and previewing work without it."""
        if review_dir:
            return Store.open(resolve_review_dir(review_dir))
        try:
            path = resolve_review_dir(None)
        except ReviewError:
            return None
        return Store.open(path) if Store.exists(path) else None

    def _deadline(self, max_seconds: float | None) -> float | None:
        return self._clock() + float(max_seconds) if max_seconds else None

    def _ready_main(self) -> list[str]:
        ready = [name for name in MAIN_SOURCES if self.sources[name].configured()]
        if not ready:
            raise QueryError(
                "No main database has an API key stored yet. Store the keys with "
                "'litquery keys setup', or name the sources to use, for example ['openalex']."
            )
        return ready

    def _source_names(self, sources: Any, default: Callable[[], list[str]]) -> list[str]:
        if sources is None or sources == [] or sources == "":
            return default()
        if isinstance(sources, str):
            sources = [part for part in re.split(r"[,;\s]+", sources) if part]
        names: list[str] = []
        for raw in sources:
            name = str(raw).strip().lower()
            name = ALIASES.get(name, name)
            if name == "main":
                picked = self._ready_main()
            elif name == "all":
                picked = [n for n in SEARCHABLE if self.sources[n].configured()]
            elif name not in self.sources:
                raise QueryError(f"Unknown source '{raw}'. Known sources: {', '.join(SEARCHABLE)}.")
            elif not self.sources[name].searchable:
                raise QueryError(
                    f"{self.sources[name].label} cannot be searched; it is only asked for abstracts."
                )
            else:
                picked = [name]
            names.extend(n for n in picked if n not in names)
        return names

    def _plan(
        self,
        query: str | None,
        names: list[str],
        fields: str,
        year_from: int | None,
        year_to: int | None,
        native: Any,
    ) -> tuple[str | None, list[str], list[dict[str, Any]]]:
        """Translate the search for each source. Returns (neutral form, warnings, plans)."""
        check_fields(fields)
        check_years(year_from, year_to)
        given: dict[str, str] = {}
        if isinstance(native, str):
            if len(names) != 1:
                raise QueryError("A native query must say which source it is for, e.g. {'ieee': '...'}.")
            native = {names[0]: native}
        for key, text in (native or {}).items():
            name = ALIASES.get(str(key).strip().lower(), str(key).strip().lower())
            if name not in self.sources:
                raise QueryError(f"Unknown source '{key}' in native. Known sources: {', '.join(SEARCHABLE)}.")
            if text and str(text).strip():
                given[name] = str(text)
        node = None
        warnings: list[str] = []
        shown: str | None = None
        if query and query.strip():
            node, warnings = parse(query)
            shown = canonical(node)
        elif not given:
            raise QueryError("Give a search string (query), or a native query for each source.")
        unused = [name for name in given if name not in names]
        if unused:
            warnings = warnings + [
                f"A native query was given for {', '.join(unused)}, which is not among the "
                "sources of this search, so it was not used."
            ]
        plans: list[dict[str, Any]] = []
        for name in names:
            source = self.sources[name]
            plan: dict[str, Any] = {"source": name, "native_given": name in given}
            try:
                if name in given:
                    plan["translation"] = source.native(given[name], year_from=year_from, year_to=year_to)
                elif node is None:
                    raise QueryError("no search string was given for this source.")
                else:
                    plan["translation"] = source.translate(
                        node, fields=fields, year_from=year_from, year_to=year_to
                    )
            except QueryError as err:
                plan["error"] = str(err)
            plans.append(plan)
        return shown, warnings, plans

    @staticmethod
    def _describe(tr: Translation) -> dict[str, Any]:
        out: dict[str, Any] = {"native_query": tr.native}
        if tr.params:
            out["request"] = tr.params
        if tr.warnings:
            out["warnings"] = tr.warnings
        if tr.approximate:
            out["approximate"] = True
        return out

    @staticmethod
    def _settings(
        plan: dict[str, Any], fields: str, year_from: int | None, year_to: int | None
    ) -> dict[str, Any]:
        tr: Translation = plan["translation"]
        return {
            "fields": None if plan["native_given"] else fields,
            "year_from": year_from,
            "year_to": year_to,
            "request": tr.params,
            "native_given": plan["native_given"],
            "approximate": tr.approximate,
        }

    # --------------------------------------------------------------- status

    def status(self, check: bool = False, review_dir: str | None = None) -> dict[str, Any]:
        keys = []
        for info in KEYS.values():
            where = self.keys.where(info.name)
            keys.append(
                {
                    "name": info.name,
                    "what": info.label,
                    "stored": bool(where),
                    "read_from": where,
                    "note": info.help,
                }
            )
        sources = []
        for source in self.sources.values():
            item: dict[str, Any] = {
                "name": source.name,
                "label": source.label,
                "role": source.role,
                "about": source.about,
                "key": source.key_name,
                "key_required": source.key_required,
            }
            try:
                item["has_key"] = bool(source.key()) if source.key_name else None
                item["ready"] = source.configured()
            except KeyStoreError as err:
                item["ready"] = False
                item["problem"] = str(err)
            # The check comes first, so that its own request is part of today's count.
            checked = source.check() if check and item.get("ready") else None
            usage = self.http.quota.snapshot(source.name)
            item["calls_today"] = usage.pop("calls", 0)
            usage.pop("day", None)
            if source.daily_limit:
                item["daily_limit"] = source.daily_limit
            if usage:
                item["last_reported_by_service"] = usage
            if checked is not None:
                item["check"] = checked
            sources.append(item)
        out: dict[str, Any] = {"version": __version__, "keys": keys, "sources": sources}
        try:
            store = self._optional_review(review_dir)
        except ReviewError as err:
            out["review"] = {"problem": str(err)}
        else:
            if store is not None:
                try:
                    out["review"] = store.stats()
                finally:
                    store.close()
        return out

    def init_review(self, review_dir: str | None = None, name: str | None = None) -> dict[str, Any]:
        path = resolve_review_dir(review_dir)
        existed = Store.exists(path)
        store = Store.create(path, name)
        try:
            stats = store.stats()
        finally:
            store.close()
        stats["created"] = not existed
        stats["raw_responses"] = str(path / RAW_DIR)
        stats["exports"] = str(path / EXPORT_DIR)
        return stats

    # ---------------------------------------------------------------- count

    def count(
        self,
        query: str | None = None,
        sources: Any = None,
        fields: str = "tak",
        year_from: int | None = None,
        year_to: int | None = None,
        native: Any = None,
        review_dir: str | None = None,
    ) -> dict[str, Any]:
        """Hit counts per source, without downloading records."""
        names = self._source_names(sources, self._ready_main)
        shown, warnings, plans = self._plan(query, names, fields, year_from, year_to, native)
        store = self._optional_review(review_dir)
        results = []
        try:
            for plan in plans:
                source = self.sources[plan["source"]]
                item: dict[str, Any] = {"source": source.name}
                tr: Translation | None = plan.get("translation")
                if tr is None:
                    item["error"] = plan["error"]
                else:
                    item.update(self._describe(tr))
                    try:
                        item["hits"] = source.count(tr)
                    except (ApiError, KeyStoreError) as err:
                        item["error"] = _message(err)
                    if store is not None:
                        store.log_probe(
                            source=source.name,
                            query=shown,
                            native_query=tr.native,
                            params=self._settings(plan, fields, year_from, year_to),
                            total=item.get("hits"),
                            error=item.get("error"),
                        )
                results.append(item)
        finally:
            if store is not None:
                store.close()
        out: dict[str, Any] = {
            "query": shown,
            "searched_in": FIELD_LABELS[fields],
            "years": _years_label(year_from, year_to),
            "results": results,
            "logged_in_review": store is not None,
        }
        if warnings:
            out["warnings"] = warnings
        return out

    def preview(
        self,
        query: str | None = None,
        source: str = "scopus",
        n: int = 5,
        fields: str = "tak",
        year_from: int | None = None,
        year_to: int | None = None,
        native: Any = None,
        review_dir: str | None = None,
    ) -> dict[str, Any]:
        """The first few records a search returns from one source. Nothing is stored."""
        names = self._source_names([source], list)
        n = max(1, min(int(n), 25))
        shown, warnings, plans = self._plan(query, names, fields, year_from, year_to, native)
        plan = plans[0]
        if "error" in plan:
            raise QueryError(plan["error"])
        src = self.sources[names[0]]
        tr: Translation = plan["translation"]
        page = src.fetch(tr, None, size=max(n, 5), relevance=True)
        store = self._optional_review(review_dir)
        if store is not None:
            try:
                store.log_probe(
                    source=src.name,
                    query=shown,
                    native_query=tr.native,
                    params=self._settings(plan, fields, year_from, year_to),
                    total=page.total,
                )
            finally:
                store.close()
        out: dict[str, Any] = {"source": src.name, "query": shown, **self._describe(tr)}
        out["warnings"] = warnings + tr.warnings + page.warnings
        if not out["warnings"]:
            del out["warnings"]
        out["hits"] = page.total
        out["records"] = [_brief(rec) for rec in page.records[:n]]
        return out

    # ------------------------------------------------------------------ run

    def run_search(
        self,
        review_dir: str | None = None,
        query: str | None = None,
        sources: Any = None,
        fields: str = "tak",
        year_from: int | None = None,
        year_to: int | None = None,
        native: Any = None,
        label: str | None = None,
        max_records: int | None = DEFAULT_MAX_RECORDS,
        max_seconds: float | None = None,
        resume_run_ids: Iterable[int] | None = None,
    ) -> dict[str, Any]:
        """Download every record of a search into the review, one run per source.

        A run that hits the time limit or a quota stays 'partial' and continues
        when its id is passed back in resume_run_ids.
        """
        deadline = self._deadline(max_seconds)
        results: list[dict[str, Any]] = []
        shown: str | None = None
        with self._review(review_dir) as store:
            run_ids: list[int] = []
            # Naming a failed run asks for another try from where it stopped.
            may_continue = UNFINISHED + ("failed",) if resume_run_ids else UNFINISHED
            if resume_run_ids:
                for run_id in resume_run_ids:
                    run = store.get_run(int(run_id))
                    if run["kind"] != "search":
                        raise ReviewError(f"Run {run_id} is not a search run and cannot be continued.")
                    if run["id"] not in run_ids:
                        run_ids.append(run["id"])
            else:
                names = self._source_names(sources, self._ready_main)
                shown, warnings, plans = self._plan(query, names, fields, year_from, year_to, native)
                if max_records is not None:
                    max_records = max(1, int(max_records))
                for plan in plans:
                    source = self.sources[plan["source"]]
                    tr: Translation | None = plan.get("translation")
                    if tr is None:
                        results.append({"source": source.name, "status": "not_run", "error": plan["error"]})
                        continue
                    if not source.configured():
                        results.append(
                            {
                                "source": source.name,
                                "status": "not_run",
                                "error": f"no API key stored (key name: {source.key_name}).",
                            }
                        )
                        continue
                    settings = self._settings(plan, fields, year_from, year_to)
                    settings["max_records"] = max_records
                    run_id = store.start_run(
                        kind="search",
                        source=source.name,
                        label=label,
                        query=shown,
                        native_query=tr.native,
                        params=settings,
                        warnings=warnings + tr.warnings,
                    )
                    store.update_run(run_id, status="queued")
                    run_ids.append(run_id)

            started = False
            for run_id in run_ids:
                run = store.get_run(run_id)
                out_of_time = deadline is not None and self._clock() >= deadline
                if run["status"] in may_continue and not (started and out_of_time):
                    self._advance(store, run, deadline)
                    started = True
                    run = store.get_run(run_id)
                results.append(_run_summary(run))

        out: dict[str, Any] = {"runs": results}
        if shown:
            out["query"] = shown
        unfinished = [r["run_id"] for r in results if r.get("status") in UNFINISHED]
        if unfinished:
            out["unfinished_run_ids"] = unfinished
            out["next_step"] = (
                f"Call run_search again with resume_run_ids={unfinished} to continue. "
                "Nothing is lost in between."
            )
        elif any(r.get("new_records") for r in results):
            out["next_step"] = "New records were added: run dedupe, then fill_abstracts."
        return out

    def _advance(self, store: Store, run: dict[str, Any], deadline: float | None) -> None:
        """Fetch pages for one run until it is done, capped, out of time or stopped by an error."""
        source = self.sources[run["source"]]
        settings = run["params"]
        tr = Translation(native=run["native_query"] or "", params=dict(settings.get("request") or {}))
        run_id = run["id"]
        state = run["cursor"]
        total = run["total_reported"]
        calls = run["calls"]
        new_total = run["new_records"]
        warnings = list(run["warnings"])
        max_records = settings.get("max_records")
        store.update_run(run_id, status="running", error=None)
        status = "partial"
        error: str | None = None
        try:
            while True:
                first_page = state is None
                page = source.fetch(tr, state)
                calls += 1
                if page.total is not None and (total is None or first_page):
                    total = page.total
                if first_page and max_records and total is not None and total > max_records:
                    warnings.append(
                        f"The search matches {total} records, more than max_records={max_records}, "
                        "so nothing was downloaded. Narrow the search, or raise max_records if all "
                        "of them are wanted."
                    )
                    status = "too_many"
                    break
                if not self._save_raw(store, run_id, calls, page.raw):
                    note = "The raw replies could not be saved to the review folder."
                    if note not in warnings:
                        warnings.append(note)
                # The records and the run's progress are committed together (by update_run),
                # so a crash in between cannot leave them out of step.
                store.add_records(
                    run_id, page.records, first_rank=store.run_size(run_id) + 1, commit=False
                )
                new_total = store.run_new(run_id)
                retrieved = store.run_size(run_id)
                for note in page.warnings:
                    if note not in warnings:
                        warnings.append(note)
                state = page.next_state
                store.update_run(
                    run_id,
                    total_reported=total,
                    retrieved=retrieved,
                    new_records=new_total,
                    calls=calls,
                    cursor=state,
                    warnings=warnings,
                )
                if state is None:
                    status = "complete"
                    break
                if max_records and retrieved >= max_records:
                    status = "capped"
                    warnings.append(f"Stopped at max_records={max_records}; the search has more.")
                    break
                if deadline is not None and self._clock() >= deadline:
                    break
        except ApiError as err:
            error = err.message
            # A download that already made progress and is then refused (key removed, VPN
            # dropped) can be continued once that is put right.
            underway = state is not None and err.kind in ("auth", "entitlement")
            status = "partial" if err.kind in RESUMABLE or underway else "failed"
        except KeyStoreError as err:
            error = str(err)
            status = "partial" if state is not None else "failed"
        except Exception as exc:  # noqa: BLE001 - whatever happens, the run must not stay "running"
            store.db.rollback()
            error = scrub(f"unexpected problem ({type(exc).__name__}): {exc}")[:300]
            status = "failed"

        retrieved = store.run_size(run_id)
        new_total = store.run_new(run_id)
        if status == "complete" and total is not None and retrieved != total:
            warnings.append(f"The database reported {total} records; {retrieved} were retrieved.")
        changes: dict[str, Any] = {
            "status": status,
            "error": error,
            "warnings": warnings,
            "total_reported": total,
            "calls": calls,
            "retrieved": retrieved,
            "new_records": new_total,
        }
        if status != "partial":
            changes["finished_at"] = now()
        store.update_run(run_id, **changes)

    @staticmethod
    def _save_raw(store: Store, run_id: int, page_no: int, raw: Any) -> bool:
        """Keep the service's reply as it came, for later checking."""
        if raw is None:
            return True
        folder = store.review_dir / RAW_DIR / f"run-{run_id:04d}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"page-{page_no:04d}.json"
            # scrub: should a service ever echo the key in its reply, it still never reaches the disk
            path.write_text(scrub(json.dumps(raw, ensure_ascii=False)), encoding="utf-8")
        except OSError:
            return False
        return True

    # ------------------------------------------------------- after a search

    def dedupe(
        self,
        review_dir: str | None = None,
        merge: Iterable[Iterable[int]] | None = None,
        keep_apart: Iterable[Iterable[int]] | None = None,
    ) -> dict[str, Any]:
        with self._review(review_dir) as store:
            decided = 0
            if merge or keep_apart:
                decided = dedupe_mod.record_decisions(store, merge, keep_apart)
            result = dedupe_mod.dedupe(store)
        if decided:
            result["decisions_recorded"] = decided
        return result

    def fill_abstracts(
        self,
        review_dir: str | None = None,
        providers: Any = None,
        retry: bool = False,
        max_seconds: float | None = None,
    ) -> dict[str, Any]:
        if isinstance(providers, str):
            providers = [part for part in re.split(r"[,;\s]+", providers) if part]
        chosen = [ALIASES.get(str(p).lower(), str(p).lower()) for p in providers] if providers else None
        with self._review(review_dir) as store:
            return enrich.fill_abstracts(
                store,
                self.sources,
                providers=chosen,
                retry=retry,
                deadline=self._deadline(max_seconds),
                clock=self._clock,
            )

    def snowball(
        self,
        review_dir: str | None = None,
        seeds: Iterable[Any] | None = None,
        direction: str = "both",
        max_per_seed: int = 1000,
        label: str | None = None,
        max_seconds: float | None = None,
    ) -> dict[str, Any]:
        if isinstance(seeds, (str, int)):
            seeds = [seeds]
        with self._review(review_dir) as store:
            return snowball_mod.snowball(
                store,
                self.sources["semanticscholar"],  # type: ignore[arg-type]
                seeds or [],
                direction=direction,
                max_per_seed=max_per_seed,
                label=label,
                deadline=self._deadline(max_seconds),
                clock=self._clock,
            )

    def find(
        self,
        review_dir: str | None = None,
        text: str | None = None,
        source: str | None = None,
        run_id: int | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        has_abstract: bool | None = None,
        unique_only: bool = False,
        limit: int = 20,
        offset: int = 0,
        sample: bool = False,
        ids: Iterable[int] | None = None,
        full: bool = False,
    ) -> dict[str, Any]:
        """Look at records already in the review."""
        limit = max(1, min(int(limit), 20 if full else 50))
        offset = max(0, int(offset))
        if source:
            source = ALIASES.get(source.strip().lower(), source.strip().lower())
        with self._review(review_dir) as store:
            total, rows, note = store.find(
                text=text.strip() if text else None,
                ids=[int(i) for i in ids] if ids else None,
                source=source or None,
                run_id=run_id,
                year_from=year_from,
                year_to=year_to,
                has_abstract=has_abstract,
                unique_only=unique_only,
                limit=limit,
                offset=offset,
                sample=sample,
            )
            stale = store.get_meta("dedupe_stale", "0") == "1" or not store.get_meta("dedupe_at")
        out: dict[str, Any] = {
            "total": total,
            "showing": len(rows),
            "offset": offset,
            "records": [public_record(row, full=full) for row in rows],
        }
        notes = [note] if note else []
        if unique_only and stale:
            notes.append("Duplicates have not been removed since records were last added; run dedupe first.")
        if notes:
            out["note"] = " ".join(notes)
        return out

    # ------------------------------------------------------ import / export

    def import_file(
        self,
        review_dir: str | None = None,
        path: str | None = None,
        source_name: str = "import",
        query: str | None = None,
        searched_on: str | None = None,
        label: str | None = None,
        fmt: str | None = None,
    ) -> dict[str, Any]:
        """Add records from a RIS or BibTeX file downloaded by hand (for databases without an API)."""
        if not path:
            raise ReviewError("Give the path of the RIS or BibTeX file to import.")
        file = Path(path).expanduser()
        if not file.is_absolute():
            raise ReviewError(f"The file path must be absolute, got: {path}")
        if not file.is_file():
            raise ReviewError(f"There is no file at {file}")
        if file.stat().st_size > MAX_IMPORT_BYTES:
            raise ReviewError("The file is larger than 100 MB; split it before importing.")
        name = _NAME_OK.sub("_", source_name.strip().lower()).strip("_") or "import"
        if name in self.sources:
            name += "_file"  # keep hand-made exports apart from records fetched through the API
        if fmt:
            fmt = {"bib": "bibtex"}.get(fmt.strip().lower(), fmt.strip().lower())
        try:
            used_format, records = importers.load_file(file, name, fmt)
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
        except OSError as err:
            raise _file_problem("read", file, err) from None
        with self._review(review_dir) as store:
            run_id = store.start_run(
                kind="import",
                source=name,
                label=label,
                query=query,
                params={
                    "file": str(file),
                    "format": used_format,
                    "sha256": digest,
                    "searched_on": searched_on,
                    "records_in_file": len(records),
                },
            )
            new, linked, _ids = store.add_records(run_id, records)
            store.update_run(
                run_id,
                status="complete",
                finished_at=now(),
                total_reported=len(records),
                retrieved=linked,
                new_records=new,
            )
        out: dict[str, Any] = {
            "run_id": run_id,
            "source": name,
            "format": used_format,
            "records_in_file": len(records),
            "stored": linked,
            "new_records": new,
            "with_doi": sum(1 for r in records if normalize_doi(r.doi)),
            "with_abstract": sum(1 for r in records if clean_abstract(r.abstract)),
        }
        if linked < len(records):
            out["note"] = f"{len(records) - linked} entries in the file were repeats of others in it."
        if not query:
            out["reminder"] = (
                "No search string was recorded for this import. For the search log, pass the "
                "string that was used on the website as 'query' and the date as 'searched_on'."
            )
        return out

    def export(
        self,
        review_dir: str | None = None,
        fmt: str = "ris",
        scope: str | int = "unique",
        filename: str | None = None,
    ) -> dict[str, Any]:
        """Write records to exports/ as RIS, BibTeX or CSV."""
        fmt = {"bib": "bibtex"}.get(str(fmt).strip().lower(), str(fmt).strip().lower())
        if fmt not in exporters.FORMATS:
            raise ReviewError(f"Unknown format '{fmt}'. Choose from: {', '.join(exporters.FORMATS)}.")
        notes = []
        with self._review(review_dir) as store:
            scope_text = str(scope).strip().lower()
            if scope_text.startswith("run"):
                scope_text = scope_text[3:].strip(" :#")
            if scope_text == "unique":
                stale = store.get_meta("dedupe_stale", "0") == "1" or not store.get_meta("dedupe_at")
                if stale:
                    done = dedupe_mod.dedupe(store)
                    notes.append(
                        f"Duplicates were removed first ({done['duplicates_removed']} of "
                        f"{done['records']} records)."
                    )
            elif scope_text.isdigit():
                store.get_run(int(scope_text))
            elif scope_text != "all":
                raise ReviewError("scope must be 'unique', 'all' or a run id.")
            rows = store.export_rows(scope_text)
            if not rows:
                raise ReviewError("There are no records to export for this scope.")
            ext = exporters.EXTENSIONS[fmt]
            if filename:
                name = Path(filename).name
                if not name.lower().endswith(ext):
                    name += ext
            else:
                stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
                what = f"run{scope_text}" if scope_text.isdigit() else scope_text
                name = f"{_slug(store.get_meta('name'))}-{what}-{stamp}{ext}"
            folder = store.review_dir / EXPORT_DIR
            target = folder / name
            try:
                folder.mkdir(exist_ok=True)
                written = exporters.write_export(rows, fmt, target)
            except OSError as err:
                raise _file_problem("write", target, err) from None
            without_abstract = sum(1 for row in rows if not row.get("abstract"))
        out: dict[str, Any] = {
            "file": str(target),
            "format": fmt,
            "scope": "run " + scope_text if scope_text.isdigit() else scope_text,
            "records": written,
            "without_abstract": without_abstract,
        }
        if notes:
            out["note"] = " ".join(notes)
        return out

    # ------------------------------------------------------------------ log

    def search_log(
        self,
        review_dir: str | None = None,
        write_files: bool = False,
        include_counts: bool = False,
    ) -> dict[str, Any]:
        """Every search run, import and citation chase of this review, for reporting."""
        with self._review(review_dir) as store:
            runs = store.list_runs()
            stats = store.stats()
            probes = store.list_probes() if include_counts or write_files else []
            entries = [self._log_entry(run) for run in runs]
            out: dict[str, Any] = {
                "review": stats["name"],
                "runs": entries,
                "totals": {
                    "records": stats["records"],
                    "unique_records": stats["unique_records"],
                    "with_abstract": stats["with_abstract"],
                    "by_source": stats["by_source"],
                    "deduplicated_at": stats["deduplicated_at"],
                },
            }
            if stats["new_records_since_dedupe"]:
                out["note"] = "Records were added since duplicates were last removed; run dedupe for current totals."
            if include_counts:
                out["counts_tried"] = [
                    {
                        "at": p["at"],
                        "source": p["source"],
                        "query": p["query"],
                        "native_query": p["native_query"],
                        "hits": p["total"],
                        "error": p["error"],
                    }
                    for p in probes
                ]
            if write_files:
                try:
                    out["files"] = self._write_log(store, entries, probes, stats)
                except OSError as err:
                    raise _file_problem("write", store.review_dir / EXPORT_DIR / "search-log", err) from None
        return out

    @staticmethod
    def _log_entry(run: dict[str, Any]) -> dict[str, Any]:
        settings = run["params"] or {}
        entry: dict[str, Any] = {
            "run_id": run["id"],
            "kind": run["kind"],
            "source": run["source"],
            "label": run["label"],
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
            "status": run["status"],
            "query": run["query"],
            "native_query": run["native_query"],
            "settings": {k: v for k, v in settings.items() if v not in (None, {}, [], False)},
            "hits_reported": run["total_reported"],
            "retrieved": run["retrieved"],
            "new_records": run["new_records"],
        }
        if run["warnings"]:
            entry["notes"] = run["warnings"]
        if run["error"]:
            entry["error"] = run["error"]
        return entry

    def _write_log(
        self,
        store: Store,
        entries: list[dict[str, Any]],
        probes: list[dict[str, Any]],
        stats: dict[str, Any],
    ) -> list[str]:
        folder = store.review_dir / EXPORT_DIR
        folder.mkdir(exist_ok=True)
        labels = {name: source.label for name, source in self.sources.items()}

        def label_of(name: str) -> str:
            return labels.get(name, name)

        csv_path = folder / "search-log.csv"
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                ["run", "kind", "source", "label", "started_utc", "finished_utc", "status",
                 "search_string", "sent_to_database_as", "settings", "hits_reported",
                 "retrieved", "new_records", "notes", "error"]
            )
            for e in entries:
                writer.writerow(
                    [e["run_id"], e["kind"], label_of(e["source"]), e["label"] or "", e["started_at"],
                     e["finished_at"] or "", e["status"], e["query"] or "", e["native_query"] or "",
                     json.dumps(e["settings"], ensure_ascii=False), e["hits_reported"],
                     e["retrieved"], e["new_records"], " | ".join(e.get("notes", [])),
                     e.get("error", "")]
                )

        lines = [
            f"# Search log: {stats['name']}",
            "",
            f"Written {now()} by litquery {__version__}. Times are in UTC.",
            "",
            "## Totals",
            "",
            f"- Records in the review: {stats['records']}",
        ]
        if stats["unique_records"] is not None:
            removed = stats["records"] - stats["unique_records"]
            lines.append(
                f"- After removing duplicates: {stats['unique_records']} ({removed} removed, "
                f"last done {stats['deduplicated_at']})"
            )
            if stats["new_records_since_dedupe"]:
                lines.append("- Records were added since then, so the number above is out of date.")
        else:
            lines.append("- Duplicates have not been removed yet.")
        lines.append(f"- Records with an abstract: {stats['with_abstract']}")
        lines += ["", "| Source | Records | With abstract |", "| --- | ---: | ---: |"]
        for name, numbers in stats["by_source"].items():
            lines.append(f"| {label_of(name)} | {numbers['records']} | {numbers['with_abstract']} |")
        lines += [
            "",
            "## Runs",
            "",
            "| Run | Date | Source | Kind | Hits reported | Retrieved | New | Status |",
            "| ---: | --- | --- | --- | ---: | ---: | ---: | --- |",
        ]
        for e in entries:
            hits = "" if e["hits_reported"] is None else e["hits_reported"]
            lines.append(
                f"| {e['run_id']} | {e['started_at'][:10]} | {label_of(e['source'])} | {e['kind']} | "
                f"{hits} | {e['retrieved']} | {e['new_records']} | {e['status']} |"
            )
        for e in entries:
            lines += ["", f"### Run {e['run_id']}: {label_of(e['source'])}, {e['started_at'][:10]}", ""]
            if e["label"]:
                lines.append(f"- Label: {e['label']}")
            if e["query"]:
                lines += ["- Search string:", "", "  ```", f"  {e['query']}", "  ```"]
            if e["native_query"]:
                lines += ["- Sent to the database as:", "", "  ```", f"  {e['native_query']}", "  ```"]
            if e["settings"]:
                lines.append(f"- Settings: `{json.dumps(e['settings'], ensure_ascii=False)}`")
            lines.append(
                f"- Hits reported: {e['hits_reported']}; retrieved: {e['retrieved']}; "
                f"new to the review: {e['new_records']}; status: {e['status']}"
            )
            for note in e.get("notes", []):
                lines.append(f"- Note: {note}")
            if e.get("error"):
                lines.append(f"- Error: {e['error']}")
        if probes:
            lines += [
                "",
                "## Counts tried while developing the search string",
                "",
                "| When | Source | Hits | Sent to the database as |",
                "| --- | --- | ---: | --- |",
            ]
            for p in probes:
                hits = p["total"] if p["total"] is not None else (p["error"] or "")
                sent = (p["native_query"] or "").replace("|", "\\|")
                lines.append(f"| {p['at']} | {label_of(p['source'])} | {hits} | `{sent}` |")
        md_path = folder / "search-log.md"
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [str(md_path), str(csv_path)]
