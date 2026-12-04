"""MCP server: the same operations as the command line, offered to Claude as tools.

It talks over standard input and output, so nothing in this process may print
to standard output. Each tool hands the work to Service in a worker thread;
calls run one at a time so that request pacing and the review store stay
consistent.
"""

from __future__ import annotations

import sqlite3
import threading
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .http import scrub
from .service import DEFAULT_MAX_RECORDS, USER_ERRORS, Service

INSTRUCTIONS = """\
litquery searches academic literature through publisher APIs and open indexes with one search string, and keeps the records in a review folder on this computer. It serves a quick look at what exists on a topic as well as a full systematic review with a search log that can be reported.

Usual order: status, init_review, count (adjust the search string until the numbers are sensible), preview, run_search, dedupe, fill_abstracts, export. search_log gives the record of every search for the methods section.

- review_dir is the absolute path of the review folder. Ask the user where the review should live; do not invent a folder.
- Search strings use one neutral syntax: AND, OR, NOT in capitals, "quoted phrases", brackets, and * at the end of a word. Each database gets its own translation, returned as native_query. To send a database its own syntax unchanged, pass native={"<source>": "<query>"}.
- Sources: scopus, wos, ieee are the main databases. semanticscholar, openalex and core are open indexes for extra coverage. ACM Digital Library and Google Scholar have no API: the user exports RIS or BibTeX from the website and import_file adds it.
- Result sets stay on disk. Tools return counts, short samples and file paths.
- When run_search returns unfinished_run_ids, call it again with resume_run_ids to continue.
- Pass warnings and 'approximate' translations on to the user: they say where a database was searched differently from what the search string asks.
- API keys are in the operating system's credential store. No tool can read or return them. The user stores them by running 'litquery keys setup' in a terminal.
"""

server = MCPServer(
    name="litquery",
    title="Literature search",
    description="Search Scopus, Web of Science, IEEE Xplore and open indexes with one search string, and keep the records and a log of every search.",
    instructions=INSTRUCTIONS,
    version=__version__,
    log_level="WARNING",
)

_service: Service | None = None
_lock = threading.Lock()


def _get_service() -> Service:
    global _service
    if _service is None:
        _service = Service()
    return _service


async def _call(method: str, **kwargs: Any) -> dict[str, Any]:
    def work() -> dict[str, Any]:
        with _lock:
            return getattr(_get_service(), method)(**kwargs)

    try:
        return await anyio.to_thread.run_sync(work)
    except USER_ERRORS as err:
        raise ToolError(str(err)) from None
    except sqlite3.Error as err:
        raise ToolError(
            f"The review store could not be used ({err}). If another litquery command is "
            "running on this review, wait for it to finish and try again."
        ) from None
    except OSError as err:
        raise ToolError(f"A file or folder could not be used: {scrub(str(err))}") from None


READS_WEB = ToolAnnotations(read_only_hint=True, open_world_hint=True)
READS_DISK = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITES_REVIEW = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
WRITES_LOCAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

ReviewDir = Annotated[
    str | None,
    Field(
        description="Absolute path of the review folder. May be left out only if the server was "
        "started with a default folder (LITQUERY_REVIEW_DIR)."
    ),
]
Query = Annotated[
    str | None,
    Field(
        description='Search string in the neutral syntax, e.g. ("digital twin" OR "cyber-physical '
        'system") AND (simulat* OR model*) NOT healthcare. Operators in capitals.'
    ),
]
Sources = Annotated[
    list[str] | None,
    Field(
        description="Which sources: scopus, wos, ieee, semanticscholar, openalex, core. Also "
        "'main' (the main databases that have a key) or 'all'. Default: main."
    ),
]
Fields = Annotated[
    str,
    Field(
        description="Where to search: 'tak' = title, abstract and keywords (default), "
        "'title_abs' = title and abstract, 'title' = title only."
    ),
]
YearFrom = Annotated[int | None, Field(description="First publication year to include.")]
YearTo = Annotated[int | None, Field(description="Last publication year to include.")]
Native = Annotated[
    dict[str, str] | None,
    Field(
        description="Queries in a database's own syntax, by source name, sent unchanged instead of "
        'the translation, e.g. {"scopus": "TITLE-ABS-KEY(...)"}. For openalex this is the value of '
        "the filter parameter."
    ),
]
MaxSeconds = Annotated[
    int,
    Field(ge=5, le=600, description="Stop after about this many seconds and return what is done so far."),
]


