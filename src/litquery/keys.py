"""API keys: read from the operating system's credential store.

On Windows this is the Credential Manager. Keys are written there by the
``litquery keys`` commands, which ask for each value with hidden input.
An environment variable, when set, takes precedence over the stored key.
Key values are never printed, logged or returned by any tool.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping

SERVICE = "litquery"


class KeyStoreError(Exception):
    """The credential store could not be used."""


@dataclass(frozen=True)
class KeyInfo:
    name: str
    label: str
    env: tuple[str, ...]
    secret: bool = True
    help: str = ""


_ALL = [
    KeyInfo(
        "scopus_api_key",
        "Scopus (Elsevier) API key",
        ("LITQUERY_SCOPUS_API_KEY", "ELSEVIER_API_KEY"),
        help="from dev.elsevier.com",
    ),
    KeyInfo(
        "scopus_insttoken",
        "Elsevier institutional token",
        ("LITQUERY_SCOPUS_INSTTOKEN", "ELSEVIER_INSTTOKEN"),
        help="optional; only needed away from the university network",
    ),
    KeyInfo(
        "ieee_api_key",
        "IEEE Xplore API key",
        ("LITQUERY_IEEE_API_KEY", "IEEE_XPLORE_API_KEY"),
        help="from developer.ieee.org",
    ),
    KeyInfo(
        "wos_api_key",
        "Web of Science Starter API key",
        ("LITQUERY_WOS_API_KEY", "WOS_API_KEY"),
        help="from developer.clarivate.com",
    ),
    KeyInfo(
        "semanticscholar_api_key",
        "Semantic Scholar API key",
        ("LITQUERY_S2_API_KEY", "S2_API_KEY"),
        help="optional; without it the shared public limit applies",
    ),
    KeyInfo(
        "openalex_api_key",
        "OpenAlex API key",
        ("LITQUERY_OPENALEX_API_KEY", "OPENALEX_API_KEY"),
        help="free at openalex.org/settings/api",
    ),
    KeyInfo(
        "core_api_key",
        "CORE API key",
        ("LITQUERY_CORE_API_KEY", "CORE_API_KEY"),
        help="from core.ac.uk",
    ),
    KeyInfo(
        "contact_email",
        "Contact email sent to Crossref",
        ("LITQUERY_CONTACT_EMAIL",),
        secret=False,
        help="optional; Crossref answers faster for clients that identify themselves",
    ),
]
KEYS: dict[str, KeyInfo] = {info.name: info for info in _ALL}


def key_info(name: str) -> KeyInfo:
    try:
        return KEYS[name]
    except KeyError:
        known = ", ".join(KEYS)
        raise KeyStoreError(f"Unknown key name '{name}'. Known names: {known}") from None


class KeyStore:
    """Reads and writes keys. ``backend`` only needs keyring's three functions."""

    def __init__(self, backend: Any = None, environ: Mapping[str, str] | None = None):
        self._backend = backend
        self._environ = os.environ if environ is None else environ

    def _keyring(self) -> Any:
        if self._backend is None:
            try:
                import keyring
            except ImportError as exc:  # pragma: no cover - dependency is declared
                raise KeyStoreError("The 'keyring' package is not installed.") from exc
            self._backend = keyring
        return self._backend

    def _from_env(self, info: KeyInfo) -> tuple[str, str] | None:
        for var in info.env:
            value = self._environ.get(var)
            if value and value.strip():
                return var, value.strip()
        return None

    def get(self, name: str) -> str | None:
        info = key_info(name)
        found = self._from_env(info)
        if found:
            return found[1]
        try:
            value = self._keyring().get_password(SERVICE, name)
        except KeyStoreError:
            raise
        except Exception as exc:  # noqa: BLE001 - backend errors vary by platform
            raise KeyStoreError(
                f"Could not read the credential store ({type(exc).__name__})."
            ) from None
        return value.strip() if value and value.strip() else None

    def where(self, name: str) -> str | None:
        """Where the key comes from, or None when it is not set. Never the value."""
        info = key_info(name)
        found = self._from_env(info)
        if found:
            return f"environment variable {found[0]}"
        try:
            if self._keyring().get_password(SERVICE, name):
                return "credential store"
        except Exception:  # noqa: BLE001
            return None
        return None

    def set(self, name: str, value: str) -> None:
        key_info(name)
        value = (value or "").strip()
        if not value:
            raise KeyStoreError("Refusing to store an empty value.")
        try:
            self._keyring().set_password(SERVICE, name, value)
        except KeyStoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise KeyStoreError(
                f"Could not write to the credential store ({type(exc).__name__})."
            ) from None

    def delete(self, name: str) -> bool:
        key_info(name)
        try:
            self._keyring().delete_password(SERVICE, name)
        except Exception:  # noqa: BLE001 - "not found" differs per backend
            return False
        return True
