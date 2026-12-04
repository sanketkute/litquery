"""Test helpers: a fake credential store, a hand-driven clock, and services wired to canned replies.

No test touches the network, the real credential store or folders outside pytest's tmp_path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import httpx

from litquery.http import Http, QuotaBook
from litquery.keys import SERVICE, KeyStore
from litquery.models import Record
from litquery.service import Service


class FakeKeyring:
    """Stands in for the operating system's credential store."""

    def __init__(self, values: dict[tuple[str, str], str] | None = None):
        self.values = dict(values or {})

    def get_password(self, service: str, name: str) -> str | None:
        return self.values.get((service, name))

    def set_password(self, service: str, name: str, value: str) -> None:
        self.values[(service, name)] = value

    def delete_password(self, service: str, name: str) -> None:
        if (service, name) not in self.values:
            raise KeyError(name)
        del self.values[(service, name)]


class Clock:
    """A clock that only moves when something sleeps or a test pushes it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make_keys(**values: str) -> KeyStore:
    backend = FakeKeyring({(SERVICE, name): value for name, value in values.items()})
    return KeyStore(backend=backend, environ={})


def make_http(
    handler: Callable[[httpx.Request], httpx.Response], tmp_path: Path, clock: Clock | None = None
) -> Http:
    clock = clock or Clock()
    return Http(
        transport=httpx.MockTransport(handler),
        quota=QuotaBook(tmp_path / "calls.json"),
        sleep=clock.sleep,
        clock=clock,
    )


def make_service(
    handler: Callable[[httpx.Request], httpx.Response],
    tmp_path: Path,
    clock: Clock | None = None,
    **keys: str,
) -> Service:
    clock = clock or Clock()
    return Service(http=make_http(handler, tmp_path, clock), keys=make_keys(**keys), clock=clock)


def reply(data: Any, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=data, headers=headers)


def record(source: str, source_id: str, title: str, **fields: Any) -> Record:
    return Record(source=source, source_id=source_id, title=title, **fields)