@server.tool(
    name="status",
    title="Keys, sources and review at a glance",
    description="Shows which API keys are stored (never their values), which sources are ready, how "
    "many calls were made today, and a summary of the review if a folder is given. With check=true "
    "each ready source is contacted with one small request to confirm that it answers; for Scopus "
    "this also tells whether abstracts are available from the current network.",
    annotations=READS_WEB,
)
async def status(
    check: Annotated[bool, Field(description="Contact each ready source with one small request.")] = False,
    review_dir: ReviewDir = None,
) -> dict[str, Any]:
    return await _call("status", check=check, review_dir=review_dir)


@server.tool(
    name="init_review",
    title="Create a review folder",
    description="Creates the folder for one literature review or search project: a record store (litquery.sqlite), raw/ for "
    "the databases' original replies and exports/ for files. Safe to call on an existing review.",
    annotations=WRITES_LOCAL,
)
async def init_review(
    review_dir: Annotated[str, Field(description="Absolute path of the folder to create or reuse.")],
    name: Annotated[str | None, Field(description="Name of the review, used in file names and the search log.")] = None,
) -> dict[str, Any]:
    return await _call("init_review", review_dir=review_dir, name=name)


@server.tool(
    name="count",
    title="Hit counts per database",
    description="Translates a search string for each source and returns how many records each "
    "reports, without downloading anything. Use it to develop the search string. Returns the "
    "translation sent to each database (native_query) and any warnings about differences. Counts "
    "are written to the review's log of tried searches when a review folder is known.",
    annotations=READS_WEB,
)
async def count(
    query: Query = None,
    sources: Sources = None,
    fields: Fields = "tak",
    year_from: YearFrom = None,
    year_to: YearTo = None,
    native: Native = None,
    review_dir: ReviewDir = None,
) -> dict[str, Any]:
    return await _call(
        "count", query=query, sources=sources, fields=fields, year_from=year_from,
        year_to=year_to, native=native, review_dir=review_dir,
    )


@server.tool(
    name="preview",
    title="First records of a search",
    description="Returns the first few records one source gives for a search (title, authors, year, "
    "venue, DOI, start of the abstract) and the total. Nothing is stored. Use it to judge whether a "
    "search string finds the right kind of paper.",
    annotations=READS_WEB,
)
async def preview(
    source: Annotated[str, Field(description="One of scopus, wos, ieee, semanticscholar, openalex, core.")],
    query: Query = None,
    n: Annotated[int, Field(ge=1, le=25, description="How many records to show.")] = 5,
    fields: Fields = "tak",
    year_from: YearFrom = None,
    year_to: YearTo = None,
    native: Native = None,
    review_dir: ReviewDir = None,
) -> dict[str, Any]:
    return await _call(
        "preview", query=query, source=source, n=n, fields=fields, year_from=year_from,
        year_to=year_to, native=native, review_dir=review_dir,
    )


@server.tool(
    name="run_search",
    title="Download a search into the review",
    description="Runs a search on each source and stores every record in the review, one logged run "
    "per source, keeping the databases' original replies in raw/. A search that reports more than "
    "max_records hits is refused without downloading, so that a too-broad string does not use up "
    "an API allowance. Large downloads take several calls: when the result lists "
    "unfinished_run_ids, call again with only review_dir and resume_run_ids.",
    annotations=WRITES_REVIEW,
)
async def run_search(
    review_dir: ReviewDir = None,
    query: Query = None,
    sources: Sources = None,
    fields: Fields = "tak",
    year_from: YearFrom = None,
    year_to: YearTo = None,
    native: Native = None,
    label: Annotated[str | None, Field(description="A name for these runs in the search log, e.g. 'final search'.")] = None,
    max_records: Annotated[int, Field(ge=1, description="Refuse a source whose search reports more hits than this.")] = DEFAULT_MAX_RECORDS,
    max_seconds: MaxSeconds = 50,
    resume_run_ids: Annotated[
        list[int] | None,
        Field(description="Continue these unfinished runs (or try failed ones again) instead of starting new ones. The other search settings are then ignored."),
    ] = None,
) -> dict[str, Any]:
    return await _call(
        "run_search", review_dir=review_dir, query=query, sources=sources, fields=fields,
        year_from=year_from, year_to=year_to, native=native, label=label,
        max_records=max_records, max_seconds=max_seconds, resume_run_ids=resume_run_ids,
    )


