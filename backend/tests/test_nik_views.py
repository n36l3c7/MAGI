"""The structured view of an answer of Nik (``integrations.views``), and the categories of the
calls: pure functions over payloads as Nik gives them."""

import json
from typing import Any

import pytest

from magi.integrations import views


def built(value: Any, total: str | None = None) -> dict[str, Any]:
    view = views.build(value, total)
    assert view is not None
    return view.model_dump()


def meta(view: dict[str, Any]) -> list[tuple[str, str]]:
    return [(m["name"], m["value"]) for m in view["meta"]]


def test_the_answer_of_a_query_is_a_table_of_its_output() -> None:
    view = built(
        {
            "status": "done",
            "command": "es-search index=logs",
            "output": [
                {"host": "WS-1", "bytes": 120, "ok": True, "user": None},
                {"host": "WS-2", "bytes": 1.5, "process": {"name": "cmd.exe"}, "tags": ["a"]},
            ],
        }
    )
    assert view["kind"] == "table"
    assert view["columns"] == ["host", "bytes", "ok", "user", "process", "tags"]
    assert view["rows"] == [
        ["WS-1", "120", "true", "", "", ""],
        ["WS-2", "1.5", "", "", '{"name":"cmd.exe"}', "a"],
    ]
    assert (view["total"], view["shown"]) == (2, 2)
    assert meta(view) == [("command", "es-search index=logs"), ("status", "done")]


@pytest.mark.parametrize(
    "name", ["items", "results", "hits", "data", "incidents", "alerts", "indicators"]
)
def test_a_list_in_a_wrapper_is_a_table_with_the_total_it_states(name: str) -> None:
    view = built({name: [{"id": "inc-1", "title": "Incident 1"}], "total": 40})
    assert view["kind"] == "table"
    assert (view["total"], view["shown"]) == (40, 1)


def test_a_bare_list_has_the_total_of_the_header() -> None:
    assert built([{"a": 1}], "300")["total"] == 300
    assert built([{"a": 1}], "not a number")["total"] == 1


def test_an_empty_list() -> None:
    empty: tuple[Any, ...] = ([], {"items": [], "total": 0}, {"status": "done", "output": []})
    for value in empty:
        view = built(value)
        assert (view["kind"], view["columns"], view["rows"]) == ("table", [], [])
        assert (view["total"], view["shown"]) == (0, 0)


def test_an_incident_is_a_record_flattened_one_level() -> None:
    view = built(
        {
            "id": "inc-1",
            "number": 1,
            "title": "Phishing",
            "owner": {"username": "ann", "team": {"name": "soc"}},
            "iocs": [{"value": "203.0.113.9"}],
            "closed_at": None,
        }
    )
    assert view["kind"] == "record"
    assert {f["name"]: f["value"] for f in view["fields"]} == {
        "id": "inc-1",
        "number": "1",
        "title": "Phishing",
        "owner.username": "ann",
        "owner.team.name": "soc",
        "iocs": '[{"value":"203.0.113.9"}]',
        "closed_at": "",
    }


def test_a_failed_query_says_why() -> None:
    view = built({"status": "failed", "error": "bad command", "output": []})
    assert view["kind"] == "record"


def test_anything_else_is_text_and_nothing_is_none() -> None:
    assert built(["a", "b"]) == {"kind": "text", "text": '["a","b"]', "meta": []}
    assert built(7) == {"kind": "text", "text": "7", "meta": []}
    nothing: tuple[Any, ...] = (None, "", {})
    for value in nothing:
        assert views.build(value) is None
    plain = views.text_view("not json {" + "x" * 9000)
    assert plain is not None and len(plain.text) == 4000 and plain.text.endswith("…")
    assert views.text_view("  \n ") is None


def test_rows_columns_and_cells_are_capped() -> None:
    rows = [{f"c{i}": "y" * 900 for i in range(40)} for _ in range(3)]
    view = built(rows)
    assert len(view["columns"]) == 30
    assert all(len(c) == 500 and c.endswith("…") for c in view["rows"][0])
    many = built({"output": [{"n": i} for i in range(1000)]})
    assert (many["total"], many["shown"], len(many["rows"])) == (1000, 200, 200)


