"""The viewer keeps its independent panels and cancelled-run status available."""

from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient

from encomm_synapse.paths import db_path
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


class _Layout(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str | None]] = []
        self.ancestors: dict[str, tuple[str, ...]] = {}
        self.duplicates: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element_id = dict(attrs).get("id")
        if element_id:
            if element_id in self.ancestors:
                self.duplicates.add(element_id)
            self.ancestors[element_id] = tuple(item for _, item in self.stack if item)
        if tag not in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "source",
            "track",
            "wbr",
        }:
            self.stack.append((tag, element_id))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


def test_viewer_panels_are_separate_and_ids_are_unique(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    client = TestClient(create_app(root, tmp_path / "state"))
    page = client.get("/")
    assert page.status_code == 200
    layout = _Layout()
    layout.feed(page.text)
    assert not layout.duplicates
    for element in ("explorer-panel", "map-key", "sidebar-resize"):
        assert "viewer-left" in layout.ancestors[element]
    assert "map-stage" in layout.ancestors["canvas"]
    assert "map-stage" not in layout.ancestors["source-panel"]
    assert all(
        element in layout.ancestors for element in ("failures", "suspects", "checks", "feed")
    )
    assert 'src="static/layout.js"' in page.text


def test_cancelled_run_and_unmapped_coverage_reach_viewer(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    with Store(db_path(state)) as store:
        store.append_event(
            "test.run.finished",
            {"run_id": "cancelled", "cancelled": True, "totals": {"tests": 1382}},
        )
    client = TestClient(create_app(root, state))
    status = client.get("/api/tests/status").json()
    assert status["last_run"]["cancelled"] is True
    assert status["last_run"]["totals"]["tests"] == 1382
    assert status["coverage_tests"] == 0
    script = client.get("/static/app.js").text
    assert "Last run: cancelled after" in script
    assert "Coverage: not mapped yet (Run tests → Map tests)" in script
    assert "tests mapped" in script