@server.tool(
    name="dedupe",
    title="Remove duplicates",
    description="Groups records that describe the same work: same DOI, or the same or nearly the "
    "same title with a shared author and matching year. Records with different DOIs, or without "
    "author names to compare, are never merged automatically; such pairs and other near matches "
    "are returned as possible duplicates (all of them in exports/possible-duplicates.csv). "
    "Decisions about pairs can be passed in merge and keep_apart; they are remembered and a "
    "decided pair is not listed again. Returns the numbers for a PRISMA flow diagram.",
    annotations=WRITES_LOCAL,
)
async def dedupe(
    review_dir: ReviewDir = None,
    merge: Annotated[list[list[int]] | None, Field(description="Pairs of record ids that are the same work, e.g. [[12, 57]].")] = None,
    keep_apart: Annotated[list[list[int]] | None, Field(description="Pairs of record ids that are different works.")] = None,
) -> dict[str, Any]:
    return await _call("dedupe", review_dir=review_dir, merge=merge, keep_apart=keep_apart)


@server.tool(
    name="fill_abstracts",
    title="Fetch missing abstracts",
    description="Fills in abstracts for records that came without one (Web of Science never sends "
    "them; Scopus only on the university network). Takes them from another record of the same work "
    "in the review, then by DOI from Semantic Scholar, OpenAlex and Crossref. Each abstract keeps a "
    "note of where it came from. Call again if it stops at the time limit.",
    annotations=WRITES_REVIEW,
)
async def fill_abstracts(
    review_dir: ReviewDir = None,
    providers: Annotated[list[str] | None, Field(description="Subset and order of semanticscholar, openalex, crossref. Default: all three.")] = None,
    retry: Annotated[bool, Field(description="Ask again for DOIs that had no abstract last time.")] = False,
    max_seconds: MaxSeconds = 50,
) -> dict[str, Any]:
    return await _call(
        "fill_abstracts", review_dir=review_dir, providers=providers, retry=retry, max_seconds=max_seconds
    )


@server.tool(
    name="snowball",
    title="Follow citations of seed papers",
    description="Citation chasing through Semantic Scholar. For each seed paper it stores the papers "
    "the seed cites (backward) and the papers that cite the seed (forward) as records in the "
    "review, and remembers which seed led to which record. Seeds are record ids from this review "
    "or DOIs.",
    annotations=WRITES_REVIEW,
)
async def snowball(
    seeds: Annotated[list[str | int], Field(description="Record ids from the review, or DOIs.")],
    review_dir: ReviewDir = None,
    direction: Annotated[str, Field(description="'backward', 'forward' or 'both'.")] = "both",
    max_per_seed: Annotated[int, Field(ge=1, le=9000, description="Most papers to take per seed and direction.")] = 1000,
    label: Annotated[str | None, Field(description="A name for this run in the search log.")] = None,
    max_seconds: MaxSeconds = 50,
) -> dict[str, Any]:
    return await _call(
        "snowball", review_dir=review_dir, seeds=seeds, direction=direction,
        max_per_seed=max_per_seed, label=label, max_seconds=max_seconds,
    )


