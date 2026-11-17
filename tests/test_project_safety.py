"""Risky project choices require confirmation before registry mutation."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import cli, project_safety
from encomm_synapse.llm.config import LlmConfig, Provider, save_config
from encomm_synapse.project_safety import inspect_folder, looks_like_project
from encomm_synapse.projects import ProjectRegistry
from encomm_synapse.server import hub
from encomm_synapse.server.hub import create_hub_app


def test_roots_home_system_and_state_folders_are_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config"
    drive = Path(tmp_path.anchor)
    warning = inspect_folder(drive, config)
    assert warning is not None and "drive root" in warning.message
    assert not warning.confirmable  # The config directory is inside this drive.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    warning = inspect_folder(home, config)
    assert warning is not None and "home folder" in warning.message and warning.confirmable
    for variable in ("WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        system = tmp_path / variable.replace("(", "_").replace(")", "_")
        system.mkdir()
        monkeypatch.setenv(variable, str(system))
        warning = inspect_folder(system, config)
        assert warning is not None and warning.confirmable
        assert "Windows" in warning.message or "Program Files" in warning.message
        monkeypatch.delenv(variable)
    config.mkdir()
    warning = inspect_folder(config, config)
    assert warning is not None and not warning.confirmable
    warning = inspect_folder(tmp_path, config)
    assert warning is not None and not warning.confirmable


def test_marker_detection_and_early_file_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    warning = inspect_folder(root, config)
    assert warning is not None and warning.confirmable and "No project marker" in warning.message
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("pass\n", encoding="utf-8")
    assert looks_like_project(root)
    assert inspect_folder(root, config) is None
    monkeypatch.setattr(project_safety, "MAX_FILES", 2)
    for name in ("one.txt", "two.txt", "three.txt"):
        (root / name).touch()
    warning = inspect_folder(root, config)
    assert warning is not None and warning.confirmable and "20,000" in warning.message


@pytest.mark.parametrize(
    "name",
    [
        ".git",
        "pyproject.toml",
        "package.json",
        "go.mod",
        "Cargo.toml",
        "pom.xml",
        "build.gradle.kts",
        "project.sln",
        "CMakeLists.txt",
        "Gemfile",
    ],
)
def test_project_markers_are_recognized(tmp_path: Path, name: str) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / name).touch()
    assert looks_like_project(root)


def test_hub_warns_before_adding_and_confirmation_is_explicit(tmp_path: Path) -> None:
    root, config = tmp_path / "empty", tmp_path / "config"
    root.mkdir()
    with TestClient(
        create_hub_app(config, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        response = client.post("/api/projects", json={"path": str(root)})
        assert response.status_code == 409
        assert response.json()["confirmable"] is True
        assert ProjectRegistry(config).list() == []
        accepted = client.post("/api/projects", json={"path": str(root), "confirmed": True})
        assert accepted.status_code == 202
        assert len(ProjectRegistry(config).list()) == 1
        blocked = client.post("/api/projects", json={"path": str(tmp_path), "confirmed": True})
        assert blocked.status_code == 409
        assert blocked.json()["confirmable"] is False
        assert len(ProjectRegistry(config).list()) == 1


def test_folder_browser_identifies_project_markers(tmp_path: Path) -> None:
    browse = tmp_path / "browse"
    (browse / "project").mkdir(parents=True)
    (browse / "empty").mkdir()
    (browse / "project" / "package.json").write_text("{}\n", encoding="utf-8")
    with TestClient(
        create_hub_app(tmp_path / "config", watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        listing = client.get("/api/fs/list", params={"path": str(browse)}).json()
        assert {item["name"]: item["is_project"] for item in listing["dirs"]} == {
            "empty": False,
            "project": True,
        }


def test_cli_requires_confirmation_for_markerless_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from encomm_synapse import paths

    root, config = tmp_path / "empty", tmp_path / "config"
    root.mkdir()
    monkeypatch.setattr(paths, "default_config_dir", lambda: config)
    assert cli.main(["add", str(root)]) == 2
    assert "No project marker" in capsys.readouterr().err
    assert ProjectRegistry(config).list() == []
    assert cli.main(["add", str(root), "--add-anyway"]) == 0
    assert len(ProjectRegistry(config).list()) == 1


def test_existing_project_with_state_inside_is_not_indexed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    config = root / "config"
    project = ProjectRegistry(config).add(root)

    class UnexpectedIndexer:
        def __init__(self, root: Path, state: Path) -> None:
            raise AssertionError("unsafe target must not be indexed")

    monkeypatch.setattr(hub, "Indexer", UnexpectedIndexer)
    with TestClient(
        create_hub_app(config, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        item = client.get("/api/projects").json()[0]
        assert item["status"] == "error"
        assert "state is inside" in item["error"]
        assert client.post(f"/api/projects/{project.id}/retry").status_code == 400
        assert not (config / project.id).exists()


def test_indexing_error_is_redacted_stored_shown_and_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    (root / "app.py").write_text("pass\n", encoding="utf-8")
    save_config(
        LlmConfig(
            providers={
                "a": Provider(
                    kind="openai",
                    base_url="https://example.test/v1",
                    model="x",
                    api_key="secret-value",
                )
            }
        ),
        config,
    )
    fail = [True]

    class FakeIndexer:
        def __init__(self, root: Path, state: Path) -> None:
            pass

        def index(self) -> None:
            if fail[0]:
                raise ValueError("Could not index: secret-value")

    monkeypatch.setattr(hub, "Indexer", FakeIndexer)
    with TestClient(
        create_hub_app(config, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        identifier = client.post("/api/projects", json={"path": str(root)}).json()["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            project = client.get("/api/projects").json()[0]
            if project["status"] == "error":
                break
            time.sleep(0.05)
        assert project["status"] == "error"
        assert project["error"] == "Could not index: [REDACTED]"
        error_file = config / identifier / "index-error.txt"
        assert error_file.read_text(encoding="utf-8") == project["error"]
        fail[0] = False
        assert client.post(f"/api/projects/{identifier}/retry").status_code == 202
        while time.monotonic() < deadline:
            if client.get(f"/api/projects/{identifier}/status").json()["status"] == "ready":
                break
            time.sleep(0.05)
        assert client.get(f"/api/projects/{identifier}/status").json()["status"] == "ready"
        assert not error_file.exists()
