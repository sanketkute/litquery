from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable

import anyio
import pytest
from mcp import Client, StdioServerParameters

import litquery.server as server_mod
from helpers import make_service
from litquery import __version__
from world import KEYS, World

TOOLS = {
    "status", "init_review", "count", "preview", "run_search", "dedupe", "fill_abstracts",
    "snowball", "find", "import_file", "export", "search_log",
}
READ_ONLY = {"status", "count", "preview", "find"}

RIS = """\
TY  - JOUR
TI  - A hand exported study of conveyor simulation in Estonia
AU  - Tamm, Kadri
PY  - 2022
DO  - 10.5555/hand.001
ER  -
"""


@pytest.fixture
def world():
    return World()


@pytest.fixture
def service(monkeypatch, tmp_path, clock, world):
    svc = make_service(world, tmp_path, clock, **KEYS)
    monkeypatch.setattr(server_mod, "_service", svc)  # monkeypatch puts the old value back
    yield svc
    svc.close()


def with_client(body: Callable[[Client], Awaitable[Any]]) -> Any:
    async def main():
        async with Client(server_mod.server) as client:
            return await body(client)

    return anyio.run(main)


def call(name: str, arguments: dict[str, Any] | None = None):
    async def body(client):
        return await client.call_tool(name, arguments or {})

    return with_client(body)


def ok(result) -> dict[str, Any]:
    assert not result.is_error, result.content
    return result.structured_content


def error_text(result) -> str:
    assert result.is_error
    text = " ".join(c.text for c in result.content)
    assert "Traceback" not in text
    return text


def assert_no_keys(*texts: str) -> None:
    for text in texts:
        for value in KEYS.values():
            assert value not in text


# --------------------------------------------------------------- tools


def test_server_offers_exactly_the_twelve_tools():
    tools = with_client(lambda c: c.list_tools()).tools
    assert {t.name for t in tools} == TOOLS
    assert len(tools) == 12


def test_every_tool_has_title_description_and_annotations():
    for tool in with_client(lambda c: c.list_tools()).tools:
        assert tool.title and len(tool.title) > 5, tool.name
        assert tool.description and len(tool.description) > 40, tool.name
        assert tool.annotations is not None, tool.name
        assert tool.annotations.read_only_hint is (tool.name in READ_ONLY), tool.name
        if not tool.annotations.read_only_hint:
            assert tool.annotations.destructive_hint is False, tool.name


def test_web_tools_are_marked_open_world_and_local_ones_closed():
    tools = {t.name: t for t in with_client(lambda c: c.list_tools()).tools}
    for name in ("status", "count", "preview", "run_search", "fill_abstracts", "snowball"):
        assert tools[name].annotations.open_world_hint is True, name
    for name in ("init_review", "dedupe", "find", "import_file", "export", "search_log"):
        assert tools[name].annotations.open_world_hint is False, name


def test_input_schemas_carry_the_limits():
    tools = {t.name: t for t in with_client(lambda c: c.list_tools()).tools}
    preview_n = tools["preview"].input_schema["properties"]["n"]
    assert (preview_n["minimum"], preview_n["maximum"]) == (1, 25)
    seconds = tools["run_search"].input_schema["properties"]["max_seconds"]
    assert (seconds["minimum"], seconds["maximum"]) == (5, 600)
    assert tools["preview"].input_schema["required"] == ["source"]
    assert set(tools["snowball"].input_schema["required"]) == {"seeds"}


def test_server_identifies_itself_and_gives_instructions():
    async def body(client):
        return client.server_info, client.instructions

    info, instructions = with_client(body)
    assert info.name == "litquery"
    assert info.version == __version__
    assert "init_review" in instructions and "resume_run_ids" in instructions
    assert "litquery keys setup" in instructions


def test_get_service_builds_one_service_and_keeps_it(monkeypatch):
    built = []
    monkeypatch.setattr(server_mod, "_service", None)
    monkeypatch.setattr(server_mod, "Service", lambda: built.append(object()) or built[-1])
    first = server_mod._get_service()
    assert server_mod._get_service() is first
    assert len(built) == 1


# ------------------------------------------------------------ workflow


