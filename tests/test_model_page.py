"""Explicit model actions use validated drafts without exposing saved secrets."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from encomm_synapse.llm.config import LlmConfig, Provider, save_config
from encomm_synapse.server import hub
from encomm_synapse.server.hub import create_hub_app


def test_draft_model_actions_preserve_masked_key_and_never_log_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = Provider(
        kind="openai", base_url="https://example.test/v1", model="one", api_key="secret-value"
    )
    save_config(LlmConfig(providers={"saved": provider}), tmp_path)
    seen: list[str | None] = []

    def fake_models(draft: Provider, timeout: float) -> list[str]:
        seen.append(draft.api_key)
        return ["one", "two"]

    def fake_complete(draft: Provider, system: str, user: str, timeout: float) -> str:
        seen.append(draft.api_key)
        return "ok"

    monkeypatch.setattr(hub, "models", fake_models)
    monkeypatch.setattr(hub, "complete", fake_complete)
    with TestClient(
        create_hub_app(tmp_path, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        public = client.get("/api/llm").json()
        assert "secret-value" not in str(public)
        draft = {"saved_name": "saved", "provider": public["providers"]["saved"]}
        assert seen == []
        listing = client.post("/api/llm/models", json=draft)
        assert listing.json() == {"models": ["one", "two"]}
        assert client.post("/api/llm/test", json=draft).json()["ok"]
        assert seen == ["secret-value", "secret-value"]
        foreign = client.post("/api/llm/models", json=draft, headers={"origin": "http://evil.test"})
        assert foreign.status_code == 403
        foreign_status = client.get("/api/llm/cli/codex", headers={"origin": "http://evil.test"})
        assert foreign_status.status_code == 403
        assert len(seen) == 2
        malformed = client.post("/api/llm/test", json={"provider": {"api_key": "secret-value"}})
        assert malformed.status_code == 400
        assert "secret-value" not in malformed.text


def test_models_page_offers_cards_and_explicit_actions(tmp_path: Path) -> None:
    with TestClient(
        create_hub_app(tmp_path, watch=False), base_url="http://127.0.0.1:8765"
    ) as client:
        page = client.get("/").text
        script = client.get("/static/llm.js").text
        assert "Add a model" in page
        assert page.index("Saved models") < page.index("Connect an account")
        assert page.index("Connect an account") < page.index("Use an API key instead")
        assert '<details id="llm-api-options">' in page
        assert "Z.AI GLM Coding Plan" in page
        assert "subscriptionNames" in script
        assert "Install and connect" in script
        assert "Models per diagnosis" in page
        assert "Find local models" in script
        assert "api/llm/models" in script
