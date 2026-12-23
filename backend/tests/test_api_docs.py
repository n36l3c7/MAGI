"""``docs/api.md`` lists every route the application has, and no other."""

import re
from pathlib import Path

from magi.main import create_app

PAGE = Path(__file__).resolve().parents[2] / "docs" / "api.md"
ROW = re.compile(r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)` \|", re.MULTILINE)


def test_the_api_page_lists_every_route() -> None:
    listed = ROW.findall(PAGE.read_text(encoding="utf-8"))
    routes = {
        (method.upper(), path)
        for path, operations in create_app().openapi()["paths"].items()
        for method in operations
    }
    assert routes - set(listed) == set(), "add these routes to docs/api.md"
    assert set(listed) - routes == set(), "docs/api.md lists routes that do not exist"
    assert len(listed) == len(set(listed)), "docs/api.md lists a route twice"
