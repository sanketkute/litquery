"""One HTTP client for every source: pacing, retries, call counts, safe errors.

Error messages are built here from the status code and a short piece of the
reply. Request URLs are never put into messages, because some services take
the API key as a URL parameter. Known key values are also blanked out.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx

from . import __version__
from .config import state_dir

USER_AGENT = f"litquery/{__version__} (local literature review tool)"
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")

# Every key value this process has sent to a service. Held in memory only, so
# that scrub() can blank them out of anything about to be shown or written.
_SENT_SECRETS: set[str] = set()


def redact(text: str, secrets: Iterable[str | None]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return text


def remember_secrets(secrets: Iterable[str | None]) -> None:
    for secret in secrets:
        if secret and len(secret) >= 4:
            _SENT_SECRETS.add(secret)


def scrub(text: str) -> str:
    """The text with every key value used so far blanked out."""
    return redact(text, sorted(_SENT_SECRETS, key=len, reverse=True))


class ApiError(Exception):
    """A source refused or failed a request.

    kind is one of: auth, entitlement, quota, rate, query, server, network, notfound, error.
    The message is scrubbed of key values, wherever the error is raised.
    """

    def __init__(self, source: str, message: str, *, status: int | None = None, kind: str = "error"):
        message = scrub(message)
        super().__init__(message)
        self.source = source
        self.message = message
        self.status = status
        self.kind = kind

    def __str__(self) -> str:
        return f"{self.source}: {self.message}"


def body_snippet(response: httpx.Response, limit: int = 300) -> str:
    try:
        text = response.text
    except Exception:  # noqa: BLE001
        return ""
    text = _WS.sub(" ", _TAG.sub(" ", text)).strip()
    return scrub(text)[:limit]  # scrub before cutting, or a key cut in half would slip through


def default_classify(source: str, response: httpx.Response) -> ApiError | None:
    status = response.status_code
    if status < 400:
        return None
    if status == 401:
        kind = "auth"
    elif status == 403:
        kind = "entitlement"
    elif status == 429:
        kind = "rate"
    elif status in (400, 404, 405, 413, 414, 422):
        kind = "query"
    elif status >= 500:
        kind = "server"
    else:
        kind = "error"
    return ApiError(source, f"HTTP {status}: {body_snippet(response)}", status=status, kind=kind)


def json_of(source: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise ApiError(
            source,
            f"the reply was not JSON: {body_snippet(response, 200)}",
            status=response.status_code,
            kind="server",
        ) from None


class QuotaBook:
    """Calls made per source per day (UTC), kept in a small JSON file.

    The file is read again before every use, because the MCP server and the
    command line can be running at the same time and both count into it.
    """

    def __init__(self, path: Path | None = None, today: Callable[[], str] | None = None):
        self._path = path
        self._today = today or (lambda: dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"))
        self._data: dict[str, dict[str, Any]] = {}
        # Calls counted here that could not be written to the file yet: {source: (day, calls)}.
        # They are added to whatever the file says, so a file that cannot be written never
        # makes the daily limit forget what this process has already used.
        self._unsaved: dict[str, tuple[str, int]] = {}

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = state_dir() / "calls.json"
        return self._path

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError):
            return self._data  # unreadable just now: what was last known already has the unsaved calls
        if not isinstance(data, dict):
            data = {}
        for source, (day, calls) in self._unsaved.items():
            entry = data.get(source)
            if not isinstance(entry, dict) or entry.get("day") != day:
                entry = data[source] = {"day": day, "calls": 0}
            entry["calls"] = int(entry.get("calls", 0)) + calls
        self._data = data
        return data

    def _save(self) -> bool:
        try:
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            return False  # call counting must never break a search
        self._unsaved.clear()
        return True

    def _entry(self, source: str) -> dict[str, Any]:
        data = self._load()
        entry = data.get(source)
        if not isinstance(entry, dict):
            entry = data[source] = {}
        if entry.get("day") != self._today():
            entry.clear()
            entry.update({"day": self._today(), "calls": 0})
        return entry

    def used(self, source: str) -> int:
        return int(self._entry(source).get("calls", 0))

    def check(self, source: str, daily_limit: int | None) -> None:
        if daily_limit is not None and self.used(source) >= daily_limit:
            raise ApiError(
                source,
                f"today's allowance of {daily_limit} calls is used up; it resets tomorrow (UTC).",
                kind="quota",
            )

    def add(self, source: str, calls: int = 1) -> None:
        entry = self._entry(source)
        entry["calls"] = int(entry.get("calls", 0)) + calls
        if not self._save():
            day, waiting = self._unsaved.get(source, (entry["day"], 0))
            self._unsaved[source] = (entry["day"], (waiting if day == entry["day"] else 0) + calls)

    def note(self, source: str, **info: Any) -> None:
        """Remember what the service itself reported (remaining calls, reset time)."""
        entry = self._entry(source)
        entry.update({k: v for k, v in info.items() if v is not None})
        self._save()

    def snapshot(self, source: str) -> dict[str, Any]:
        return dict(self._entry(source))


def _retry_after(response: httpx.Response | None) -> float | None:
    if response is None:
        return None
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, min(float(value), 60.0))
    except ValueError:
        return None


class Http:
    RETRY_KINDS = {"rate", "server", "network"}

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        quota: QuotaBook | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_attempts: int = 4,
    ):
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        self.quota = quota or QuotaBook()
        self._sleep = sleep
        self._clock = clock
        self._last: dict[str, float] = {}
        self.max_attempts = max_attempts

    def close(self) -> None:
        self._client.close()

    def _pace(self, source: str, min_interval: float) -> None:
        last = self._last.get(source)
        if last is not None and min_interval > 0:
            wait = last + min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last[source] = self._clock()

    def request(
        self,
        source: str,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        min_interval: float = 0.0,
        daily_limit: int | None = None,
        classify: Callable[[str, httpx.Response], ApiError | None] | None = None,
        secrets: Iterable[str | None] = (),
    ) -> httpx.Response:
        classify = classify or default_classify
        secrets = [s for s in secrets if s]
        remember_secrets(secrets)
        attempt = 0
        while True:
            attempt += 1
            self.quota.check(source, daily_limit)
            self._pace(source, min_interval)
            response: httpx.Response | None = None
            try:
                response = self._client.request(
                    method, url, params=params, headers=headers, json=json_body
                )
            except httpx.HTTPError as exc:
                error: ApiError | None = ApiError(
                    source, f"network problem ({type(exc).__name__})", kind="network"
                )
            else:
                self.quota.add(source)
                error = classify(source, response)
                if error is None:
                    return response
            error.message = redact(error.message, secrets)
            if error.kind in self.RETRY_KINDS and attempt < self.max_attempts:
                delay = _retry_after(response)
                if delay is None:
                    delay = float(min(2**attempt, 30))
                self._sleep(delay)
                continue
            raise error

    def get(self, source: str, url: str, **kwargs: Any) -> httpx.Response:
        return self.request(source, "GET", url, **kwargs)

    def post(self, source: str, url: str, **kwargs: Any) -> httpx.Response:
        return self.request(source, "POST", url, **kwargs)