def test_the_whole_view_stays_under_its_size() -> None:
    view = built([{f"c{i}": "é" * 500 for i in range(30)} for _ in range(200)])
    assert len(json.dumps(view, ensure_ascii=False).encode()) <= views.MAX_VIEW_BYTES
    assert 0 < view["shown"] == len(view["rows"]) < view["total"] == 200
    record = built({"id": "1", **{f"f{i}": "é" * 500 for i in range(200)}})
    assert len(record["fields"]) <= 60
    assert len(json.dumps(record, ensure_ascii=False).encode()) <= views.MAX_VIEW_BYTES


def test_hostile_values_can_be_stored() -> None:
    deep: Any = "x"
    for _ in range(100_000):
        deep = [deep]
    view = built([{"a\x00": "nul\x00 \ud800 \u202e<img src=x>", "deep": deep, "nan": float("nan")}])
    stored = json.dumps(view, ensure_ascii=False, allow_nan=False).encode("utf-8")
    assert b"\\u0000" not in stored and "\u202e".encode() not in stored
    assert "<img src=x>" in view["rows"][0][0]


def run(command: str, output: Any, status: str = "done", **more: Any) -> dict[str, Any]:
    ids = {"runId": "run-1", "entryId": "entry-1"}
    return {**ids, "command": command, "status": status, "output": output, **more}


RUN = [("command", "sentinelone-sdl-run-query"), ("status", "done")]


def siem(rows: Any, **more: Any) -> dict[str, Any]:
    output = {"columns": ["time", "user.email_addr", "status"], "rows": rows, **more}
    return run("sentinelone-sdl-run-query", output)


def test_columns_and_rows_are_a_table() -> None:
    rows = [[1798514996406, "user@example.invalid", "success"], [1], [2, "b", "c", "extra"]]
    view = built(siem(rows, matches=26.0, count=26))
    assert view["columns"] == ["time", "user.email_addr", "status"]
    assert view["rows"] == [
        ["1798514996406", "user@example.invalid", "success"],
        ["1", "", ""],
        ["2", "b", "c"],
    ]
    assert (view["total"], view["shown"]) == (26, 3)
    assert meta(view) == [*RUN, ("matches", "26.0"), ("count", "26")]
    assert built(siem(rows, count=1))["total"] == 3


def test_one_object_is_a_record_with_small_objects_flattened() -> None:
    output = {
        "alert": {"id": "a-1", "name": "Test alert"},
        "edge": {"node": {"id": "n-1"}, "big": {f"k{i}": i for i in range(9)}},
        "status": "RESOLVED",
        "severity": "HIGH",
    }
    view = built(run("sentinelone-sdl-get-alert", output))
    assert view["kind"] == "record"
    fields = {f["name"]: f["value"] for f in view["fields"]}
    assert list(fields) == [
        *("alert.id", "alert.name", "edge.node.id", "edge.big", "status", "severity"),
    ]
    assert fields["edge.big"].startswith('{"k0":0,')
    assert meta(view) == [("command", "sentinelone-sdl-get-alert"), ("status", "done")]


def test_a_reputation_is_a_record() -> None:
    output = {"kind": "ip", "value": "203.0.113.71", "verdict": "", "sources": [], "skipped": []}
    view = built(run("ip", output))
    assert view["kind"] == "record"
    assert [f["name"] for f in view["fields"]] == list(output)


def test_a_failed_run_is_its_error() -> None:
    error = "SentinelOne EDR answered 400: ids: 0: Not a valid Identifier."
    view = built(run("edr-get", "", "failed", error=error))
    assert (view["kind"], view["text"]) == ("text", error)
    assert meta(view) == [("command", "edr-get"), ("status", "failed"), ("error", error)]
    assert views.build(run("edr-get", "")) is None


def test_lists_of_names_are_joined() -> None:
    systems = [
        {"system": "Reputation", "commands": ["ip", "domain"]},
        {"system": "SentinelOne EDR", "commands": [f"command-{i}" for i in range(75)]},
    ]
    view = built({"systems": systems, "total": 84})
    assert view["columns"] == ["system", "commands"]
    assert view["rows"][0] == ["Reputation", "ip, domain"]
    cell = view["rows"][1][1]
    assert cell.startswith("command-0, command-1, ") and len(cell) == 500 and cell[-1] == "…"
    assert (view["total"], view["shown"]) == (2, 2)
    assert meta(view) == [("total", "84")]


