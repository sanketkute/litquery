from __future__ import annotations

import pytest

from helpers import FakeKeyring
from litquery.keys import KEYS, SERVICE, KeyStore, KeyStoreError, key_info

SECRET = "s3cr3t-value-123"


class BrokenKeyring:
    """A credential store that fails on every call, with the secret in its message."""

    def get_password(self, service, name):
        raise RuntimeError(f"backend exploded while reading {SECRET}")

    def set_password(self, service, name, value):
        raise RuntimeError(f"backend refused to store {value}")

    def delete_password(self, service, name):
        raise RuntimeError("backend exploded")


def store_with(stored: dict[str, str] | None = None, env: dict[str, str] | None = None) -> KeyStore:
    backend = FakeKeyring({(SERVICE, name): value for name, value in (stored or {}).items()})
    return KeyStore(backend=backend, environ=env or {})


# -------------------------------------------------------------------- get


def test_get_reads_the_stored_key():
    assert store_with({"scopus_api_key": SECRET}).get("scopus_api_key") == SECRET


def test_get_returns_none_when_nothing_is_set():
    assert store_with().get("scopus_api_key") is None


def test_environment_variable_takes_precedence_over_stored_key():
    keys = store_with({"scopus_api_key": "stored"}, {"LITQUERY_SCOPUS_API_KEY": "from-env"})
    assert keys.get("scopus_api_key") == "from-env"


def test_alias_environment_variable_is_used():
    keys = store_with({"scopus_api_key": "stored"}, {"ELSEVIER_API_KEY": "alias"})
    assert keys.get("scopus_api_key") == "alias"


def test_aliases_are_tried_in_order():
    env = {"ELSEVIER_API_KEY": "second"}
    assert store_with(env=env).get("scopus_api_key") == "second"
    env["LITQUERY_SCOPUS_API_KEY"] = "first"
    assert store_with(env=env).get("scopus_api_key") == "first"


def test_blank_environment_variable_falls_through_to_the_next_alias():
    env = {"LITQUERY_SCOPUS_API_KEY": "   ", "ELSEVIER_API_KEY": "alias"}
    assert store_with(env=env).get("scopus_api_key") == "alias"


def test_blank_environment_variable_falls_through_to_the_stored_key():
    keys = store_with({"wos_api_key": "stored"}, {"LITQUERY_WOS_API_KEY": ""})
    assert keys.get("wos_api_key") == "stored"


def test_environment_value_is_stripped():
    assert store_with(env={"WOS_API_KEY": "  abc \n"}).get("wos_api_key") == "abc"


def test_stored_value_is_stripped():
    assert store_with({"wos_api_key": "  abc \n"}).get("wos_api_key") == "abc"


def test_blank_stored_value_counts_as_not_set():
    assert store_with({"wos_api_key": "   "}).get("wos_api_key") is None


def test_get_unknown_name_raises_and_lists_known_names():
    with pytest.raises(KeyStoreError) as info:
        store_with().get("nope")
    assert "nope" in str(info.value)
    assert "scopus_api_key" in str(info.value)


def test_get_backend_error_becomes_keystore_error_without_secret():
    keys = KeyStore(backend=BrokenKeyring(), environ={})
    with pytest.raises(KeyStoreError) as info:
        keys.get("scopus_api_key")
    assert SECRET not in str(info.value)
    assert "RuntimeError" in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_get_from_environment_does_not_touch_a_broken_backend():
    keys = KeyStore(backend=BrokenKeyring(), environ={"WOS_API_KEY": "abc"})
    assert keys.get("wos_api_key") == "abc"


def test_keystore_uses_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("LITQUERY_CORE_API_KEY", "core-from-env")
    assert KeyStore(backend=FakeKeyring()).get("core_api_key") == "core-from-env"


# ------------------------------------------------------------------ where


def test_where_names_the_environment_variable_not_the_value():
    keys = store_with(env={"ELSEVIER_API_KEY": SECRET})
    place = keys.where("scopus_api_key")
    assert place == "environment variable ELSEVIER_API_KEY"
    assert SECRET not in place


def test_where_reports_the_credential_store_not_the_value():
    place = store_with({"ieee_api_key": SECRET}).where("ieee_api_key")
    assert place == "credential store"


def test_where_prefers_environment_like_get():
    keys = store_with({"ieee_api_key": "stored"}, {"IEEE_XPLORE_API_KEY": "env"})
    assert keys.where("ieee_api_key") == "environment variable IEEE_XPLORE_API_KEY"


def test_where_is_none_when_not_set():
    assert store_with().where("ieee_api_key") is None


def test_where_with_broken_backend_does_not_raise_or_leak():
    assert KeyStore(backend=BrokenKeyring(), environ={}).where("ieee_api_key") is None


def test_where_unknown_name_raises():
    with pytest.raises(KeyStoreError):
        store_with().where("nope")


# -------------------------------------------------------------------- set


def test_set_stores_under_the_service_name():
    backend = FakeKeyring()
    KeyStore(backend=backend, environ={}).set("core_api_key", SECRET)
    assert backend.values == {(SERVICE, "core_api_key"): SECRET}


def test_set_strips_whitespace():
    backend = FakeKeyring()
    KeyStore(backend=backend, environ={}).set("core_api_key", "  abc\n")
    assert backend.values[(SERVICE, "core_api_key")] == "abc"


@pytest.mark.parametrize("value", ["", "   ", "\n", None])
def test_set_refuses_empty_values(value):
    backend = FakeKeyring()
    with pytest.raises(KeyStoreError):
        KeyStore(backend=backend, environ={}).set("core_api_key", value)
    assert backend.values == {}


def test_set_refuses_unknown_names():
    backend = FakeKeyring()
    with pytest.raises(KeyStoreError):
        KeyStore(backend=backend, environ={}).set("nope", SECRET)
    assert backend.values == {}


def test_set_backend_error_becomes_keystore_error_without_secret():
    keys = KeyStore(backend=BrokenKeyring(), environ={})
    with pytest.raises(KeyStoreError) as info:
        keys.set("core_api_key", SECRET)
    assert SECRET not in str(info.value)
    assert SECRET not in repr(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_set_then_get_round_trip():
    keys = store_with()
    keys.set("openalex_api_key", SECRET)
    assert keys.get("openalex_api_key") == SECRET
    assert keys.where("openalex_api_key") == "credential store"


# ----------------------------------------------------------------- delete


def test_delete_existing_key_returns_true_and_removes_it():
    keys = store_with({"core_api_key": SECRET})
    assert keys.delete("core_api_key") is True
    assert keys.get("core_api_key") is None


def test_delete_missing_key_returns_false():
    assert store_with().delete("core_api_key") is False


def test_delete_with_broken_backend_returns_false():
    assert KeyStore(backend=BrokenKeyring(), environ={}).delete("core_api_key") is False


def test_delete_unknown_name_raises():
    with pytest.raises(KeyStoreError):
        store_with().delete("nope")


# --------------------------------------------------------------- key info


def test_contact_email_is_not_secret():
    assert key_info("contact_email").secret is False


def test_api_keys_are_secret():
    assert all(info.secret for name, info in KEYS.items() if name != "contact_email")


def test_every_key_has_at_least_one_environment_variable():
    assert all(info.env for info in KEYS.values())


def test_no_environment_variable_belongs_to_two_keys():
    names = [var for info in KEYS.values() for var in info.env]
    assert len(names) == len(set(names))


def test_key_info_unknown_name():
    with pytest.raises(KeyStoreError):
        key_info("nope")
