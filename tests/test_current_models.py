"""Subscription models come from the CLI's live catalog; updates are offered safely."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse import proc
from encomm_synapse.llm import cli, install
from encomm_synapse.llm.config import load_config
from encomm_synapse.server.hub import create_hub_app

BASE = "http://127.0.0.1:8765"
LIVE = json.dumps({"models": [{"slug": "gpt-6.1-terra"}, {"slug": "gpt-6.1-luna"}]}).encode()
BUNDLED = json.dumps({"models": [{"slug": "gpt-5.6-sol"}]}).encode()


def _codex(monkeypatch: pytest.MonkeyPatch, live: bytes | None) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(cli, "executable", lambda _preset: ["codex"])

    def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(list(args))
        if "--bundled" in args:
            return subprocess.CompletedProcess(args, 0, BUNDLED, b"")
        if live is None:
            return subprocess.CompletedProcess(args, 2, b"", b"unknown")
        return subprocess.CompletedProcess(args, 0, live, b"")

    monkeypatch.setattr(proc, "run", run)
    return calls


def test_live_catalog_is_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _codex(monkeypatch, LIVE)
    assert cli.models("codex") == ["gpt-6.1-terra", "gpt-6.1-luna"]
    assert calls == [["codex", "debug", "models"]]


def test_bundled_catalog_is_only_a_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _codex(monkeypatch, None)
    assert cli.models("codex") == ["gpt-5.6-sol"]
    assert calls[-1] == ["codex", "debug", "models", "--bundled"]


def test_refresh_adds_new_models_to_the_pickers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _codex(monkeypatch, LIVE)
    monkeypatch.setattr(cli, "status", lambda _preset: {"installed": True, "connected": True})
    monkeypatch.setattr(cli, "installed_version", lambda _preset: "0.154.0")
    monkeypatch.setattr(install, "latest_version", lambda _preset: "0.170.0")
    with TestClient(create_hub_app(tmp_path, watch=False), base_url=BASE) as client:
        result = client.post("/api/llm/cli/codex/refresh").json()
    assert result["models"] == ["gpt-6.1-terra", "gpt-6.1-luna"]
    models = {provider.model for provider in load_config(tmp_path).providers.values()}
    assert {"gpt-6.1-terra", "gpt-6.1-luna"} <= models
    # Refresh also says that a newer CLI (with newer models) exists.
    assert result["version"]["update_available"] is True
    assert result["version"]["latest"] == "0.170.0"


def test_update_offered_only_for_tools_synapse_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "installed_version", lambda _preset: "0.154.0")
    monkeypatch.setattr(install, "latest_version", lambda _preset: "0.169.0")
    monkeypatch.setattr(install, "managed", lambda _preset, _config: False)
    with TestClient(create_hub_app(tmp_path, watch=False), base_url=BASE) as client:
        outside = client.post("/api/llm/cli/codex/version").json()
        monkeypatch.setattr(install, "managed", lambda _preset, _config: True)
        inside = client.post("/api/llm/cli/gemini/version").json()
    assert outside["update_available"] is True
    assert "Codex" in outside["hint"]
    # A copy installed elsewhere is never touched: SYNAPSE offers its own copy in its prefix.
    assert "@openai/codex" in outside["command"] and "--prefix" in outside["command"]
    assert str((tmp_path / "npm").resolve()) in outside["command"]
    assert inside["update_available"] is True
    assert "@google/gemini-cli" in inside["command"] and "--prefix" in inside["command"]


def test_version_comparison() -> None:
    assert cli.newer("0.169.0", "0.154.0")
    assert not cli.newer("0.154.0", "0.154.0")
    assert not cli.newer("0.99.0", "0.154.0")
    assert not cli.newer(None, "1.0.0")


def test_installed_version_parses_cli_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "executable", lambda _preset: ["codex"])
    monkeypatch.setattr(
        proc,
        "run",
        lambda args, **_kwargs: subprocess.CompletedProcess(args, 0, b"codex-cli 0.154.0\n", b""),
    )
    assert cli.installed_version("codex") == "0.154.0"


def test_project_and_central_labels_do_not_repeat_the_model() -> None:
    web = Path(cli.__file__).parents[1] / "web"
    assert "name.endsWith(` · ${model}`) ? model : name" in (web / "llm.js").read_text("utf-8")
    assert "model.id.endsWith(` · ${model.model}`)" in (web / "ai.js").read_text("utf-8")


def test_gemini_refusal_is_remembered_without_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "gemini-account-unsupported"
    monkeypatch.setattr(cli, "_unsupported_marker", lambda _preset: marker)
    monkeypatch.setattr(cli, "status", lambda _preset: {"installed": True, "connected": True})
    assert cli.login_status("gemini")["unsupported"] is False
    cli._mark_unsupported("gemini", True)
    assert marker.read_text(encoding="utf-8") == "1\n"
    assert cli.login_status("gemini")["unsupported"] is True
    assert cli.login_status("codex")["unsupported"] is False
    cli._mark_unsupported("gemini", False)
    assert cli.login_status("gemini")["unsupported"] is False


# The catalog bundled in codex-cli 0.154.0 (rust-v0.154.0 models-manager/models.json),
# reduced to the fields SYNAPSE reads. Hidden entries are internal and never offered.
CODEX_0154 = {
    "models": [
        {"slug": "gpt-6-astra", "visibility": "list", "priority": 5},
        {"slug": "gpt-5.6-sol", "visibility": "list", "priority": 8},
        {"slug": "gpt-daybreak-blue-latest", "visibility": "hide", "priority": 11},
        {"slug": "gpt-5.5", "visibility": "list", "priority": 13},
        {"slug": "gpt-5.4", "visibility": "hide", "priority": 14},
        {"slug": "codex-auto-review", "visibility": "hide", "priority": 43},
        {"slug": "gpt-6.1-terra", "visibility": "list", "priority": 3},
        {"slug": "internal", "visibility": "none"},
    ]
}


def test_catalog_keeps_only_picker_models_in_codex_order() -> None:
    assert cli.codex_catalog(CODEX_0154) == [
        "gpt-6.1-terra",
        "gpt-6-astra",
        "gpt-5.6-sol",
        "gpt-5.5",
    ]
    assert cli.codex_catalog([{"slug": "a"}, {"slug": "b"}]) == ["a", "b"]
    assert cli.codex_catalog({"models": "broken"}) == []


def test_synapse_copy_wins_over_an_older_copy_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from encomm_synapse.runner import adapters

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    name = "codex.cmd" if sys.platform == "win32" else "codex"
    (elsewhere / name).write_text("", encoding="utf-8")
    (elsewhere / name).chmod(0o755)
    monkeypatch.setattr(adapters, "independent_node_path", lambda: str(elsewhere))
    monkeypatch.setattr(adapters, "outside_hermes", lambda _path: True)
    config = tmp_path / "config"
    on_path = shutil.which("codex", path=str(elsewhere))
    assert on_path is not None
    assert adapters.resolve_tool("codex", config) == [on_path]
    directory = config / "npm" if sys.platform == "win32" else config / "npm" / "bin"
    directory.mkdir(parents=True)
    own = directory / name
    own.write_text("", encoding="utf-8")
    own.chmod(0o755)
    assert adapters.resolve_tool("codex", config) == [str(own)]
    assert install.managed("codex", config)


def test_account_models_follow_the_cli_order_and_stale_ones_go_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.llm import accounts

    monkeypatch.setattr(cli, "status", lambda _preset: {"installed": True, "connected": True})
    monkeypatch.setattr(cli, "models", lambda _preset: ["gpt-5.6-sol", "gpt-5.5"])
    accounts.sync_account("codex", tmp_path)
    config = load_config(tmp_path)
    config.roles.a = accounts.provider_name("codex", "gpt-5.5")
    from encomm_synapse.llm.config import save_config

    save_config(config, tmp_path)
    monkeypatch.setattr(cli, "models", lambda _preset: ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-5.5"])
    assert accounts.sync_account("codex", tmp_path) is True
    config = load_config(tmp_path)
    assert [provider.model for provider in config.providers.values()] == [
        "gpt-6.2-sol",
        "gpt-6.1-terra",
        "gpt-5.5",
        "gpt-5.6-sol",
    ]
    assert config.roles.a == accounts.provider_name("codex", "gpt-5.5")
    assert accounts.sync_account("codex", tmp_path) is False
