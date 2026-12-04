"""Crossref REST API, used only to look up one work by DOI.

Crossref holds what publishers deposit, so many records have no abstract.
It is the last place asked when filling in missing abstracts.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from ..http import ApiError, default_classify, json_of
from ..textnorm import clean_text
from .base import Source

URL = "https://api.crossref.org/works/"
_JATS_TITLE = re.compile(r"<(?:jats:)?title>.*?</(?:jats:)?title>", re.IGNORECASE | re.DOTALL)
CHECK_DOI = "10.1038/nature12373"


def _classify(source: str, response: httpx.Response) -> ApiError | None:
    if response.status_code == 404:  # an unknown DOI is an answer, not a failure
        return None
    return default_classify(source, response)


def clean_abstract(value: Any) -> str | None:
    """Crossref abstracts are JATS XML, often with an 'Abstract' heading."""
    if not value:
        return None
    return clean_text(_JATS_TITLE.sub(" ", str(value)))


class Crossref(Source):
    name = "crossref"
    label = "Crossref"
    role = "lookup"
    about = "Publisher-deposited metadata. Asked for abstracts by DOI; not searched."
    searchable = False
    min_interval = 0.25

    def work(self, doi: str) -> dict[str, Any] | None:
        """The Crossref record for a DOI, or None when Crossref does not know it."""
        params = {}
        email = self.keys.get("contact_email")
        if email:
            params["mailto"] = email
        response = self.http.get(
            self.name,
            URL + quote(doi, safe="/"),
            params=params or None,
            min_interval=self.min_interval,
            classify=_classify,
        )
        if response.status_code == 404:
            return None
        data = json_of(self.name, response)
        message = data.get("message") if isinstance(data, dict) else None
        return message if isinstance(message, dict) else None

    def abstract_by_doi(self, doi: str) -> str | None:
        work = self.work(doi)
        return clean_abstract(work.get("abstract")) if work else None

    def check(self) -> dict[str, Any]:
        try:
            work = self.work(CHECK_DOI)
        except ApiError as err:
            return {"ok": False, "detail": err.message, "kind": err.kind}
        if work is None:
            return {"ok": False, "detail": "a known DOI was not found"}
        return {"ok": True, "detail": "answered a test lookup"}
