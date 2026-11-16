"""Cross-language HTTP discovery, matching and test selection."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.analysis import _http_proximities, select_tests
from encomm_synapse.graph.http_links import match, normalise
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.model import Edge
from encomm_synapse.paths import db_path
from encomm_synapse.server.app import create_app
from encomm_synapse.store import Store


@pytest.mark.parametrize(
    ("client", "route", "expected"),
    [
        ("https://example.org/v1/items?q=1", "/v1/items/", 0.9),
        ("/items/${id}", "/items/<int:id>/", 0.7),
        ("/api/v1/items", "/v1/items", 0.4),
        ("/items", "/other", None),
    ],
)
def test_normalisation_and_confidence(client: str, route: str, expected: float | None) -> None:
    assert match({"url": client, "method": "GET"}, {"url": route, "method": "GET"}) == expected
    assert match({"url": client, "method": "POST"}, {"url": route, "method": "GET"}) is None
    assert normalise("/items/:item/") == "/items/{param}"


def test_failure_proximity_crosses_http_and_call_edges() -> None:
    edges = [
        Edge(src="client", dst="handler", kind="http", confidence=0.9),
        Edge(src="test", dst="client", kind="calls", confidence=0.9),
    ]
    assert _http_proximities({"handler": 1.0}, edges) == {
        "handler": 1.0,
        "client": 0.5,
        "test": 0.333333,
    }


def test_frameworks_clients_and_ambiguity(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    files = {
        "fast.py": (
            'router = APIRouter(prefix="/v1")\n@router.get("/fast/{id}")\ndef fast(id): return id\n'
        ),
        "includes.py": 'app.include_router(router, prefix="/api")\n',
        "flask.py": '@app.route("/flask", methods=["POST"])\ndef flask(): return 1\n',
        "blueprint.py": '@bp.get("/blue")\ndef blue(): return 1\n',
        "django.py": (
            'def view(request): return 1\nurlpatterns = [path("django/<int:id>/", view)]\n'
        ),
        "express.js": 'function express(req, res) { return 1; }\napp.get("/express", express);\n',
        "spring.java": (
            '@RequestMapping("/spring")\nclass Controller {\n'
            ' @GetMapping("/item")\n public String item() {return "";}\n'
            ' @RequestMapping(value="/other", method=RequestMethod.POST)\n'
            ' public String other() {return "";}\n}\n'
        ),
        "asp.cs": (
            '[Route("asp")]\nclass Controller {\n [HttpGet("item")]\n'
            ' public string Item() { return ""; }\n [HttpGet]\n [Route("plain")]\n'
            ' public string Plain() { return ""; }\n}\n'
        ),
        "serve.go": (
            "package app\nfunc handle(w int) {}\n"
            'func register() { http.HandleFunc("/golang", handle); r.GET("/gin", handle) }\n'
        ),
        "clients.js": (
            "function a(id) { return fetch(`/api/v1/fast/${id}`); }\n"
            'function b() { return axios.post("/flask"); }\n'
            'function c() { return $.get("/express"); }\n'
            'function d() { return axios({url: "/spring/item", method: "get"}); }\n'
            'function e() { return $.ajax({url: "/asp/item", method: "GET"}); }\n'
            'function f() { return fetch("/golang"); }\n'
            'function g() { return fetch("/django/42/"); }\n'
            'function h() { return fetch("/blue"); }\n'
            'function i() { return axios.post("/spring/other"); }\n'
            'function j() { return fetch("/asp/plain"); }\n'
            'function k() { return fetch("/gin"); }\n'
            'function l(id) { return axios({url: `/api/v1/fast/${id}`, method: "get"}); }\n'
        ),
        "client.py": 'def call():\n    return requests.post("/flask")\n',
    }
    for name, source in files.items():
        (root / name).write_text(source, encoding="utf-8")
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        edges = {
            (edge.src, edge.dst): edge.confidence for edge in store.edges() if edge.kind == "http"
        }
    for pair in [
        ("clients.js::a", "fast.py::fast"),
        ("clients.js::b", "flask.py::flask"),
        ("clients.js::c", "express.js::express"),
        ("clients.js::d", "spring.java::Controller.item"),
        ("clients.js::e", "asp.cs::Controller.Item"),
        ("clients.js::f", "serve.go::handle"),
        ("clients.js::g", "django.py::view"),
        ("client.py::call", "flask.py::flask"),
        ("clients.js::h", "blueprint.py::blue"),
        ("clients.js::i", "spring.java::Controller.other"),
        ("clients.js::j", "asp.cs::Controller.Plain"),
        ("clients.js::k", "serve.go::handle"),
        ("clients.js::l", "fast.py::fast"),
    ]:
        assert pair in edges
    assert edges[("clients.js::a", "fast.py::fast")] > 0
    with TestClient(create_app(root, state)) as client:
        payload = client.get("/api/http").json()
        assert payload["edges"]
        assert set(payload["unmatched"]) == {"routes", "calls"}


def test_ambiguous_edges_and_incremental_affected_js_test(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    handler = root / "api.py"
    handler.write_text('@app.get("/items")\ndef items(): return 1\n', encoding="utf-8")
    test = root / "client.test.js"
    test.write_text('function testItems() { return fetch("/items"); }\n', encoding="utf-8")
    Indexer(root, state).index()
    assert select_tests(state, ["api.py::items"]).test_ids == ["client.test.js::testItems"]
    with Store(db_path(state)) as store:
        edge = next(e for e in store.edges() if e.kind == "http")
        assert edge.confidence == 0.9
        store.replace_coverage({"python_test.py::test_items": ["api.py::items"]})
    assert "client.test.js::testItems" in select_tests(state, ["api.py::items"]).test_ids
    other = root / "other.py"
    other.write_text('@app.get("/items")\ndef another(): return 2\n', encoding="utf-8")
    LiveIndexer(root, state).run_once()
    with Store(db_path(state)) as store:
        edges = [e for e in store.edges() if e.kind == "http"]
        assert len(edges) == 2
        assert all(e.confidence == 0.45 for e in edges)
    other.unlink()
    LiveIndexer(root, state).run_once()
    with Store(db_path(state)) as store:
        edges = [e for e in store.edges() if e.kind == "http"]
        assert len(edges) == 1
        assert edges[0].confidence == 0.9


def test_text_containing_fetch_is_not_a_call(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "text.py").write_text(
        "def test_script(script):\n"
        '    assert script.count("fetch(") == 1 and "fetch(path, options)" in script\n',
        encoding="utf-8",
    )
    Indexer(root, state).index()
    with TestClient(create_app(root, state)) as client:
        assert client.get("/api/http").json()["unmatched"]["calls"] == []


def test_wrappers_constants_methods_and_nested_wrappers(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "routes.py").write_text(
        '@app.delete("/api/v1/items/{id}")\ndef remove(id): return id\n'
        '@app.get("/api/v1/items/{id}")\ndef get(id): return id\n',
        encoding="utf-8",
    )
    (root / "client.js").write_text(
        'const API = "/api";\n'
        'const BASE = API + "/v1";\n'
        "async function api(path, options) { return fetch(path, options); }\n"
        "function inner(path, options) { return api(path, options); }\n"
        "function outer(path, options) { return inner(path, options); }\n"
        'function deleteItem(id) { return outer(BASE + "/items/" + id, {method: "DELETE"}); }\n'
        "function getItem(id) { return api(`${BASE}/items/${id}`); }\n",
        encoding="utf-8",
    )
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        pairs = {(edge.src, edge.dst) for edge in store.edges() if edge.kind == "http"}
    assert ("client.js::deleteItem", "routes.py::remove") in pairs
    assert ("client.js::getItem", "routes.py::get") in pairs
    assert ("client.js::deleteItem", "routes.py::get") not in pairs


def test_wrapper_can_take_url_as_second_argument_and_cross_files(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "routes.py").write_text(
        '@app.get("/health")\ndef health(): return 1\n', encoding="utf-8"
    )
    (root / "helpers.js").write_text(
        "function request(method, path) { "
        "const options = {method}; return fetch(path, options); }\n",
        encoding="utf-8",
    )
    (root / "client.js").write_text(
        'function check() { return request("GET", "/health"); }\n', encoding="utf-8"
    )
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        pairs = {(edge.src, edge.dst) for edge in store.edges() if edge.kind == "http"}
    assert ("client.js::check", "routes.py::health") in pairs


def test_ajax_object_wrapper_and_typescript(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "routes.py").write_text(
        '@app.post("/api/items")\ndef post(): return 1\n', encoding="utf-8"
    )
    (root / "client.ts").write_text(
        'function send(path: string) { return $.ajax({url: path, method: "POST"}); }\n'
        'function go() { return send("/api/items"); }\n',
        encoding="utf-8",
    )
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        pairs = {(edge.src, edge.dst) for edge in store.edges() if edge.kind == "http"}
    assert ("client.ts::go", "routes.py::post") in pairs


def test_arrow_wrapper(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "routes.py").write_text('@app.get("/items")\ndef items(): return 1\n', encoding="utf-8")
    (root / "client.js").write_text(
        'const api = (path) => fetch(path);\nfunction go() { return api("/items"); }\n',
        encoding="utf-8",
    )
    Indexer(root, state).index()
    with Store(db_path(state)) as store:
        pairs = {(edge.src, edge.dst) for edge in store.edges() if edge.kind == "http"}
    assert ("client.js::go", "routes.py::items") in pairs
