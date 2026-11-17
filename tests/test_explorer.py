"""Read-only source browsing and traversal protection."""

from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from encomm_synapse.live.snapshots import save_versions
from encomm_synapse.paths import db_path
from encomm_synapse.server.app import create_app
from encomm_synapse.server.explorer import _target
from encomm_synapse.store import Store


def test_source_chunks_changed_lines_and_access_boundaries(tmp_path: Path) -> None:
    root, state = tmp_path / "project", tmp_path / "state"
    root.mkdir()
    source = root / "example.py"
    original = "first\nsecond\nthird\n"
    source.write_text(original, encoding="utf-8")
    (root / "binary.bin").write_bytes(b"\0\xff")
    (root / "large.txt").write_bytes(b"a" * 1_000_001)
    with Store(db_path(state)) as store:
        indexed = store.append_event("graph.indexed", {})
        save_versions(state, store, indexed.seq, {"example.py": original.encode()})
        store.append_event("test.run.started", {})
    source.write_text("first\nchanged\nthird\nfourth\n", encoding="utf-8")
    with TestClient(
        create_app(root, state, allowed_hosts=["127.0.0.1"]), base_url="http://127.0.0.1:8765"
    ) as client:
        listing = client.get("/api/explorer").json()
        assert "example.py" in listing["files"]
        result = client.get("/api/source", params={"path": "example.py", "start": 2, "end": 3})
        assert result.json()["lines"] == ["changed", "third"]
        assert result.json()["changed"] == [2]
        for path in (
            "../outside",
            "C:/outside",
            "/outside",
            "dir/../example.py",
            "dir\\example.py",
        ):
            assert client.get("/api/source", params={"path": path}).status_code == 400
        assert client.get("/api/source", params={"path": "binary.bin"}).status_code == 415
        assert client.get("/api/source", params={"path": "large.txt"}).status_code == 413
        assert (
            client.get(
                "/api/source", params={"path": "example.py", "start": 1, "end": 501}
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/api/source", params={"path": "example.py"}, headers={"origin": "http://evil.test"}
            ).status_code
            == 403
        )
        assert (
            client.get("/api/explorer", headers={"sec-fetch-site": "cross-site"}).status_code == 403
        )
    assert source.read_text(encoding="utf-8") == "first\nchanged\nthird\nfourth\n"


def test_resolved_link_outside_project_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    linked = root / "link.txt"
    original = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        return outside if path == linked else original(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(HTTPException) as error:
        _target(root, "link.txt")
    assert error.value.status_code == 400
