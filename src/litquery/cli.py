"""Command line: litquery <command> ...

Every command except 'keys' and 'status' prints its result as JSON, the same
data the MCP tools return. API keys are only ever typed into a hidden prompt.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .config import DB_NAME
from .http import scrub
from .keys import KEYS, KeyStore, KeyStoreError, key_info
from .service import USER_ERRORS, Service


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _review(args: argparse.Namespace) -> str | None:
    """The review folder: --review, else LITQUERY_REVIEW_DIR, else this folder if it holds a review."""
    given = getattr(args, "review", None)
    if given:
        return str(Path(given).expanduser().resolve())
    if os.environ.get("LITQUERY_REVIEW_DIR"):
        return None  # the service reads the variable itself
    if (Path.cwd() / DB_NAME).is_file():
        return str(Path.cwd())
    return None


def _native(args: argparse.Namespace) -> dict[str, str] | None:
    pairs = {}
    for item in getattr(args, "native", None) or []:
        name, sep, text = item.partition("=")
        if not sep or not name.strip() or not text.strip():
            raise SystemExit("--native takes SOURCE=QUERY, for example: --native ieee='(\"Abstract\":rfid)'")
        pairs[name.strip()] = text.strip()
    return pairs or None


def _pairs(values: list[str] | None) -> list[list[int]] | None:
    pairs = []
    for value in values or []:
        parts = [p for p in value.replace(",", " ").split() if p]
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise SystemExit(f"'{value}' is not a pair of record ids such as 12,57")
        pairs.append([int(parts[0]), int(parts[1])])
    return pairs or None


# ------------------------------------------------------------------- keys


def _ask(info: Any) -> str:
    if info.secret:
        return getpass.getpass("  new value (hidden, Enter to skip): ").strip()
    return input("  new value (Enter to skip): ").strip()


def _need_terminal() -> bool:
    if sys.stdin is None or not sys.stdin.isatty():
        print("This command asks for keys with a hidden prompt and needs an interactive terminal.", file=sys.stderr)
        return False
    return True


def _print_keys(store: KeyStore) -> None:
    for info in KEYS.values():
        where = store.where(info.name)
        state = f"stored ({where})" if where else "not stored"
        print(f"  {info.name:<26} {state:<46} {info.label}")


def cmd_keys_list(args: argparse.Namespace) -> int:
    print("Key values are never shown.\n")
    _print_keys(KeyStore())
    return 0


def cmd_keys_set(args: argparse.Namespace) -> int:
    info = key_info(args.name)
    if not _need_terminal():
        return 1
    print(f"{info.label} [{info.name}]" + (f" ({info.help})" if info.help else ""))
    value = _ask(info)
    if not value:
        print("  nothing entered; nothing changed")
        return 0
    KeyStore().set(info.name, value)
    print("  stored")
    return 0


def cmd_keys_delete(args: argparse.Namespace) -> int:
    key_info(args.name)
    removed = KeyStore().delete(args.name)
    print("removed" if removed else "there was nothing stored under this name")
    return 0


def cmd_keys_setup(args: argparse.Namespace) -> int:
    if not _need_terminal():
        return 1
    store = KeyStore()
    print(
        "Keys are kept in this computer's credential store (on Windows: Credential Manager,\n"
        "under the name 'litquery'). Paste each key and press Enter; what you paste is not\n"
        "shown. Press Enter alone to skip a key or to keep the one already stored.\n"
    )
    changed = 0
    for info in KEYS.values():
        where = store.where(info.name)
        print(f"{info.label} [{info.name}]" + (f" ({info.help})" if info.help else ""))
        print(f"  now: {'stored (' + where + ')' if where else 'not stored'}")
        value = _ask(info)
        if value:
            store.set(info.name, value)
            changed += 1
            print("  stored")
        else:
            print("  skipped")
        print()
    print(f"{changed} value(s) stored.\n")
    if args.no_check:
        print("Check them with: litquery status --check")
        return 0
    print("Checking each service with one small request ...\n")
    _print_status(Service(keys=store).status(check=True))
    return 0


# ----------------------------------------------------------------- status


def _print_status(data: dict[str, Any]) -> None:
    print(f"litquery {data['version']}\n")
    print("Keys (values are never shown)")
    for key in data["keys"]:
        state = f"stored ({key['read_from']})" if key["stored"] else "not stored"
        print(f"  {key['name']:<26} {state:<46} {key['what']}")
    print("\nSources")
    for source in data["sources"]:
        if source.get("problem"):
            state = "problem: " + source["problem"]
        elif source.get("ready"):
            state = "ready" if source.get("has_key") or not source.get("key") else "ready (no key: shared public limits)"
        else:
            state = "needs a key"
        calls = f"calls today: {source['calls_today']}"
        if source.get("daily_limit"):
            calls += f" of {source['daily_limit']}"
        print(f"  {source['label']:<18} {source['role']:<7} {state:<40} {calls}")
        check = source.get("check")
        if check:
            print(f"      {'OK' if check.get('ok') else 'FAILED'}: {check.get('detail')}")
    review = data.get("review")
    if review:
        print("\nReview")
        if review.get("problem"):
            print(f"  {review['problem']}")
        else:
            unique = review["unique_records"]
            print(f"  {review['name']}  ({review['folder']})")
            print(
                f"  records: {review['records']}, unique: {'not yet deduplicated' if unique is None else unique}, "
                f"with abstract: {review['with_abstract']}, runs: {review['runs']}"
            )


def cmd_status(args: argparse.Namespace) -> int:
    data = Service().status(check=args.check, review_dir=_review(args))
    if args.json:
        _print_json(data)
    else:
        _print_status(data)
    return 0


# --------------------------------------------------------------- commands


def cmd_init(args: argparse.Namespace) -> int:
    path = str(Path(args.folder).expanduser().resolve())
    _print_json(Service().init_review(path, args.name))
    return 0


def cmd_count(args: argparse.Namespace) -> int:
    _print_json(
        Service().count(
            query=args.query, sources=args.sources, fields=args.fields, year_from=args.year_from,
            year_to=args.year_to, native=_native(args), review_dir=_review(args),
        )
    )
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    _print_json(
        Service().preview(
            query=args.query, source=args.source, n=args.n, fields=args.fields,
            year_from=args.year_from, year_to=args.year_to, native=_native(args),
            review_dir=_review(args),
        )
    )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    _print_json(
        Service().run_search(
            review_dir=_review(args), query=args.query, sources=args.sources, fields=args.fields,
            year_from=args.year_from, year_to=args.year_to, native=_native(args), label=args.label,
            max_records=args.max_records, max_seconds=args.max_seconds, resume_run_ids=args.resume,
        )
    )
    return 0


def cmd_dedupe(args: argparse.Namespace) -> int:
    _print_json(
        Service().dedupe(_review(args), merge=_pairs(args.merge), keep_apart=_pairs(args.keep_apart))
    )
    return 0


def cmd_fill(args: argparse.Namespace) -> int:
    _print_json(
        Service().fill_abstracts(
            _review(args), providers=args.providers, retry=args.retry, max_seconds=args.max_seconds
        )
    )
    return 0


def cmd_snowball(args: argparse.Namespace) -> int:
    _print_json(
        Service().snowball(
            _review(args), seeds=args.seeds, direction=args.direction, max_per_seed=args.max_per_seed,
            label=args.label, max_seconds=args.max_seconds,
        )
    )
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    has_abstract = True if args.with_abstract else False if args.without_abstract else None
    _print_json(
        Service().find(
            _review(args), text=args.text, source=args.source, run_id=args.run, year_from=args.year_from,
            year_to=args.year_to, has_abstract=has_abstract, unique_only=args.unique, limit=args.limit,
            offset=args.offset, sample=args.sample, ids=args.ids, full=args.full,
        )
    )
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    path = str(Path(args.file).expanduser().resolve())
    _print_json(
        Service().import_file(
            _review(args), path=path, source_name=args.source_name, query=args.query,
            searched_on=args.searched_on, label=args.label, fmt=args.format,
        )
    )
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    _print_json(Service().export(_review(args), fmt=args.format, scope=args.scope, filename=args.filename))
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    _print_json(Service().search_log(_review(args), write_files=args.write, include_counts=args.counts))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import main as serve

    serve()
    return 0


# ----------------------------------------------------------------- parser


def _add_review(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-r", "--review", metavar="FOLDER",
        help="review folder (default: LITQUERY_REVIEW_DIR, else the current folder if it holds a review)",
    )


def _add_search(parser: argparse.ArgumentParser, many: bool = True) -> None:
    parser.add_argument("query", nargs="?", help='search string, e.g. \'"digital twin" AND (simulat* OR model*)\'')
    if many:
        parser.add_argument("-s", "--sources", help="comma-separated: scopus,wos,ieee,semanticscholar,openalex,core (default: main databases with a key)")
    else:
        parser.add_argument("-s", "--source", required=True, help="one of scopus, wos, ieee, semanticscholar, openalex, core")
    parser.add_argument("--fields", default="tak", choices=["tak", "title_abs", "title"], help="where to search: title+abstract+keywords (default), title+abstract, title")
    parser.add_argument("--from", dest="year_from", type=int, metavar="YEAR", help="first publication year")
    parser.add_argument("--to", dest="year_to", type=int, metavar="YEAR", help="last publication year")
    parser.add_argument("--native", action="append", metavar="SOURCE=QUERY", help="send this source its own syntax unchanged (repeatable)")
    _add_review(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="litquery",
        description="Search academic literature in Scopus, Web of Science, IEEE Xplore and open indexes with one "
        "search string, and keep the records and a log of every search in a review folder.",
    )
    parser.add_argument("--version", action="version", version=f"litquery {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    keys = sub.add_parser("keys", help="store, list or remove API keys")
    keys_sub = keys.add_subparsers(dest="keys_command", metavar="action")
    p = keys_sub.add_parser("setup", help="ask for every key in turn (hidden input), then check them")
    p.add_argument("--no-check", action="store_true", help="do not contact the services afterwards")
    p.set_defaults(func=cmd_keys_setup)
    p = keys_sub.add_parser("set", help="store one key (hidden input)")
    p.add_argument("name", choices=list(KEYS), metavar="NAME", help=", ".join(KEYS))
    p.set_defaults(func=cmd_keys_set)
    p = keys_sub.add_parser("list", help="show which keys are stored (never their values)")
    p.set_defaults(func=cmd_keys_list)
    p = keys_sub.add_parser("delete", help="remove one stored key")
    p.add_argument("name", choices=list(KEYS), metavar="NAME")
    p.set_defaults(func=cmd_keys_delete)
    keys.set_defaults(func=lambda args: keys.print_help() or 2)

    p = sub.add_parser("status", help="keys, sources, today's call counts and the review")
    p.add_argument("--check", action="store_true", help="contact each service with one small request")
    p.add_argument("--json", action="store_true", help="print JSON")
    _add_review(p)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("init", help="create a review folder")
    p.add_argument("folder", help="folder for this review (created if missing)")
    p.add_argument("--name", help="name of the review")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("count", help="hit counts per database, nothing downloaded")
    _add_search(p)
    p.set_defaults(func=cmd_count)

    p = sub.add_parser("preview", help="first few records of a search from one database")
    _add_search(p, many=False)
    p.add_argument("-n", type=int, default=5, help="how many records (1-25)")
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("run", help="download all records of a search into the review")
    _add_search(p)
    p.add_argument("--label", help="a name for this run in the search log")
    p.add_argument("--max-records", type=int, default=5000, help="refuse searches with more hits than this (default 5000)")
    p.add_argument("--max-seconds", type=float, help="stop after this long; continue with --resume")
    p.add_argument("--resume", type=int, nargs="+", metavar="RUN", help="continue unfinished runs (or try failed ones again) instead of starting new ones")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("dedupe", help="group records that are the same work")
    p.add_argument("--merge", action="append", metavar="A,B", help="decide that two records are the same work (repeatable)")
    p.add_argument("--keep-apart", action="append", metavar="A,B", help="decide that two records are different works (repeatable)")
    _add_review(p)
    p.set_defaults(func=cmd_dedupe)

    p = sub.add_parser("fill-abstracts", help="fetch missing abstracts by DOI")
    p.add_argument("--providers", help="comma-separated: semanticscholar,openalex,crossref (default: all, in this order)")
    p.add_argument("--retry", action="store_true", help="ask again for DOIs that had no abstract last time")
    p.add_argument("--max-seconds", type=float, help="stop after this long; run again to continue")
    _add_review(p)
    p.set_defaults(func=cmd_fill)

    p = sub.add_parser("snowball", help="follow citations of seed papers (Semantic Scholar)")
    p.add_argument("seeds", nargs="+", help="record ids from the review, or DOIs")
    p.add_argument("--direction", default="both", choices=["backward", "forward", "both"], help="backward: what the seed cites; forward: what cites the seed")
    p.add_argument("--max-per-seed", type=int, default=1000)
    p.add_argument("--label")
    p.add_argument("--max-seconds", type=float)
    _add_review(p)
    p.set_defaults(func=cmd_snowball)

    p = sub.add_parser("find", help="look at records in the review")
    p.add_argument("text", nargs="?", help='text to look for in title, abstract and keywords: words, "phrases", AND/OR/NOT, prefix*')
    p.add_argument("--source")
    p.add_argument("--run", type=int, help="only records returned by this run")
    p.add_argument("--from", dest="year_from", type=int, metavar="YEAR")
    p.add_argument("--to", dest="year_to", type=int, metavar="YEAR")
    abstract = p.add_mutually_exclusive_group()
    abstract.add_argument("--with-abstract", action="store_true", help="only records that have an abstract")
    abstract.add_argument("--without-abstract", action="store_true", help="only records that have none")
    p.add_argument("--unique", action="store_true", help="one record per work (after dedupe)")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--sample", action="store_true", help="random order")
    p.add_argument("--ids", type=int, nargs="+", help="these record ids")
    p.add_argument("--full", action="store_true", help="full abstracts and all fields")
    _add_review(p)
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("import", help="add a RIS or BibTeX file exported by hand (ACM, Google Scholar, ...)")
    p.add_argument("file")
    p.add_argument("--source-name", default="import", help="where the file comes from, e.g. acm")
    p.add_argument("--query", help="the search string used on the website, for the search log")
    p.add_argument("--searched-on", metavar="DATE", help="the day the website search was run")
    p.add_argument("--label")
    p.add_argument("--format", choices=["ris", "bibtex"], help="default: decided from the file")
    _add_review(p)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("export", help="write records to exports/ as RIS, BibTeX or CSV")
    p.add_argument("--format", default="ris", choices=["ris", "bibtex", "csv"])
    p.add_argument("--scope", default="unique", help="unique (default), all, or a run id")
    p.add_argument("--filename")
    _add_review(p)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("log", help="the search log of the review")
    p.add_argument("--write", action="store_true", help="also write search-log.md and search-log.csv to exports/")
    p.add_argument("--counts", action="store_true", help="include the hit counts tried while tuning")
    _add_review(p)
    p.set_defaults(func=cmd_log)

    p = sub.add_parser("serve", help="run the MCP server (what Claude starts)")
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    if func is not cmd_serve:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            except (AttributeError, ValueError):
                pass
    try:
        return int(func(args) or 0)
    except USER_ERRORS as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except KeyStoreError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    except sqlite3.Error as err:
        print(
            f"Error: the review store could not be used ({err}). If another litquery command "
            "is running on this review, wait for it to finish and try again.",
            file=sys.stderr,
        )
        return 1
    except OSError as err:
        print(f"Error: a file or folder could not be used: {scrub(str(err))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
