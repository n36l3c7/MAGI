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
        ["WS-2", "1.5", "", "", '{"name":"cmd.exe"}', '["a"]'],
    ]
    assert (view["total"], view["shown"]) == (2, 2)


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
        assert built(value) == {"kind": "table", "columns": [], "rows": [], "total": 0, "shown": 0}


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
        "owner.team": '{"name":"soc"}',
        "iocs": '[{"value":"203.0.113.9"}]',
        "closed_at": "",
    }


def test_a_failed_query_says_why() -> None:
    view = built({"status": "failed", "error": "bad command", "output": []})
    assert view["kind"] == "record"


def test_anything_else_is_text_and_nothing_is_none() -> None:
    assert built(["a", "b"]) == {"kind": "text", "text": '["a","b"]'}
    assert built(7) == {"kind": "text", "text": "7"}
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