def test_the_list_that_matters() -> None:
    output = {"data": [{"a": 1}, {"a": 2}], "pagination": {"next": "x"}, "source": "test"}
    view = built(run("list", output))
    assert (view["kind"], view["rows"]) == ("table", [["1"], ["2"]])
    assert meta(view)[2:] == [("source", "test")]
    two = built({"few": [{"a": 1}], "many": [{"b": 1}, {"b": 2}], "none": []})
    assert two["columns"] == ["b"]
    assert meta(two) == [("also", "few (1)")]
    assert built(run("list", [{"a": 1}]))["kind"] == "table"
    plain = built(run("cat", "line one"))
    assert (plain["kind"], plain["text"]) == ("text", "line one")


def test_the_caps_hold_on_a_large_query() -> None:
    view = built(siem([[i, "é" * 900, "x"] for i in range(5000)], count=5000))
    assert view["total"] == 5000 and 0 < view["shown"] == len(view["rows"]) <= 200
    assert all(len(cell) <= 500 for row in view["rows"] for cell in row)
    assert len(json.dumps(view, ensure_ascii=False).encode()) <= views.MAX_VIEW_BYTES


def test_the_size_holds_with_meta() -> None:
    columns = [f"{i}" + "é" * 300 for i in range(40)]
    extra = {f"m{i}": "é" * 900 for i in range(20)}
    output = {"columns": columns, "rows": [["é" * 900] * 40] * 500, **extra}
    view = built(run("é" * 900, output, error="é" * 900))
    assert len(view["meta"]) == 6 and len(view["columns"]) == 30
    assert all(len(m["value"]) <= 500 for m in view["meta"])
    record = built(run("é" * 900, {f"f{i}": "é" * 500 for i in range(200)}, error="é" * 900))
    for made in (view, record):
        assert len(json.dumps(made, ensure_ascii=False).encode()) <= views.MAX_VIEW_BYTES


@pytest.mark.parametrize(
    "output",
    [
        {"columns": [1, {"a": None}], "rows": [["x"]]},
        {"columns": ["a"], "rows": ["x", 3, None]},
        {"columns": "a", "rows": [["x"]]},
        {"columns": [], "rows": [["x"]]},
        {"columns": ["a\x00"], "rows": [["\x00\ud800"]], "count": -5},
        {"columns": ["a"], "rows": [["x"]], "count": 10**5000},
        {"columns": ["a"], "rows": [[10**5000, [10**5000]]], "count": 10**30},
        "\x00" * 10,
    ],
)
def test_a_hostile_query_never_raises(output: Any) -> None:
    view = views.build(run("q\x00", output, error="e\x00"))
    assert view is None or view.kind in ("table", "record", "text")
    if view is not None:
        stored = json.dumps(view.model_dump(), ensure_ascii=False).encode("utf-8")
        assert b"\\u0000" not in stored
    if isinstance(view, views.TableView):
        assert view.total == 1


@pytest.mark.parametrize(
    ("method", "template", "found"),
    [
        ("POST", "/api/playground/query", "query"),
        ("GET", "/api/playground/queries", "query"),
        ("GET", "/api/incidents", "incident"),
        ("GET", "/api/incidents/{incident_id}", "incident"),
        ("GET", "/api/incidents/{incident_id}/context", "incident"),
        ("GET", "/api/incidents/{incident_id}/iocs", "incident"),
        ("GET", "/api/incidents/by-number/{number}", "incident"),
        ("GET", "/api/model-view/{kind}/{ref}", "incident"),
        ("GET", "/api/search", "search"),
        ("GET", "/api/model-view/search", "search"),
        ("POST", "/api/query", "search"),
        ("POST", "/api/incidents/{incident_id}/notes", "action"),
        ("PATCH", "/api/incidents/{incident_id}", "action"),
        ("DELETE", "/api/incidents/{incident_id}", "action"),
        ("GET", "/api/evidence", "other"),
        ("GET", "/api/incidentsX", "other"),
        (None, None, "other"),
    ],
)
def test_the_category_of_a_call(method: str | None, template: str | None, found: str) -> None:
    assert views.category(method, template) == found
