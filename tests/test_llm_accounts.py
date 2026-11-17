"""Subscription account synchronization is reflected in every model picker."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from encomm_synapse import proc
from encomm_synapse.llm import accounts, cli
from encomm_synapse.llm.config import LlmConfig, Provider, Roles, load_config, save_config
from encomm_synapse.server import hub
from encomm_synapse.server.diagnosis import DiagnosisService, install_diagnosis_api
from encomm_synapse.server.hub import create_hub_app

BASE = "http://127.0.0.1:8765"


def test_connected_account_fills_roles_and_projects_keep_existing_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "status", lambda _preset: {"installed": True, "connected": True})
    monkeypatch.setattr(cli, "models", lambda preset: list(cli.MODELS[preset]))
    assert accounts.sync_account("codex", tmp_path)
    config = load_config(tmp_path)
    default_name = accounts.provider_name("codex", cli.MODELS["codex"][0])
    assert config.roles.a == default_name
    assert config.default_mode == "single"
    assert all(
        provider.cli == "codex" for provider in config.providers.values() if provider.kind == "cli"
    )

    existing = Provider(kind="openai", base_url="https://example.test/v1", model="existing-model")
    save_config(
        LlmConfig(
            providers={"existing": existing},
            roles=Roles(a="existing"),
            default_mode="pair",
        ),
        tmp_path / "roles-preserved",
    )
    assert accounts.sync_account("gemini", tmp_path / "roles-preserved")
    preserved = load_config(tmp_path / "roles-preserved")
    assert preserved.roles.a == "existing"
    assert preserved.default_mode == "pair"


def test_connected_status_populates_central_picker_and_cli_model_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli,
        "login_status",
        lambda _preset: {"installed": True, "connected": True},
    )
    monkeypatch.setattr(cli, "models", lambda _preset: ["gemini-3.5-flash", "custom"])
    with TestClient(create_hub_app(tmp_path / "config", watch=False), base_url=BASE) as client:
        assert client.get("/api/llm/cli/gemini").json()["connected"] is True
        config = client.get("/api/llm").json()
        model_name = accounts.provider_name("gemini", "gemini-3.5-flash")
        assert config["roles"]["a"] == model_name
        assert model_name in config["providers"]
        assert accounts.provider_name("gemini", "custom") in config["providers"]
        assert accounts.provider_name("gemini", "gemini-2.5-pro") not in config["providers"]
        assert client.get("/api/llm/cli/gemini/models").json() == {
            "models": ["gemini-3.5-flash", "custom"]
        }


def test_default_hub_startup_syncs_connected_accounts_in_background(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finished = threading.Event()
    called: list[Path] = []

    def fake_sync(config_dir: Path) -> dict[str, bool]:
        called.append(config_dir)
        finished.set()
        return {}

    monkeypatch.setattr(hub, "default_config_dir", lambda: tmp_path)
    monkeypatch.setattr(hub, "sync_all", fake_sync)
    with TestClient(create_hub_app(tmp_path, watch=False), base_url=BASE):
        assert finished.wait(timeout=3)
    assert called == [tmp_path]


def test_project_ai_picker_labels_subscription_models(tmp_path: Path) -> None:
    root = tmp_path / "project"
    state = tmp_path / "state"
    config_dir = tmp_path / "config"
    root.mkdir()
    state.mkdir()
    name = accounts.provider_name("qwen", cli.MODELS["qwen"][0])
    save_config(
        LlmConfig(
            providers={
                name: Provider(kind="cli", cli="qwen", base_url="", model=cli.MODELS["qwen"][0])
            },
            roles=Roles(a=name),
            default_mode="single",
        ),
        config_dir,
    )
    app = FastAPI()
    install_diagnosis_api(app, DiagnosisService(root, state, config_dir))
    with TestClient(app, base_url=BASE) as client:
        data = client.get("/api/ai").json()
    assert any(
        model["id"] == name and model["provider"] == accounts.ACCOUNT_LABELS["qwen"]
        for model in data["models"]
    )


def test_gemini_model_list_uses_cli_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "executable", lambda _preset: ["gemini"])
    monkeypatch.setattr(
        proc,
        "run",
        lambda args, **_kwargs: subprocess.CompletedProcess(
            args,
            0,
            b"Available models: auto, gemini-2.5-pro, gemini-3.5-flash, gemini-3.1-flash-lite",
            b"",
        ),
    )
    assert cli.models("gemini") == [
        "auto",
        "gemini-2.5-pro",
        "gemini-3.5-flash",
        "gemini-3.1-flash-lite",
    ]