@server.tool(
    name="find",
    title="Look at records in the review",
    description="Lists records stored in the review, filtered by text (words, \"phrases\", AND/OR/NOT, "
    "brackets, prefix*; matched in title, abstract and keywords), source, run, year or whether an abstract is "
    "present. Returns short records by default; full=true gives whole abstracts and all fields. "
    "sample=true returns a random selection, useful for spot checks.",
    annotations=READS_DISK,
)
async def find(
    review_dir: ReviewDir = None,
    text: Annotated[str | None, Field(description='Text to look for. Several words must all be present; "quoted phrases", AND, OR, NOT in capitals, brackets and prefix* work as in search strings.')] = None,
    source: Annotated[str | None, Field(description="Only records from this source.")] = None,
    run_id: Annotated[int | None, Field(description="Only records returned by this run.")] = None,
    year_from: YearFrom = None,
    year_to: YearTo = None,
    has_abstract: Annotated[bool | None, Field(description="true: only with abstract; false: only without.")] = None,
    unique_only: Annotated[bool, Field(description="One record per work (after dedupe).")] = False,
    limit: Annotated[int, Field(ge=1, le=50, description="Most records to return (20 at most with full=true).")] = 20,
    offset: Annotated[int, Field(ge=0, description="Skip this many matches.")] = 0,
    sample: Annotated[bool, Field(description="Random order instead of stored order.")] = False,
    ids: Annotated[list[int] | None, Field(description="Only these record ids.")] = None,
    full: Annotated[bool, Field(description="Whole abstracts and all fields.")] = False,
) -> dict[str, Any]:
    return await _call(
        "find", review_dir=review_dir, text=text, source=source, run_id=run_id, year_from=year_from,
        year_to=year_to, has_abstract=has_abstract, unique_only=unique_only, limit=limit,
        offset=offset, sample=sample, ids=ids, full=full,
    )


@server.tool(
    name="import_file",
    title="Add a RIS or BibTeX file",
    description="Adds records from a file the user exported by hand from a database without an API "
    "(ACM Digital Library, Google Scholar through Publish or Perish, and others). Logged as a run. "
    "Pass the search string used on the website and the date, so the search log is complete. "
    "Importing the same file twice does not create duplicates.",
    annotations=WRITES_LOCAL,
)
async def import_file(
    path: Annotated[str, Field(description="Absolute path of the .ris or .bib file.")],
    review_dir: ReviewDir = None,
    source_name: Annotated[str, Field(description="Where the file comes from, e.g. 'acm' or 'google_scholar'.")] = "import",
    query: Annotated[str | None, Field(description="The search string that was used on the website.")] = None,
    searched_on: Annotated[str | None, Field(description="The day the website search was run, e.g. 2026-12-04.")] = None,
    label: Annotated[str | None, Field(description="A name for this run in the search log.")] = None,
    format: Annotated[str | None, Field(description="'ris' or 'bibtex'. Default: decided from the file.")] = None,
) -> dict[str, Any]:
    return await _call(
        "import_file", review_dir=review_dir, path=path, source_name=source_name, query=query,
        searched_on=searched_on, label=label, fmt=format,
    )


@server.tool(
    name="export",
    title="Write records to a file",
    description="Writes records to the review's exports/ folder as RIS (for Zotero, EndNote, Rayyan, "
    "Covidence), BibTeX or CSV, and returns the file path. scope 'unique' gives one record per "
    "work, with gaps filled from its duplicates, and removes duplicates first if that is not up "
    "to date.",
    annotations=WRITES_LOCAL,
)
async def export(
    review_dir: ReviewDir = None,
    format: Annotated[str, Field(description="'ris', 'bibtex' or 'csv'.")] = "ris",
    scope: Annotated[str | int, Field(description="'unique' (default), 'all', or a run id.")] = "unique",
    filename: Annotated[str | None, Field(description="File name inside exports/. Default: built from review name, scope and time.")] = None,
) -> dict[str, Any]:
    return await _call("export", review_dir=review_dir, fmt=format, scope=scope, filename=filename)


@server.tool(
    name="search_log",
    title="Record of all searches",
    description="Returns every search run, import and citation chase of the review: date, source, "
    "search string, the exact query sent, settings, hits reported, records retrieved and new. With "
    "write_files=true it also writes search-log.md and search-log.csv to exports/ for the methods "
    "section or appendix.",
    annotations=WRITES_LOCAL,
)
async def search_log(
    review_dir: ReviewDir = None,
    write_files: Annotated[bool, Field(description="Also write search-log.md and search-log.csv.")] = False,
    include_counts: Annotated[bool, Field(description="Include the hit counts tried while developing the search string.")] = False,
) -> dict[str, Any]:
    return await _call(
        "search_log", review_dir=review_dir, write_files=write_files, include_counts=include_counts
    )


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
