from __future__ import annotations

import json
import traceback

import httpx
import pytest

import litquery.http as http_module
from helpers import Clock, make_http, reply
from litquery.http import (
    USER_AGENT,
    ApiError,
    Http,
    QuotaBook,
    body_snippet,
    default_classify,
    json_of,
    redact,
)

KEY = "KEY-0123456789abcdef"
URL = "https://api.example.org/search"


@pytest.fixture(autouse=True)
def fresh_secret_memory(monkeypatch):
    """Each test starts without key values remembered by earlier tests."""
    if hasattr(http_module, "_SENT_SECRETS"):
        monkeypatch.setattr(http_module, "_SENT_SECRETS", set())


class Server:
    """Answers requests from a list of canned replies and remembers what was asked."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(item, Exception):
            raise item
        return item


def full_text(exc: BaseException) -> str:
    """Everything a person could see of an error: str, repr, args and the printed traceback."""
    printed = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return " ".join([str(exc), repr(exc), repr(exc.args), printed])


def http_for(server, tmp_path, clock=None, **kwargs) -> Http:
    http = make_http(server, tmp_path, clock or Clock())
    for name, value in kwargs.items():
        setattr(http, name, value)
    return http


# ----------------------------------------------------------- plain calls


def test_successful_request_returns_the_response(tmp_path):
    server = Server(reply({"ok": True}))
    response = http_for(server, tmp_path).get("demo", URL, params={"q": "x"})
    assert response.json() == {"ok": True}
    assert server.requests[0].url.params["q"] == "x"


def test_request_sends_the_user_agent(tmp_path):
    server = Server(reply({}))
    http_for(server, tmp_path).get("demo", URL)
    assert server.requests[0].headers["User-Agent"] == USER_AGENT


def test_post_sends_a_json_body(tmp_path):
    server = Server(reply({}))
    http_for(server, tmp_path).post("demo", URL, json_body={"a": 1})
    assert server.requests[0].method == "POST"
    assert json.loads(server.requests[0].content) == {"a": 1}


# ---------------------------------------------------------------- pacing


def test_first_call_does_not_wait(tmp_path, clock):
    http_for(Server(reply({})), tmp_path, clock).get("demo", URL, min_interval=2.0)
    assert clock.slept == []


def test_second_call_waits_for_the_minimum_interval(tmp_path, clock):
    http = http_for(Server(reply({})), tmp_path, clock)
    http.get("demo", URL, min_interval=2.0)
    http.get("demo", URL, min_interval=2.0)
    assert clock.slept == [2.0]


def test_pacing_only_waits_for_the_time_left(tmp_path, clock):
    http = http_for(Server(reply({})), tmp_path, clock)
    http.get("demo", URL, min_interval=2.0)
    clock.now += 1.5
    http.get("demo", URL, min_interval=2.0)
    assert clock.slept == [pytest.approx(0.5)]


def test_pacing_does_not_wait_when_enough_time_has_passed(tmp_path, clock):
    http = http_for(Server(reply({})), tmp_path, clock)
    http.get("demo", URL, min_interval=2.0)
    clock.now += 5
    http.get("demo", URL, min_interval=2.0)
    assert clock.slept == []


def test_pacing_is_per_source(tmp_path, clock):
    http = http_for(Server(reply({})), tmp_path, clock)
    http.get("one", URL, min_interval=2.0)
    http.get("two", URL, min_interval=2.0)
    assert clock.slept == []


def test_no_pacing_without_min_interval(tmp_path, clock):
    http = http_for(Server(reply({})), tmp_path, clock)
    http.get("demo", URL)
    http.get("demo", URL)
    assert clock.slept == []


# --------------------------------------------------------------- retries


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_rate_and_server_errors_are_retried(tmp_path, clock, status):
    server = Server(reply({}, status=status), reply({"ok": 1}))
    response = http_for(server, tmp_path, clock).get("demo", URL)
    assert response.json() == {"ok": 1}
    assert len(server.requests) == 2


def test_network_errors_are_retried(tmp_path, clock):
    server = Server(httpx.ConnectError("boom"), reply({"ok": 1}))
    response = http_for(server, tmp_path, clock).get("demo", URL)
    assert response.json() == {"ok": 1}
    assert len(server.requests) == 2


def test_backoff_doubles_between_attempts(tmp_path, clock):
    server = Server(reply({}, 503), reply({}, 503), reply({}, 503), reply({"ok": 1}))
    http_for(server, tmp_path, clock).get("demo", URL)
    assert clock.slept == [2.0, 4.0, 8.0]


def test_retry_after_header_is_honoured(tmp_path, clock):
    server = Server(reply({}, 429, headers={"Retry-After": "7"}), reply({"ok": 1}))
    http_for(server, tmp_path, clock).get("demo", URL)
    assert clock.slept == [7.0]


def test_retry_after_is_capped(tmp_path, clock):
    server = Server(reply({}, 429, headers={"Retry-After": "3600"}), reply({"ok": 1}))
    http_for(server, tmp_path, clock).get("demo", URL)
    assert clock.slept == [60.0]


def test_unreadable_retry_after_falls_back_to_backoff(tmp_path, clock):
    server = Server(reply({}, 429, headers={"Retry-After": "soon"}), reply({"ok": 1}))
    http_for(server, tmp_path, clock).get("demo", URL)
    assert clock.slept == [2.0]


def test_gives_up_after_max_attempts(tmp_path, clock):
    server = Server(reply({"error": "busy"}, 503))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL)
    assert len(server.requests) == 4
    assert len(clock.slept) == 3
    assert info.value.kind == "server"
    assert info.value.status == 503


def test_max_attempts_can_be_changed(tmp_path, clock):
    server = Server(reply({}, 503))
    http = http_for(server, tmp_path, clock, max_attempts=2)
    with pytest.raises(ApiError):
        http.get("demo", URL)
    assert len(server.requests) == 2


def test_network_error_after_max_attempts_is_an_api_error(tmp_path, clock):
    server = Server(httpx.ConnectError("boom"))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL)
    assert info.value.kind == "network"
    assert info.value.source == "demo"
    assert "ConnectError" in info.value.message


@pytest.mark.parametrize("status, kind", [(401, "auth"), (403, "entitlement"), (400, "query"), (404, "query")])
def test_auth_and_query_errors_are_not_retried(tmp_path, clock, status, kind):
    server = Server(reply({}, status))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL)
    assert len(server.requests) == 1
    assert clock.slept == []
    assert info.value.kind == kind
    assert info.value.status == status


def test_retries_are_paced_too(tmp_path, clock):
    server = Server(reply({}, 429, headers={"Retry-After": "0"}), reply({"ok": 1}))
    http_for(server, tmp_path, clock).get("demo", URL, min_interval=3.0)
    assert sum(clock.slept) == pytest.approx(3.0)


# ----------------------------------------------------------- call counts


def test_calls_are_counted_per_source(tmp_path):
    http = http_for(Server(reply({})), tmp_path)
    http.get("one", URL)
    http.get("one", URL)
    http.get("two", URL)
    assert http.quota.used("one") == 2
    assert http.quota.used("two") == 1


def test_every_attempt_that_got_a_reply_is_counted(tmp_path):
    http = http_for(Server(reply({}, 503), reply({})), tmp_path)
    http.get("demo", URL)
    assert http.quota.used("demo") == 2


def test_failed_calls_are_counted(tmp_path):
    http = http_for(Server(reply({}, 400)), tmp_path)
    with pytest.raises(ApiError):
        http.get("demo", URL)
    assert http.quota.used("demo") == 1


def test_daily_limit_refuses_without_sending(tmp_path):
    server = Server(reply({}))
    http = http_for(server, tmp_path)
    http.get("demo", URL, daily_limit=2)
    http.get("demo", URL, daily_limit=2)
    with pytest.raises(ApiError) as info:
        http.get("demo", URL, daily_limit=2)
    assert info.value.kind == "quota"
    assert "2" in info.value.message
    assert len(server.requests) == 2


def test_daily_limit_zero_sends_nothing(tmp_path):
    server = Server(reply({}))
    with pytest.raises(ApiError):
        http_for(server, tmp_path).get("demo", URL, daily_limit=0)
    assert server.requests == []


def test_daily_limit_of_one_source_does_not_block_another(tmp_path):
    http = http_for(Server(reply({})), tmp_path)
    http.get("one", URL, daily_limit=1)
    http.get("two", URL, daily_limit=1)


def test_daily_limit_stops_retries(tmp_path, clock):
    server = Server(reply({}, 503))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, daily_limit=2)
    assert info.value.kind == "quota"
    assert len(server.requests) == 2


def test_quota_is_shared_through_the_file(tmp_path):
    http = http_for(Server(reply({})), tmp_path)
    http.get("demo", URL)
    assert QuotaBook(tmp_path / "calls.json").used("demo") == 1


# -------------------------------------------------------------- classify


def test_custom_classify_can_turn_a_200_into_an_error(tmp_path, clock):
    def classify(source, response):
        if response.json().get("error"):
            return ApiError(source, "the service said no", kind="query")
        return None

    server = Server(reply({"error": "bad"}))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, classify=classify)
    assert info.value.message == "the service said no"
    assert len(server.requests) == 1


def test_custom_classify_can_make_an_error_retryable(tmp_path, clock):
    def classify(source, response):
        if response.json().get("busy"):
            return ApiError(source, "busy", kind="rate")
        return None

    server = Server(reply({"busy": True}), reply({"busy": False}))
    response = http_for(server, tmp_path, clock).get("demo", URL, classify=classify)
    assert response.json() == {"busy": False}


def test_custom_classify_can_accept_an_error_status(tmp_path):
    server = Server(reply({"none": 1}, 404))
    response = http_for(server, tmp_path).get("demo", URL, classify=lambda s, r: None)
    assert response.status_code == 404


# --------------------------------------------------------- safe messages


def test_error_message_never_contains_the_url_or_key_from_params(tmp_path, clock):
    server = Server(reply({"error": "bad request"}, 400))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, params={"apiKey": KEY}, secrets=[KEY])
    text = full_text(info.value)
    assert KEY not in text
    assert URL not in text
    assert "api.example.org" not in text


def test_echoed_key_in_error_body_is_blanked(tmp_path, clock):
    body = f"Invalid key {KEY} for request {URL}?apiKey={KEY}"
    server = Server(httpx.Response(401, text=body))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, params={"apiKey": KEY}, secrets=[KEY])
    assert KEY not in str(info.value)
    assert "***" in str(info.value)


def test_echoed_key_is_blanked_in_repr_and_args_too(tmp_path, clock):
    server = Server(httpx.Response(401, text=f"Invalid key {KEY}"))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, params={"apiKey": KEY}, secrets=[KEY])
    assert KEY not in full_text(info.value)


def test_key_at_the_end_of_a_long_error_body_does_not_leak_partly(tmp_path, clock):
    body = "x" * 290 + " " + KEY + " more text"
    server = Server(httpx.Response(401, text=body))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, params={"apiKey": KEY}, secrets=[KEY])
    assert KEY[:8] not in str(info.value)


def test_echoed_key_in_header_secret_is_blanked_in_server_error(tmp_path, clock):
    server = Server(httpx.Response(500, text=f"internal error, token={KEY}"))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, headers={"X-Api-Key": KEY}, secrets=[KEY])
    assert KEY not in str(info.value)


def test_network_error_message_has_no_url_or_key(tmp_path, clock):
    server = Server(httpx.ConnectError(f"could not reach {URL}?apiKey={KEY}"))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, params={"apiKey": KEY}, secrets=[KEY])
    text = full_text(info.value)
    assert KEY not in text
    assert URL not in text


def test_network_error_does_not_chain_the_httpx_exception(tmp_path, clock):
    server = Server(httpx.ConnectError(f"could not reach {URL}"))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_custom_classify_message_is_redacted(tmp_path, clock):
    def classify(source, response):
        return ApiError(source, f"rejected key {KEY}", kind="auth")

    server = Server(reply({}))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, classify=classify, secrets=[KEY])
    assert KEY not in str(info.value)


def test_key_sent_earlier_is_blanked_in_a_later_error_raised_elsewhere(tmp_path, clock):
    http_for(Server(reply({})), tmp_path, clock).get("demo", URL, params={"apiKey": KEY}, secrets=[KEY])
    error = ApiError("demo", f"could not parse page for key {KEY}")
    assert KEY not in full_text(error)


def test_none_and_empty_secrets_are_ignored(tmp_path, clock):
    server = Server(httpx.Response(400, text="plain error"))
    with pytest.raises(ApiError) as info:
        http_for(server, tmp_path, clock).get("demo", URL, secrets=[None, ""])
    assert "plain error" in str(info.value)


# ----------------------------------------------------------------- ApiError


def test_api_error_str_names_the_source():
    error = ApiError("scopus", "went wrong", status=500, kind="server")
    assert str(error) == "scopus: went wrong"
    assert (error.source, error.status, error.kind) == ("scopus", 500, "server")


def test_api_error_default_kind():
    assert ApiError("x", "y").kind == "error"


# ---------------------------------------------------------- default_classify


@pytest.mark.parametrize("status", [200, 201, 204, 301, 399])
def test_default_classify_accepts_below_400(status):
    assert default_classify("demo", httpx.Response(status)) is None


@pytest.mark.parametrize(
    "status, kind",
    [
        (401, "auth"),
        (403, "entitlement"),
        (429, "rate"),
        (400, "query"),
        (404, "query"),
        (405, "query"),
        (413, "query"),
        (414, "query"),
        (422, "query"),
        (500, "server"),
        (503, "server"),
        (418, "error"),
    ],
)
def test_default_classify_kinds(status, kind):
    error = default_classify("demo", httpx.Response(status, text="details"))
    assert error.kind == kind
    assert error.status == status
    assert error.source == "demo"
    assert error.message.startswith(f"HTTP {status}")
    assert "details" in error.message


# ------------------------------------------------------------------ json_of


def test_json_of_returns_the_data():
    assert json_of("demo", httpx.Response(200, json={"a": [1]})) == {"a": [1]}


def test_json_of_non_json_reply_is_a_server_error():
    with pytest.raises(ApiError) as info:
        json_of("demo", httpx.Response(200, text="<html><b>Maintenance</b></html>"))
    assert info.value.kind == "server"
    assert info.value.status == 200
    assert "Maintenance" in info.value.message
    assert "<b>" not in info.value.message


def test_json_of_does_not_chain_the_decode_error():
    with pytest.raises(ApiError) as info:
        json_of("demo", httpx.Response(200, text="nope"))
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_json_of_does_not_leak_a_key_echoed_by_a_non_json_page(tmp_path, clock):
    server = Server(httpx.Response(200, text=f"<html>Unknown request {URL}?apikey={KEY}</html>"))
    response = http_for(server, tmp_path, clock).get("demo", URL, params={"apikey": KEY}, secrets=[KEY])
    with pytest.raises(ApiError) as info:
        json_of("demo", response)
    assert KEY not in full_text(info.value)


# ------------------------------------------------------------- body_snippet


def test_body_snippet_strips_tags_and_collapses_whitespace():
    response = httpx.Response(500, text="<html>\n<body><h1>Server   error</h1>\n<p>try later</p></body></html>")
    assert body_snippet(response) == "Server error try later"


def test_body_snippet_is_limited():
    assert body_snippet(httpx.Response(500, text="a" * 1000)) == "a" * 300
    assert body_snippet(httpx.Response(500, text="a" * 1000), limit=10) == "a" * 10


def test_body_snippet_of_empty_reply():
    assert body_snippet(httpx.Response(500)) == ""


# ------------------------------------------------------------------- redact


def test_redact_replaces_every_occurrence():
    assert redact(f"{KEY} and {KEY}", [KEY]) == "*** and ***"


def test_redact_handles_several_secrets_and_none():
    assert redact("a-secret b-secret", ["a-secret", None, "b-secret"]) == "*** ***"


def test_redact_ignores_very_short_secrets():
    assert redact("abc in text", ["abc"]) == "abc in text"


def test_redact_without_secrets_returns_text():
    assert redact("plain", []) == "plain"


# ---------------------------------------------------------------- QuotaBook


class Today:
    def __init__(self, day: str):
        self.day = day

    def __call__(self) -> str:
        return self.day


def test_quota_starts_at_zero(tmp_path):
    assert QuotaBook(tmp_path / "calls.json").used("demo") == 0


def test_quota_add_counts_and_persists(tmp_path):
    path = tmp_path / "calls.json"
    book = QuotaBook(path, today=Today("2026-12-04"))
    book.add("demo")
    book.add("demo", 3)
    assert book.used("demo") == 4
    assert QuotaBook(path, today=Today("2026-12-04")).used("demo") == 4


def test_quota_rolls_over_on_a_new_day(tmp_path):
    today = Today("2026-12-04")
    book = QuotaBook(tmp_path / "calls.json", today=today)
    book.add("demo", 5)
    today.day = "2026-12-05"
    assert book.used("demo") == 0


def test_quota_rollover_also_applies_to_a_reopened_file(tmp_path):
    path = tmp_path / "calls.json"
    QuotaBook(path, today=Today("2026-12-04")).add("demo", 5)
    assert QuotaBook(path, today=Today("2026-12-05")).used("demo") == 0


def test_quota_rollover_lifts_the_daily_limit(tmp_path):
    today = Today("2026-12-04")
    book = QuotaBook(tmp_path / "calls.json", today=today)
    book.add("demo", 2)
    with pytest.raises(ApiError):
        book.check("demo", 2)
    today.day = "2026-12-05"
    book.check("demo", 2)


def test_quota_check_without_limit_never_refuses(tmp_path):
    book = QuotaBook(tmp_path / "calls.json")
    book.add("demo", 10_000)
    book.check("demo", None)


def test_quota_note_and_snapshot(tmp_path):
    book = QuotaBook(tmp_path / "calls.json", today=Today("2026-12-04"))
    book.add("demo")
    book.note("demo", remaining=99, reset="midnight", ignored=None)
    assert book.snapshot("demo") == {"day": "2026-12-04", "calls": 1, "remaining": 99, "reset": "midnight"}


def test_quota_note_is_kept_in_the_file(tmp_path):
    path = tmp_path / "calls.json"
    QuotaBook(path, today=Today("2026-12-04")).note("demo", remaining=5)
    assert QuotaBook(path, today=Today("2026-12-04")).snapshot("demo")["remaining"] == 5


def test_quota_notes_are_cleared_on_a_new_day(tmp_path):
    today = Today("2026-12-04")
    book = QuotaBook(tmp_path / "calls.json", today=today)
    book.note("demo", remaining=5)
    today.day = "2026-12-05"
    assert book.snapshot("demo") == {"day": "2026-12-05", "calls": 0}


def test_quota_snapshot_is_a_copy(tmp_path):
    book = QuotaBook(tmp_path / "calls.json")
    book.snapshot("demo")["calls"] = 50
    assert book.used("demo") == 0


def test_quota_survives_a_corrupt_file(tmp_path):
    path = tmp_path / "calls.json"
    path.write_text("{not json", encoding="utf-8")
    book = QuotaBook(path)
    assert book.used("demo") == 0
    book.add("demo")
    assert json.loads(path.read_text(encoding="utf-8"))["demo"]["calls"] == 1


@pytest.mark.parametrize("content", ["[]", "null", '"text"', '{"demo": "oops"}', '{"demo": []}'])
def test_quota_survives_a_file_with_the_wrong_json_shape(tmp_path, content):
    path = tmp_path / "calls.json"
    path.write_text(content, encoding="utf-8")
    assert QuotaBook(path).used("demo") == 0


def test_quota_survives_an_unwritable_file(tmp_path):
    book = QuotaBook(tmp_path / "missing-folder" / "calls.json")
    book.add("demo")
    book.add("demo")
    assert book.used("demo") == 2


def test_daily_limit_holds_when_the_quota_file_cannot_be_written(tmp_path, clock):
    server = Server(reply({}))
    http = Http(
        transport=httpx.MockTransport(server),
        quota=QuotaBook(tmp_path / "missing-folder" / "calls.json"),
        sleep=clock.sleep,
        clock=clock,
    )
    http.get("demo", URL, daily_limit=1)
    with pytest.raises(ApiError):
        http.get("demo", URL, daily_limit=1)
    assert len(server.requests) == 1


def test_quota_counts_from_two_books_on_one_file_add_up(tmp_path):
    path = tmp_path / "calls.json"
    first, second = QuotaBook(path), QuotaBook(path)
    first.add("demo")
    second.add("demo")
    first.add("demo")
    assert QuotaBook(path).used("demo") == 3


def test_quota_path_that_is_a_folder_does_not_break_counting(tmp_path):
    folder = tmp_path / "calls.json"
    folder.mkdir()
    book = QuotaBook(folder)
    book.add("demo")
    assert book.used("demo") == 1


def test_quota_default_path_is_in_the_state_folder(tmp_path):
    assert QuotaBook().path == tmp_path / "state" / "calls.json"


def test_unwritable_quota_file_does_not_break_a_request(tmp_path, clock):
    http = Http(
        transport=httpx.MockTransport(Server(reply({"ok": 1}))),
        quota=QuotaBook(tmp_path / "missing-folder" / "calls.json"),
        sleep=clock.sleep,
        clock=clock,
    )
    assert http.get("demo", URL).json() == {"ok": 1}
