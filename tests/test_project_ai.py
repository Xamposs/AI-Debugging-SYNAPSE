"""Project choices resolve against central models without moving credentials."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.cli import _build_parser
from encomm_synapse.llm.config import LlmConfig, Provider, Roles, load_config, save_config
from encomm_synapse.llm.project_ai import ProjectAI, resolve_project_ai, save_project_ai
from encomm_synapse.server import diagnosis as diagnosis_server
from encomm_synapse.server.app import create_app


def central() -> LlmConfig:
    return LlmConfig(
        providers={
            "first": Provider(
                kind="openai", base_url="https://one.test/v1", model="one", api_key="secret-value"
            ),
            "second": Provider(kind="openai", base_url="https://two.test/v1", model="two"),
        },
        roles=Roles(a="first"),
        default_mode="single",
        favorites=["second"],
    )


def test_project_default_override_and_invalid_reference(tmp_path: Path) -> None:
    root, state, config_dir = tmp_path / "root", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    config = central()
    save_config(config, config_dir)
    app = create_app(root, state, config_dir=config_dir)
    with TestClient(app) as client:
        default = client.get("/api/ai").json()
        assert default["using_default"] is True
        assert default["roles"]["a"] == "first"
        assert default["favorites"] == ["second"]
        assert {item["provider"] for item in default["models"]} == {"one.test", "two.test"}
        assert "secret-value" not in str(default)
        choice: dict[str, Any] = {
            "mode": "pair",
            "roles": {"a": "second", "b": "first", "arbiter": None},
        }
        response = client.put("/api/ai", json=choice)
        assert response.status_code == 200
        assert response.json()["using_default"] is False
        assert response.json()["roles"]["a"] == "second"
        assert "secret-value" not in (state / "ai.json").read_text(encoding="utf-8")
        assert load_config(config_dir).roles.a == "first"
        before = (state / "ai.json").read_bytes()
        choice["roles"]["a"] = "missing"
        assert client.put("/api/ai", json=choice).status_code == 400
        assert (state / "ai.json").read_bytes() == before
        removed = config.model_dump()
        del removed["providers"]["second"]
        removed["favorites"] = []
        save_config(LlmConfig.model_validate(removed), config_dir)
        assert "unavailable model" in client.get("/api/ai").json()["error"]
        assert client.post("/api/diagnose").status_code == 400
        save_config(config, config_dir)
        assert client.put("/api/ai", json={"use_default": True}).json()["using_default"] is True
        assert not (state / "ai.json").exists()


def test_service_uses_project_choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, state, config_dir = tmp_path / "root", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    config = central()
    save_config(config, config_dir)
    save_project_ai(state, ProjectAI(mode="pair", roles=Roles(a="second", b="first")), config)
    seen: list[LlmConfig] = []
    finished = threading.Event()

    def fake_diagnose(
        _root: Path, _state: Path, selected: LlmConfig, **kwargs: Any
    ) -> dict[str, Any]:
        seen.append(selected)
        finished.set()
        return {}

    monkeypatch.setattr(diagnosis_server, "diagnose", fake_diagnose)
    service = diagnosis_server.DiagnosisService(root, state, config_dir)
    service.start()
    assert finished.wait(5)
    assert seen[0].roles.a == "second"
    assert seen[0].roles.b == "first"
    assert seen[0].default_mode == "pair"
    assert resolve_project_ai(config, state)[1] is False


def test_project_model_metadata_redacts_keys_from_provider_host(tmp_path: Path) -> None:
    root, state, config_dir = tmp_path / "root", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    config = LlmConfig(
        providers={
            "one": Provider(
                kind="openai",
                base_url="https://secret-value.example/v1",
                model="one",
                api_key="secret-value",
            )
        },
        roles=Roles(a="one"),
    )
    save_config(config, config_dir)
    with TestClient(create_app(root, state, config_dir=config_dir)) as client:
        response = client.get("/api/ai")
        assert response.status_code == 200
        assert "secret-value" not in response.text


def test_cli_accepts_one_run_model_overrides() -> None:
    args = _build_parser().parse_args(
        [
            "diagnose",
            "project",
            "--mode",
            "pair",
            "--model-a",
            "first",
            "--model-b",
            "second",
            "--model-referee",
            "third",
        ]
    )
    assert (args.mode, args.model_a, args.model_b, args.model_arbiter) == (
        "pair",
        "first",
        "second",
        "third",
    )


def test_cli_overrides_do_not_change_saved_project_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace

    from encomm_synapse import analysis, cli, paths
    from encomm_synapse.diagnosis import consensus
    from encomm_synapse.llm import config as config_module

    root, state, config_dir = tmp_path / "root", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    config = central()
    save_config(config, config_dir)
    save_project_ai(state, ProjectAI(mode="pair", roles=Roles(a="second", b="first")), config)
    before = (state / "ai.json").read_bytes()
    seen: list[LlmConfig] = []

    class FakeIndexer:
        def __init__(self, root: Path, state: Path) -> None:
            pass

        def index(self) -> None:
            pass

    def fake_diagnose(
        _root: Path, _state: Path, selected: LlmConfig, **kwargs: Any
    ) -> dict[str, Any]:
        seen.append(selected)
        return {
            "status": "unverified",
            "root_cause_node": None,
            "explanation": "",
            "answers": [],
            "patch_path": None,
        }

    monkeypatch.setattr(paths, "default_config_dir", lambda: config_dir)
    monkeypatch.setattr(config_module, "default_config_dir", lambda: config_dir)
    monkeypatch.setattr(cli, "Indexer", FakeIndexer)
    monkeypatch.setattr(
        analysis, "current_test_state", lambda _state: SimpleNamespace(failures=[1])
    )
    monkeypatch.setattr(consensus, "diagnose", fake_diagnose)
    assert (
        cli.main(
            [
                "diagnose",
                str(root),
                "--state-dir",
                str(state),
                "--mode",
                "pair",
                "--model-a",
                "first",
                "--model-b",
                "second",
            ]
        )
        == 0
    )
    assert (seen[0].roles.a, seen[0].roles.b) == ("first", "second")
    assert (state / "ai.json").read_bytes() == before
    assert load_config(config_dir).roles.a == "first"
    assert "secret-value" not in capsys.readouterr().out


def test_mcp_diagnosis_uses_project_choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from encomm_synapse.diagnosis import consensus
    from encomm_synapse.llm import config as config_module
    from encomm_synapse.mcp_server import create_mcp_server

    root, state, config_dir = tmp_path / "root", tmp_path / "state", tmp_path / "config"
    root.mkdir()
    config = central()
    save_config(config, config_dir)
    save_project_ai(state, ProjectAI(mode="pair", roles=Roles(a="second", b="first")), config)
    seen: list[LlmConfig] = []

    def fake_diagnose(
        _root: Path, _state: Path, selected: LlmConfig, **kwargs: Any
    ) -> dict[str, Any]:
        seen.append(selected)
        return {"status": "unverified", "patch_path": None}

    monkeypatch.setattr(config_module, "default_config_dir", lambda: config_dir)
    monkeypatch.setattr(consensus, "diagnose", fake_diagnose)
    server = create_mcp_server(root, state)
    asyncio.run(server.call_tool("synapse_diagnose", {}))
    assert (seen[0].roles.a, seen[0].roles.b) == ("second", "first")