def test_whole_workflow_through_the_tools(service, tmp_path, world):
    review = str(tmp_path / "review")
    ris = tmp_path / "acm.ris"
    ris.write_text(RIS, encoding="utf-8")
    dumps: list[str] = []

    async def body(client):
        async def step(tool, **arguments):
            result = await client.call_tool(tool, arguments)
            dumps.append(result.model_dump_json())
            return ok(result)

        out = {}
        out["init"] = await step("init_review", review_dir=review, name="Conveyors")
        out["count"] = await step("count", query='simulation AND "warehouse conveyors"', review_dir=review)
        out["preview"] = await step("preview", source="scopus", query="simulation", n=4, review_dir=review)
        out["run"] = await step("run_search", review_dir=review, query="simulation", label="final")
        out["dedupe"] = await step("dedupe", review_dir=review)
        out["fill"] = await step("fill_abstracts", review_dir=review)
        out["find"] = await step("find", review_dir=review, text='"warehouse conveyors"', unique_only=True)
        out["export"] = await step("export", review_dir=review, format="csv")
        out["import"] = await step(
            "import_file", path=str(ris), review_dir=review, source_name="acm",
            query="conveyor*", searched_on="2026-12-01",
        )
        out["snowball"] = await step("snowball", seeds=[1], review_dir=review, direction="forward")
        out["log"] = await step("search_log", review_dir=review, write_files=True, include_counts=True)
        out["status"] = await step("status", review_dir=review)
        return out

    out = with_client(body)

    assert out["init"]["created"] is True and out["init"]["name"] == "Conveyors"
    assert Path(review, "litquery.sqlite").is_file()
    assert out["count"]["logged_in_review"] is True
    assert {r["source"] for r in out["count"]["results"]} == {"scopus", "wos", "ieee"}
    assert out["preview"]["hits"] == 60 and len(out["preview"]["records"]) == 4
    runs = {r["source"]: r for r in out["run"]["runs"]}
    assert {s: r["new_records"] for s, r in runs.items()} == {"scopus": 60, "wos": 55, "ieee": 10}
    assert all(r["label"] == "final" for r in runs.values())
    assert (out["dedupe"]["records"], out["dedupe"]["unique_records"]) == (125, 85)
    assert (out["fill"]["filled"], out["fill"]["still_missing"]) == (53, 2)
    assert out["find"]["total"] == 8
    assert out["export"]["records"] == 85 and Path(out["export"]["file"]).is_file()
    assert out["import"]["source"] == "acm" and out["import"]["new_records"] == 1
    assert out["snowball"]["seeds"][0]["forward"] == 1
    log = out["log"]
    assert [r["kind"] for r in log["runs"]] == ["search", "search", "search", "import", "snowball"]
    assert len(log["counts_tried"]) == 4  # three counts and one preview
    assert all(Path(p).is_file() for p in log["files"])
    assert out["status"]["review"]["runs"] == 5
    assert_no_keys(*dumps)


def test_tool_result_also_comes_as_json_text(service, tmp_path):
    result = call("init_review", {"review_dir": str(tmp_path / "r")})
    data = ok(result)
    assert json.loads(result.content[0].text) == data


def test_run_search_resume_through_the_tool(monkeypatch, tmp_path, clock, world):
    # Each request takes ten seconds on the test clock, so the run stops after one page.
    def slow(request):
        clock.now += 10
        return world(request)

    monkeypatch.setattr(server_mod, "_service", make_service(slow, tmp_path, clock, **KEYS))
    review = str(tmp_path / "review")

    async def body(client):
        ok(await client.call_tool("init_review", {"review_dir": review}))
        first = ok(await client.call_tool(
            "run_search", {"review_dir": review, "query": "simulation", "sources": ["scopus"], "max_seconds": 5}
        ))
        second = ok(await client.call_tool("run_search", {"review_dir": review, "resume_run_ids": first["unfinished_run_ids"]}))
        return first, second

    first, second = with_client(body)
    assert first["unfinished_run_ids"] == [1]
    assert first["runs"][0]["status"] == "partial"
    assert second["runs"][0]["status"] == "complete"
    assert second["runs"][0]["retrieved"] == 60


def test_native_query_through_the_tool(service, world):
    data = ok(call("count", {"sources": ["ieee"], "native": {"ieee": '("Abstract":rfid)'}}))
    assert data["results"][0]["native_query"] == '("Abstract":rfid)'
    assert data["results"][0]["hits"] == 10
    assert world.calls("ieee")[-1].url.params["querytext"] == '("Abstract":rfid)'


def test_dedupe_decisions_through_the_tool(service, tmp_path):
    review = str(tmp_path / "review")
    ok(call("init_review", {"review_dir": review}))
    ok(call("run_search", {"review_dir": review, "query": "simulation"}))
    data = ok(call("dedupe", {"review_dir": review, "keep_apart": [[31, 61]]}))
    assert data["decisions_recorded"] == 1
    assert data["unique_records"] == 86


# -------------------------------------------------------------- errors


def test_bad_search_string_is_a_readable_tool_error(service, world):
    text = error_text(call("count", {"query": "a b"}))
    assert "Two search terms stand next to each other" in text
    assert world.requests == []


