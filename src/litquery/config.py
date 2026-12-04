"""Where things live on disk."""

from __future__ import annotations

import os
from pathlib import Path

APP = "litquery"
DB_NAME = "litquery.sqlite"
RAW_DIR = "raw"
EXPORT_DIR = "exports"


class ReviewError(Exception):
    """Something is wrong with the review folder or its contents."""


def state_dir() -> Path:
    """Per-user folder for small state such as daily call counts."""
    override = os.environ.get("LITQUERY_STATE_DIR")
    if override:
        path = Path(override)
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / APP
    else:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        path = Path(base) / APP
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_review_dir(review_dir: str | os.PathLike | None) -> Path:
    """The review folder to use: the argument, else LITQUERY_REVIEW_DIR."""
    raw = review_dir or os.environ.get("LITQUERY_REVIEW_DIR")
    if not raw:
        raise ReviewError(
            "No review folder given. Pass review_dir as an absolute path, "
            "or set the LITQUERY_REVIEW_DIR environment variable."
        )
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ReviewError(f"review_dir must be an absolute path, got: {raw}")
    return path