def test_missing_review_folder_is_a_readable_tool_error(service, tmp_path):
    text = error_text(call("find", {"review_dir": str(tmp_path / "nowhere")}))
    assert "No review store in" in text
    assert "init_review" in text


def test_relative_review_folder_is_refused(service):
    text = error_text(call("search_log", {"review_dir": "relative/review"}))
    assert "review_dir must be an absolute path" in text


def test_no_review_folder_at_all_is_a_readable_tool_error(service):
    text = error_text(call("dedupe"))
    assert "No review folder given" in text


def test_unknown_source_is_a_readable_tool_error(service):
    text = error_text(call("count", {"query": "simulation", "sources": ["pubmed"]}))
    assert "Unknown source 'pubmed'" in text
    text = error_text(call("preview", {"source": "pubmed", "query": "simulation"}))
    assert "Unknown source 'pubmed'" in text


def test_rejected_key_is_reported_without_the_key(monkeypatch, tmp_path, clock, world):
    wrong = "WRONG-IEEE-KEY-000"
    monkeypatch.setattr(server_mod, "_service", make_service(world, tmp_path, clock, **{**KEYS, "ieee_api_key": wrong}))
    result = call("preview", {"source": "ieee", "query": "simulation"})
    text = error_text(result)
    assert "IEEE" in text
    assert wrong not in result.model_dump_json()


@pytest.mark.parametrize(
    "exc, expected",
    [
        (sqlite3.OperationalError("database is locked"), "The review store could not be used (database is locked)."),
        (PermissionError(13, "Permission denied", "search-log.md"), "A file or folder could not be used: "),
    ],
)
def test_store_and_file_errors_become_readable_tool_errors(service, monkeypatch, tmp_path, exc, expected):
    def fail(**kwargs):
        raise exc

    monkeypatch.setattr(service, "search_log", fail)
    text = error_text(call("search_log", {"review_dir": str(tmp_path)}))
    assert expected in text


def test_os_error_text_is_scrubbed_of_key_values(service, monkeypatch, tmp_path):
    ok(call("count", {"query": "simulation"}))  # the keys have now been sent, so scrub knows them

    def fail(**kwargs):
        raise OSError(f"cannot write {KEYS['scopus_api_key']}.ris")

    monkeypatch.setattr(service, "export", fail)
    result = call("export", {"review_dir": str(tmp_path)})
    assert "cannot write" in error_text(result)
    assert_no_keys(result.model_dump_json())


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("preview", {"source": "scopus", "query": "simulation", "n": 0}),
        ("preview", {"source": "scopus", "query": "simulation", "n": 26}),
        ("run_search", {"review_dir": "C:/x", "query": "simulation", "max_seconds": 1}),
        ("find", {"review_dir": "C:/x", "limit": 51}),
        ("snowball", {"seeds": ["1"], "review_dir": "C:/x", "max_per_seed": 0}),
        ("preview", {"query": "simulation"}),  # source is required
    ],
)
def test_schema_refuses_out_of_range_input(service, world, monkeypatch, name, arguments):
    called = []
    method = {"run_search": "run_search", "find": "find", "preview": "preview", "snowball": "snowball"}[name]
    monkeypatch.setattr(service, method, lambda **kw: called.append(kw) or {})
    result = call(name, arguments)
    assert result.is_error
    assert called == []
    assert world.requests == []


# ---------------------------------------------------------------- keys


def test_no_key_value_in_tool_list_or_instructions(service):
    async def body(client):
        return (await client.list_tools()).model_dump_json(), client.instructions

    tools, instructions = with_client(body)
    assert_no_keys(tools, instructions, server_mod.INSTRUCTIONS)


def test_no_key_value_in_status_even_with_check(service):
    result = call("status", {"check": True})
    data = ok(result)
    assert {k["name"]: k["stored"] for k in data["keys"]}["scopus_api_key"] is True
    assert {s["name"]: s.get("check", {}).get("ok") for s in data["sources"]}["wos"] is True
    assert_no_keys(result.model_dump_json())


# --------------------------------------------------------------- stdio


def test_stdio_server_starts_lists_tools_and_answers_status(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "litquery.server"],
        env={
            "LITQUERY_STATE_DIR": str(tmp_path / "state"),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        },
        cwd=str(tmp_path),
    )

    async def main():
        with anyio.fail_after(120):
            async with Client(params, read_timeout_seconds=60) as client:
                tools = await client.list_tools()
                result = await client.call_tool("status", {"check": False})
                return tools, result

    tools, result = anyio.run(main)
    assert {t.name for t in tools.tools} == TOOLS
    data = ok(result)
    assert data["version"] == __version__
    assert not any(k["stored"] for k in data["keys"])  # the null keyring holds nothing
    assert "review" not in data
    assert (tmp_path / "state").is_dir()
