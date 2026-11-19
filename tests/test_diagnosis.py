"""Diagnosis provider, patch, consensus, API and secret-safety checks."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import shutil
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolResult

from encomm_synapse.diagnosis import consensus
from encomm_synapse.diagnosis.consensus import diagnose, parse_answer
from encomm_synapse.diagnosis.context import build_context
from encomm_synapse.diagnosis.verify import patch_paths, verify_patch
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.llm.client import LlmError, complete
from encomm_synapse.llm.config import LlmConfig, Provider, Roles, save_config
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.server.app import create_app
from encomm_synapse.server.hub import create_hub_app

FIXTURE = Path(__file__).parent / "fixtures" / "py_failing"
SECRET = "sk-test-SECRET-123"


class FakeServer(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests: list[dict[str, Any]] = []
        self.answers: dict[str, list[Any]] = {}


class Handler(BaseHTTPRequestHandler):
    server: FakeServer

    def do_POST(self) -> None:
        size = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(size))
        self.server.requests.append(
            {"path": self.path, "headers": dict(self.headers), "body": body}
        )
        queue = self.server.answers.setdefault(body["model"], [])
        answer = (
            queue.pop(0)
            if queue
            else {
                "root_cause_node": "calc/core.py::checked",
                "explanation": "bad",
                "confidence": 0.5,
                "patch": "",
            }
        )
        if answer == "401":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(SECRET.encode())
            return
        if answer == "timeout":
            time.sleep(0.2)
            return
        content = answer if isinstance(answer, str) else json.dumps(answer)
        response: dict[str, Any] = (
            {"content": [{"type": "text", "text": content}]}
            if self.path == "/v1/messages"
            else {"choices": [{"message": {"content": content}}]}
        )
        response["usage"] = {"input_tokens": 10, "output_tokens": 5}
        data = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def fake_server() -> Iterator[FakeServer]:
    server = FakeServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def provider(
    server: FakeServer, model: str, *, kind: str = "openai", key: str | None = None
) -> Provider:
    return Provider.model_validate(
        {
            "kind": kind,
            "base_url": f"http://127.0.0.1:{server.server_port}"
            + ("/v1" if kind == "openai" else ""),
            "model": model,
            "api_key": key,
        }
    )


def answer(node: str = "calc/core.py::checked", patch: str = "", **extra: Any) -> dict[str, Any]:
    return {
        "root_cause_node": node,
        "explanation": "evidence",
        "confidence": 0.7,
        "patch": patch,
        **extra,
    }


def snapshot(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def diff(path: str, old: str, new: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), fromfile="a/" + path, tofile="b/" + path
        )
    )


@pytest.fixture
def failing_project(tmp_path: Path) -> tuple[Path, Path]:
    root, state = tmp_path / "project", tmp_path / "state"
    shutil.copytree(FIXTURE, root)
    Indexer(root, state).index()
    summary = TestRunner(root, state).run()
    assert summary.totals["failed"] == 1
    return root, state


def test_provider_protocols_timeout_and_redaction(fake_server: FakeServer) -> None:
    openai = provider(fake_server, "open", key=SECRET)
    openai.headers = {"X-Extra": "extra-secret"}
    fake_server.answers["open"] = ["ok", "401", "timeout"]
    assert complete(openai, "system", "user", 2) == "ok"
    request = fake_server.requests[-1]
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["Authorization"] == "Bearer " + SECRET
    assert request["headers"]["X-Extra"] == "extra-secret"
    assert request["body"]["messages"][0]["content"] == "system"
    with pytest.raises(LlmError) as error:
        complete(openai, "", "", 2)
    assert SECRET not in str(error.value)
    with pytest.raises(LlmError):
        complete(openai, "", "", 0.03)
    anthropic = provider(fake_server, "anthropic", kind="anthropic")
    fake_server.answers["anthropic"] = ["response"]
    assert complete(anthropic, "system", "user", 2) == "response"
    request = fake_server.requests[-1]
    assert request["path"] == "/v1/messages"
    assert "Authorization" not in request["headers"]
    assert request["headers"]["Anthropic-Version"] == "2023-06-01"
    assert request["body"]["max_tokens"] == 8192
    fake_server.answers["local"] = ["local response"]
    assert complete(provider(fake_server, "local"), "", "", 2) == "local response"
    assert "Authorization" not in fake_server.requests[-1]["headers"]


def test_json_extraction_and_retry(fake_server: FakeServer) -> None:
    assert (
        parse_answer("```json\n" + json.dumps(answer()) + "\n```").root_cause_node
        == "calc/core.py::checked"
    )
    fake_server.answers["a"] = ["invalid", json.dumps(answer())]
    record = consensus._ask(provider(fake_server, "a"), "context", 2, time.monotonic() + 5)
    assert record["root_cause_node"] == "calc/core.py::checked"
    assert record["usage"] == {"input_tokens": 20, "output_tokens": 10}
    assert record["model_calls"] == 2
    assert consensus.RETRY in fake_server.requests[-1]["body"]["messages"][1]["content"]
    fake_server.answers["a"] = [json.dumps(answer("not-a-node")), json.dumps(answer())]
    assert (
        consensus._ask(
            provider(fake_server, "a"),
            "context",
            2,
            time.monotonic() + 5,
            {"calc/core.py::checked"},
        )["root_cause_node"]
        == "calc/core.py::checked"
    )
    fake_server.answers["a"] = ["invalid", "still invalid"]
    assert (
        consensus._ask(provider(fake_server, "a"), "", 2, time.monotonic() + 5)["verdict"]
        == "invalid"
    )


def test_precise_answer_rejection_reasons(fake_server: FakeServer) -> None:
    provider_a = provider(fake_server, "a")
    cases: list[tuple[list[Any], str]] = [
        (["not json", "still not json"], "invalid_json"),
        ([{"root_cause_node": "node"}, {"root_cause_node": "node"}], "schema_error: explanation"),
        ([answer("unknown"), answer("unknown")], "unknown_node"),
        (["401"], "provider_error"),
    ]
    for responses, expected in cases:
        fake_server.answers["a"] = responses
        result = consensus._ask(provider_a, "", 2, time.monotonic() + 5, {"node"})
        assert result["error"] == expected


def test_unlisted_indexed_node_gets_source_followup_in_same_round(
    fake_server: FakeServer,
    failing_project: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, state = failing_project
    hidden = root / "calc" / "hidden.py"
    hidden.write_text(f"def hidden():\n    return '{SECRET}'\n", encoding="utf-8")
    Indexer(root, state).index()
    initial = build_context(root, state, 60000)
    node_id = "calc/hidden.py::hidden"
    assert node_id not in initial
    fake_server.answers["a"] = [answer(node_id, "FIX")] * 4
    monkeypatch.setattr(
        consensus, "verify_patch", lambda *_args, **_kwargs: {"verdict": "fixed", "patch": ""}
    )
    config = LlmConfig(providers={"a": provider(fake_server, "a", key=SECRET)}, roles=Roles(a="a"))
    result = diagnose(root, state, config)
    assert result["root_cause_node"] == node_id
    assert result["answers"][0]["model_calls"] == 2
    assert len(result["answers"]) == 2
    messages = fake_server.requests[1]["body"]["messages"]
    assert [message["role"] for message in messages] == ["system", "user", "assistant", "user"]
    assert "Source you asked about" in messages[-1]["content"]
    assert "def hidden" in messages[-1]["content"]
    assert SECRET not in messages[-1]["content"]
    assert "[REDACTED]" in messages[-1]["content"]


def test_context_lists_two_hop_candidates(failing_project: tuple[Path, Path]) -> None:
    root, state = failing_project
    path = root / "calc" / "core.py"
    text = path.read_text(encoding="utf-8").replace(
        "return sum(checked(v) for v in values)",
        "return first(sum(checked(v) for v in values))",
    )
    path.write_text(
        text
        + "\n\ndef first(value):\n    return second(value)\n"
        + "\n\ndef second(value):\n    return value\n",
        encoding="utf-8",
    )
    Indexer(root, state).index()
    context = build_context(root, state, 60000)
    candidates = context.split("# Other candidates\n", 1)[1].split("\n\n# Source", 1)[0]
    assert "calc/core.py::first, calc/core.py:" in candidates
    assert "calc/core.py::second, calc/core.py:" in candidates


def test_real_patch_verdicts_and_target_snapshot(failing_project: tuple[Path, Path]) -> None:
    root, state = failing_project
    before = snapshot(root)
    old = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = old.replace('raise ValueError(f"negative value: {value}")', "return value")
    no_effect = old.replace('f"negative value: {value}"', 'f"still negative: {value}"')
    regressed = fixed.replace("    return value\n\n\n", "    return value + 1\n\n\n")
    directory = state / "diagnosis" / "verification"
    directory.mkdir(parents=True)
    for index, (patch, expected) in enumerate(
        [
            (diff("calc/core.py", old, fixed), "fixed"),
            (diff("calc/core.py", old, no_effect), "no_effect"),
            (diff("calc/core.py", old, regressed), "regressed"),
            ("broken diff", "does_not_apply"),
            (diff("tests/test_calc.py", "old\n", "new\n"), "rejected_test_edit"),
        ]
    ):
        assert (
            verify_patch(root, state, directory, "a", index, patch, timeout=60)["verdict"]
            == expected
        )
        assert snapshot(root) == before
    assert patch_paths("diff --git a/../escape b/../escape\n") is None
    assert patch_paths("diff --git a/a b/a\nnew file mode 120000\n") is None
    kept = verify_patch(
        root, state, directory, "b", 0, diff("calc/core.py", old, fixed), timeout=60, keep_work=True
    )
    assert kept["verdict"] == "fixed"
    assert (state / "work" / "b" / "calc" / "core.py").read_text(encoding="utf-8") == fixed
    assert (state / "work" / "a" / "calc" / "core.py").read_text(encoding="utf-8") == old
    assert snapshot(root) == before


def test_context_includes_evidence_and_respects_limit(failing_project: tuple[Path, Path]) -> None:
    root, state = failing_project
    context = build_context(root, state, 60000)
    assert "# Current failures" in context
    assert "# Failure paths" in context
    assert "# Suspects" in context
    assert "# Source" in context
    assert "calc/core.py::checked" in context
    assert "1: def checked" in context
    assert len(build_context(root, state, 120)) <= 120


def test_diagnose_one_problem_uses_its_failure_ids(
    fake_server: FakeServer, failing_project: tuple[Path, Path]
) -> None:
    from encomm_synapse.problems import problems

    root, state = failing_project
    problem = problems(state, root)[0]
    old = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = old.replace('raise ValueError(f"negative value: {value}")', "return value")
    fake_server.answers["a"] = [answer(patch=diff("calc/core.py", old, fixed))]
    config = LlmConfig(providers={"a": provider(fake_server, "a")}, roles=Roles(a="a"))
    result = diagnose(root, state, config, problem_id=problem["id"])
    assert result["problem_id"] == problem["id"]
    assert result["failure_ids"] == [test["test_id"] for test in problem["tests"]]
    assert result["status"] == "verified"


def test_verification_refuses_to_copy_a_configured_secret(
    failing_project: tuple[Path, Path],
) -> None:
    root, state = failing_project
    (root / "secret.txt").write_text(SECRET, encoding="utf-8")
    old = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = old.replace('raise ValueError(f"negative value: {value}")', "return value")
    directory = state / "diagnosis" / "secret-check"
    directory.mkdir(parents=True)
    result = verify_patch(
        root,
        state,
        directory,
        "a",
        0,
        diff("calc/core.py", old, fixed),
        timeout=60,
        secret_values=(SECRET,),
        keep_work=True,
    )
    assert result["verdict"] == "unverified"
    assert not (state / "work" / "a").exists()
    assert all(
        SECRET.encode() not in path.read_bytes() for path in state.rglob("*") if path.is_file()
    )


def test_newly_configured_secret_purges_an_existing_work_copy(
    failing_project: tuple[Path, Path],
) -> None:
    root, state = failing_project
    (root / "secret.txt").write_text(SECRET, encoding="utf-8")
    original = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = original.replace('raise ValueError(f"negative value: {value}")', "return value")
    directory = state / "diagnosis" / "new-secret"
    directory.mkdir(parents=True)
    patch = diff("calc/core.py", original, fixed)
    assert verify_patch(root, state, directory, "a", 0, patch, timeout=60)["verdict"] == "fixed"
    assert (state / "work" / "a" / "secret.txt").is_file()
    result = verify_patch(
        root, state, directory, "a", 1, patch, timeout=60, secret_values=(SECRET,)
    )
    assert result["verdict"] == "unverified"
    assert not (state / "work" / "a").exists()
    assert list((state / "work" / "a-state" / "runs").glob("*/synapse.db"))


def test_config_masks_and_origin(fake_server: FakeServer, tmp_path: Path) -> None:
    app = create_hub_app(tmp_path / "config", watch=False, allowed_hosts=["testserver"])
    client = TestClient(app)
    cfg = LlmConfig(providers={"a": provider(fake_server, "a", key=SECRET)}, roles=Roles(a="a"))
    response = client.put("/api/llm", json=cfg.model_dump(mode="json"))
    assert response.status_code == 200
    assert SECRET not in response.text
    visible = response.json()
    assert visible["providers"]["a"]["api_key"].startswith("••••")
    assert client.put("/api/llm", json=visible).status_code == 200
    assert SECRET not in client.get("/api/llm").text
    test_response = client.post("/api/llm/test/a")
    assert test_response.json()["ok"] is True
    assert SECRET not in test_response.text
    invalid = cfg.model_dump(mode="json")
    invalid["providers"]["a"]["base_url"] = SECRET
    error_response = client.put("/api/llm", json=invalid)
    assert error_response.status_code == 400
    assert "base_url" in error_response.text
    assert SECRET not in error_response.text
    assert (
        client.put("/api/llm", json=visible, headers={"Origin": "http://evil.test"}).status_code
        == 403
    )


def test_consensus_review_arbiter_and_secrets(
    fake_server: FakeServer, failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = failing_project
    cfg = LlmConfig(
        providers={
            "a": provider(fake_server, "a", key=SECRET),
            "b": provider(fake_server, "b"),
            "judge": provider(fake_server, "judge"),
        },
        roles=Roles(a="a", b="b", arbiter="judge"),
        max_rounds=1,
        timeout_s=2,
    )
    fake_server.answers["a"] = [answer(), answer()]
    fake_server.answers["b"] = [answer("calc/core.py::add_all"), answer("calc/core.py::add_all")]
    fake_server.answers["judge"] = [answer(choice="b")]
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"]) == ("arbitrated", "b")
    assert all({"copy_ms", "index_ms", "tests_ms"} <= item.keys() for item in result["answers"])
    a_requests = [item for item in fake_server.requests if item["body"]["model"] == "a"]
    assert "calc/core.py::add_all" in a_requests[-1]["body"]["messages"][1]["content"]
    assert "verdict" in a_requests[-1]["body"]["messages"][1]["content"]
    assert all(
        SECRET.encode() not in path.read_bytes() for path in state.rglob("*") if path.is_file()
    )
    assert not list((state / "diagnosis" / result["id"]).glob("work-*"))
    fake_server.answers["a"] = ["401"]
    fake_server.answers["b"] = [answer()]
    cfg.max_rounds = 0
    result = diagnose(root, state, cfg)
    assert result["winner"] == "b"
    assert SECRET not in json.dumps(result)
    assert all(
        SECRET.encode() not in path.read_bytes() for path in state.rglob("*") if path.is_file()
    )
    fake_server.answers["a"] = ["401", answer(explanation=SECRET)]
    fake_server.answers["b"] = [answer(), answer()]
    cfg.max_rounds = 1
    result = diagnose(root, state, cfg)
    assert any(item.get("explanation") == "[REDACTED]" for item in result["answers"])
    assert SECRET not in json.dumps(result)
    assert all(
        SECRET.encode() not in path.read_bytes() for path in state.rglob("*") if path.is_file()
    )


def test_api_missing_role_and_invalid_ids(tmp_path: Path) -> None:
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir()
    client = TestClient(create_app(root, state, config_dir=tmp_path / "config"))
    assert client.post("/api/diagnose").status_code == 400
    assert client.get("/api/diagnoses/not-an-id").status_code == 404


def test_consensus_decision_matrix(
    fake_server: FakeServer, failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = failing_project
    cfg = LlmConfig(
        providers={name: provider(fake_server, name) for name in ("a", "b", "judge")},
        roles=Roles(a="a", b="b", arbiter="judge"),
        max_rounds=1,
        timeout_s=2,
    )

    def fake_verify(*args: Any, **kwargs: Any) -> dict[str, str]:
        patch = args[5]
        return {
            "verdict": {"FIX": "fixed", "PART": "partial"}.get(patch, "no_effect"),
            "output": "test evidence",
        }

    monkeypatch.setattr(consensus, "verify_patch", fake_verify)
    a = "calc/core.py::checked"
    b = "calc/core.py::add_all"

    fake_server.answers.update({"a": [answer(a, "FIX")], "b": [answer(b, "BAD")]})
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"]) == ("verified", "a")

    fake_server.answers.update(
        {"a": [answer(a, "BAD"), answer(a, "BAD")], "b": [answer(b, "BAD"), answer(b, "FIX")]}
    )
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"]) == ("verified", "b")
    review = [item for item in fake_server.requests if item["body"]["model"] == "a"][-1]
    assert "test evidence" in review["body"]["messages"][1]["content"]

    cfg.max_rounds = 0
    fake_server.answers.update({"a": [answer(a, "BAD")], "b": [answer(a, "PART")]})
    before = len([item for item in fake_server.requests if item["body"]["model"] == "judge"])
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"]) == ("agreed_unverified", "b")
    assert (
        len([item for item in fake_server.requests if item["body"]["model"] == "judge"]) == before
    )

    cfg.roles.arbiter = None
    fake_server.answers.update({"a": [answer(a, "BAD")], "b": [answer(b, "BAD")]})
    assert diagnose(root, state, cfg)["status"] == "disagreed"

    cfg.roles.b = None
    fake_server.answers["a"] = [answer(a, "BAD"), answer(a, "FIX")]
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"], len(result["answers"])) == ("verified", "a", 2)

    cfg.roles.b = "b"
    original_ask = consensus._ask

    def expire_model_a(
        model: Provider,
        user: str,
        timeout: float,
        deadline: float,
        valid_nodes: set[str] | None = None,
        user_rules: str = "",
        source_for_node: Any = None,
    ) -> dict[str, Any]:
        if model.model == "a":
            deadline = time.monotonic() - 1
        return original_ask(
            model, user, timeout, deadline, valid_nodes, user_rules, source_for_node
        )

    monkeypatch.setattr(consensus, "_ask", expire_model_a)
    fake_server.answers["b"] = [answer(b, "BAD")]
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"]) == ("unverified", "b")
    monkeypatch.setattr(consensus, "_ask", original_ask)

    cfg.roles.arbiter = "judge"
    cfg.timeout_s = 2
    fake_server.answers.update(
        {
            "a": [answer(a, "BAD")],
            "b": [answer(b, "BAD")],
            "judge": [answer(a, "FIX", choice="own")],
        }
    )
    result = diagnose(root, state, cfg)
    assert (result["status"], result["winner"]) == ("verified", "arbiter")


def test_per_run_modes_and_panel_majority(
    fake_server: FakeServer, failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.llm.config import mode_options, select_mode

    root, state = failing_project
    cfg = LlmConfig(
        providers={name: provider(fake_server, name) for name in ("a", "b", "judge")},
        roles=Roles(a="a", b="b", arbiter="judge"),
        max_rounds=1,
        timeout_s=10,
    )
    assert select_mode(cfg) == "pair_arbiter"
    assert mode_options(cfg)["panel"]["max_calls"] == 18

    def fake_verify(*args: Any, **kwargs: Any) -> dict[str, str]:
        patch = args[5]
        return {
            "verdict": "fixed_with_repro"
            if patch == "REPRO"
            else "fixed"
            if patch == "FIX"
            else "partial"
            if patch == "PART"
            else "no_effect",
            "patch": patch,
        }

    monkeypatch.setattr(consensus, "verify_patch", fake_verify)
    one, two = "calc/core.py::checked", "calc/core.py::add_all"
    fake_server.answers.update({"a": [answer(one, "FIX"), answer(one, "FIX")]})
    result = diagnose(root, state, cfg, mode="single")
    assert result["mode"] == "single"
    assert result["status"] == "verified"
    assert [(item["role"], item["round"]) for item in result["answers"]] == [("a", 0), ("a", 1)]

    fake_server.answers.update({"a": [answer(one), answer(one)], "b": [answer(two), answer(two)]})
    result = diagnose(root, state, cfg, mode="pair")
    assert result["status"] == "disagreed"
    assert {item["role"] for item in result["answers"]} == {"a", "b"}

    fake_server.answers.update({"a": [answer(one, "FIX")], "b": [answer(two, "REPRO")]})
    result = diagnose(root, state, cfg, mode="pair")
    assert (result["status"], result["winner"]) == ("verified", "b")

    fake_server.answers.update(
        {
            "a": [answer(one), answer(one)],
            "b": [answer(one, "PART"), answer(one, "PART")],
            "judge": [answer(two), answer(two)],
        }
    )
    result = diagnose(root, state, cfg, mode="panel")
    assert (result["status"], result["winner"], result["root_cause_node"]) == (
        "majority_unverified",
        "b",
        one,
    )
    assert len(result["answers"]) == 6
    for role in ("a", "b", "judge"):
        requests = [item for item in fake_server.requests if item["body"]["model"] == role]
        assert (
            "Previous answers and verification results"
            in requests[-1]["body"]["messages"][1]["content"]
        )

    cfg.roles.arbiter = None
    with pytest.raises(ValueError, match="arbiter"):
        diagnose(root, state, cfg, mode="panel")
    assert select_mode(cfg) == "pair"


def test_panel_no_majority_and_fixed_tie_break(
    fake_server: FakeServer, failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = failing_project
    cfg = LlmConfig(
        providers={name: provider(fake_server, name) for name in ("a", "b", "judge")},
        roles=Roles(a="a", b="b", arbiter="judge"),
        timeout_s=10,
    )
    monkeypatch.setattr(
        consensus,
        "verify_patch",
        lambda *args, **kwargs: {
            "verdict": "fixed" if args[5] == "FIX" else "no_effect",
            "patch": args[5],
        },
    )
    ids = ("calc/core.py::checked", "calc/core.py::add_all", "calc/api.py::total")
    fake_server.answers.update(
        {
            name: [answer(node), answer(node)]
            for name, node in zip(("a", "b", "judge"), ids, strict=True)
        }
    )
    result = diagnose(root, state, cfg, mode="panel")
    assert result["status"] == "disagreed"
    assert len(result["answers"]) == 6
    fake_server.answers.update(
        {name: [answer(node, "FIX")] for name, node in zip(("a", "b", "judge"), ids, strict=True)}
    )
    result = diagnose(root, state, cfg, mode="panel")
    assert (result["status"], result["winner"]) == ("verified", "a")
    assert len(result["answers"]) == 3


def test_api_conflict_and_auto_diagnose_once(
    fake_server: FakeServer,
    failing_project: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from encomm_synapse.server import diagnosis as diagnosis_server

    root, state = failing_project
    config_dir = tmp_path / "config"
    cfg = LlmConfig(
        providers={"a": provider(fake_server, "a")}, roles=Roles(a="a"), auto_diagnose=True
    )
    save_config(cfg, config_dir)
    app = create_app(root, state, config_dir=config_dir)
    client = TestClient(app)
    started, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def blocked(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append("started")
        started.set()
        release.wait(5)
        directory = state / "diagnosis" / kwargs["diagnosis_id"]
        directory.mkdir(parents=True)
        directory.joinpath("result.json").write_text(
            json.dumps(
                {
                    "id": kwargs["diagnosis_id"],
                    "failure_ids": ["tests/test_calc.py::test_total_rejects_negative_values"],
                }
            ),
            encoding="utf-8",
        )
        return {}

    monkeypatch.setattr(diagnosis_server, "diagnose", blocked)
    assert client.post("/api/diagnose").status_code == 202
    assert started.wait(2)
    assert client.post("/api/diagnose").status_code == 409
    release.set()
    service = app.state.diagnosis_service
    service._thread.join(timeout=5)
    service.auto_after_tests()
    assert calls == ["started"]


def test_mcp_diagnosis_returns_patch(
    fake_server: FakeServer,
    failing_project: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from encomm_synapse.llm import config as llm_config
    from encomm_synapse.mcp_server import create_mcp_server

    root, state = failing_project
    directory = tmp_path / "user-config"
    monkeypatch.setattr(llm_config, "default_config_dir", lambda: directory)
    save_config(
        LlmConfig(providers={"a": provider(fake_server, "a")}, roles=Roles(a="a")), directory
    )
    old = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = old.replace('raise ValueError(f"negative value: {value}")', "return value")
    patch = diff("calc/core.py", old, fixed)
    fake_server.answers["a"] = [answer(patch=patch)]
    server = create_mcp_server(root, state)
    result = asyncio.run(server.call_tool("synapse_diagnose", {}))
    assert isinstance(result, CallToolResult)
    assert result.structured_content is not None
    assert result.structured_content["result"]["status"] == "verified"
    assert result.structured_content["patch"] == patch
    client = TestClient(create_app(root, state, config_dir=directory))
    identifier = result.structured_content["result"]["id"]
    assert client.get(f"/api/diagnoses/{identifier}").json()["status"] == "verified"
    response = client.get(f"/api/diagnoses/{identifier}/patch")
    assert response.text == patch
    assert response.headers["content-type"].startswith("text/x-diff")


def test_project_and_user_rules_are_sent(
    fake_server: FakeServer, failing_project: tuple[Path, Path]
) -> None:
    root, state = failing_project
    (root / "AGENTS.md").write_text("project-rule " + "x" * 5000, encoding="utf-8")
    (root / ".github").mkdir()
    (root / ".github" / "copilot-instructions.md").write_text("copilot-rule", encoding="utf-8")
    context = build_context(root, state, 60000)
    assert "# Project instructions" in context
    assert "project-rule" in context and "copilot-rule" in context
    assert "x" * 4001 not in context
    cfg = LlmConfig(
        providers={"a": provider(fake_server, "a")},
        roles=Roles(a="a"),
        rules="user-rule",
        max_rounds=0,
    )
    fake_server.answers["a"] = [answer(), answer()]
    diagnose(root, state, cfg)
    request = fake_server.requests[0]["body"]["messages"]
    assert "User rules\nuser-rule" in request[0]["content"]
    assert "project-rule" in request[1]["content"]


def test_edits_and_sloppy_patch_produce_canonical_diff(
    failing_project: tuple[Path, Path], tmp_path: Path
) -> None:
    import subprocess

    root, state = failing_project
    target = root / "calc/core.py"
    original = target.read_bytes()
    old = 'raise ValueError(f"negative value: {value}")'
    new = "return value"
    directory = state / "diagnosis" / "edits"
    directory.mkdir(parents=True)
    edit = {"path": "calc/core.py", "old": old, "new": new}
    result = verify_patch(root, state, directory, "a", 0, "ignored", edits=[edit], timeout=60)
    assert result["verdict"] == "fixed"
    assert result["apply_strategy"] == "edits"
    assert (
        subprocess.run(
            ["git", "apply", "--check", "-"], cwd=root, input=result["patch"].encode(), check=False
        ).returncode
        == 0
    )

    assert target.read_bytes() == original
    for bad in ("return", "not present"):
        result = verify_patch(
            root, state, directory, "a", 1, "", timeout=60, edits=[{**edit, "old": bad}]
        )
        assert result["verdict"] == "does_not_apply"
    result = verify_patch(
        root,
        state,
        directory,
        "a",
        2,
        "",
        timeout=60,
        edits=[{**edit, "path": "tests/test_calc.py"}],
    )
    assert result["verdict"] == "rejected_test_edit"
    patch = diff("calc/core.py", original.decode(), original.decode().replace(old, new))
    patch = patch.replace("@@ -1,", "@@ -1,999", 1)
    result = verify_patch(root, state, directory, "a", 3, patch, timeout=60)
    assert result["verdict"] == "fixed"
    assert result["apply_strategy"] == "recount"
    assert (
        subprocess.run(
            ["git", "apply", "--check", "-"], cwd=root, input=result["patch"].encode(), check=False
        ).returncode
        == 0
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_hunk_search_verification_and_fenced_headers(
    failing_project: tuple[Path, Path], newline: str
) -> None:
    import subprocess

    root, state = failing_project
    source = root / "calc/api.py"
    source.write_bytes(source.read_bytes().replace(b"\n", newline.encode()))
    before = source.read_bytes()
    patch = (
        "```diff\n--- calc/api.py\n+++ calc/api.py\n@@ -4,2 +4,2 @@\n"
        " def total(values: list[int]) -> int:\n-    return add_all(values)\n"
        "+    return add_all([abs(v) for v in values])\n```\n"
    )
    directory = state / "diagnosis" / "hunk-search"
    directory.mkdir(parents=True)
    result = verify_patch(root, state, directory, "a", 0, patch, timeout=60)
    assert result["verdict"] == "no_effect"
    assert result["apply_strategy"] == "hunk-search"
    assert source.read_bytes() == before
    assert (
        subprocess.run(
            ["git", "apply", "--check", "-"], cwd=root, input=result["patch"].encode(), check=False
        ).returncode
        == 0
    )
    rejected = patch.replace("calc/api.py", "tests/test_calc.py")
    assert verify_patch(root, state, directory, "a", 1, rejected, timeout=60)["verdict"] == (
        "rejected_test_edit"
    )


def test_persistent_copy_is_reused_and_work_database_is_isolated(
    failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.paths import db_path
    from encomm_synapse.store import Store

    root, state = failing_project
    directory = state / "diagnosis" / "reuse"
    directory.mkdir(parents=True)
    old = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = old.replace('raise ValueError(f"negative value: {value}")', "return value")
    patch = diff("calc/core.py", old, fixed)
    with Store(db_path(state)) as store:
        baseline_coverage = store.coverage_counts()
        baseline_status = store.test_statuses()
        baseline_seq = store.latest_seq()
    indexed: list[list[str]] = []
    original_index_files = Indexer.index_files

    def index_files(indexer: Indexer, paths: list[str]) -> None:
        with Store(db_path(indexer.state_dir)) as store:
            assert store.coverage_counts() == baseline_coverage
            assert store.test_statuses() == baseline_status
        indexed.append(paths)
        original_index_files(indexer, paths)

    monkeypatch.setattr(Indexer, "index_files", index_files)
    first = verify_patch(root, state, directory, "a", 0, patch, timeout=60)
    assert first["verdict"] == "fixed"
    runs = state / "work" / "a-state" / "runs"
    first_run = next(runs.iterdir())
    with Store(db_path(first_run)) as store:
        first_events = [event.model_dump() for event in store.events_since(0)]
    copies: list[str] = []
    original_copy = shutil.copy2

    def copy(source: Any, destination: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(destination).is_relative_to(state / "work" / "a"):
            copies.append(Path(destination).relative_to(state / "work" / "a").as_posix())
        return original_copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", copy)
    second = verify_patch(root, state, directory, "a", 1, patch, timeout=60)
    assert second["verdict"] == "fixed"
    assert copies == ["calc/core.py"]
    assert indexed == [["calc/core.py"], ["calc/core.py"]]
    assert len(list(runs.iterdir())) == 2
    with Store(db_path(first_run)) as store:
        assert [event.model_dump() for event in store.events_since(0)] == first_events
    assert snapshot(state / "work" / "a") == snapshot(root)
    assert all(
        isinstance(second[key], int) and second[key] >= 0
        for key in ("copy_ms", "index_ms", "tests_ms")
    )
    with Store(db_path(state)) as store:
        assert store.latest_seq() == baseline_seq
        assert store.test_statuses() == baseline_status


def test_secret_scan_cache_tracks_changed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.diagnosis.work import sync

    root, work, state = tmp_path / "repo", tmp_path / "work", tmp_path / "work-state"
    root.mkdir()
    (root / "a.py").write_bytes(b"first\n")
    (root / "b.py").write_bytes(b"second\n")
    reads: list[str] = []
    read_bytes = Path.read_bytes

    def tracked(path: Path) -> bytes:
        if path.parent == root:
            reads.append(path.name)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", tracked)
    assert sync(root, work, state, (SECRET,)) == ["a.py", "b.py"]
    assert sorted(reads) == ["a.py", "b.py"]
    reads.clear()
    assert sync(root, work, state, (SECRET,)) == []
    assert reads == []
    (root / "b.py").write_bytes(b"changed\n")
    assert sync(root, work, state, (SECRET,)) == ["b.py"]
    assert reads == ["b.py"]
    (root / "b.py").unlink()
    (root / "c.py").write_bytes(b"new\n")
    assert sync(root, work, state, (SECRET,)) == ["c.py"]
    assert not (work / "b.py").exists()
    assert (work / "c.py").read_bytes() == b"new\n"
    (root / "a.py").write_text(SECRET, encoding="utf-8")
    with pytest.raises(ValueError, match="configured credentials"):
        sync(root, work, state, (SECRET,))
    assert SECRET.encode() not in (work / "a.py").read_bytes()


def test_verification_does_not_count_old_results_as_a_new_test_run(
    failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.runner.run import RunSummary

    root, state = failing_project
    directory = state / "diagnosis" / "missing-results"
    directory.mkdir(parents=True)
    original = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = original.replace('raise ValueError(f"negative value: {value}")', "return value")

    def no_results(*args: Any, **kwargs: Any) -> RunSummary:
        return RunSummary("newrun", "pytest", 0, 0, {}, [], None)

    monkeypatch.setattr(TestRunner, "run", no_results)
    result = verify_patch(
        root, state, directory, "a", 0, diff("calc/core.py", original, fixed), timeout=60
    )
    assert result["verdict"] == "unverified"
    assert "did not all run" in result["output"]


def test_verification_preserves_failures_from_parameterized_cases(
    failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.analysis import current_test_state
    from encomm_synapse.paths import db_path
    from encomm_synapse.runner.run import RunSummary
    from encomm_synapse.store import Store

    root, state = failing_project
    directory = state / "diagnosis" / "parameter-cases"
    directory.mkdir(parents=True)
    original = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = original.replace('raise ValueError(f"negative value: {value}")', "return value")
    failing_id = str(current_test_state(state).failures[0]["test_id"])

    def partial(runner: TestRunner, *args: Any, **kwargs: Any) -> RunSummary:
        selected = kwargs["selection"]
        with Store(db_path(runner.state_dir)) as store:
            store.set_test_statuses((test, "passed", "newrun", "now", None) for test in selected)
        return RunSummary("newrun", "pytest", 1, 0, {}, [{"test_id": failing_id}], None)

    monkeypatch.setattr(TestRunner, "run", partial)
    result = verify_patch(
        root, state, directory, "a", 0, diff("calc/core.py", original, fixed), timeout=60
    )
    assert result["verdict"] != "fixed"


def test_verification_does_not_count_skipped_tests_as_passing(
    failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.analysis import current_test_state
    from encomm_synapse.paths import db_path
    from encomm_synapse.runner.run import RunSummary
    from encomm_synapse.store import Store

    root, state = failing_project
    directory = state / "diagnosis" / "skipped-test"
    directory.mkdir(parents=True)
    original = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = original.replace('raise ValueError(f"negative value: {value}")', "return value")
    failing_id = str(current_test_state(state).failures[0]["test_id"])

    def skipped(runner: TestRunner, *args: Any, **kwargs: Any) -> RunSummary:
        selected = kwargs["selection"]
        assert len(selected) > 1
        with Store(db_path(runner.state_dir)) as store:
            store.set_test_statuses(
                (test, "passed" if test == failing_id else "skipped", "newrun", "now", None)
                for test in selected
            )
        return RunSummary("newrun", "pytest", 0, 0, {}, [], None)

    monkeypatch.setattr(TestRunner, "run", skipped)
    result = verify_patch(
        root, state, directory, "a", 0, diff("calc/core.py", original, fixed), timeout=60
    )
    assert result["verdict"] == "unverified"
    assert "did not all produce" in result["output"]


def test_work_copy_restored_after_test_created_changes(
    failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = failing_project
    directory = state / "diagnosis" / "dirty-test"
    directory.mkdir(parents=True)
    original = (root / "calc/core.py").read_text(encoding="utf-8")
    fixed = original.replace('raise ValueError(f"negative value: {value}")', "return value")
    run = TestRunner.run

    def write_extra(runner: TestRunner, *args: Any, **kwargs: Any) -> Any:
        summary = run(runner, *args, **kwargs)
        (runner.root / "extra.txt").write_text("test output", encoding="utf-8")
        (runner.root / "calc/api.py").write_text("changed by test", encoding="utf-8")
        return summary

    monkeypatch.setattr(TestRunner, "run", write_extra)
    result = verify_patch(
        root, state, directory, "a", 0, diff("calc/core.py", original, fixed), timeout=60
    )
    assert result["verdict"] == "fixed"
    assert snapshot(state / "work" / "a") == snapshot(root)


def test_verification_rejects_a_concurrent_target_edit(
    failing_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, state = failing_project
    directory = state / "diagnosis" / "concurrent-change"
    directory.mkdir(parents=True)
    target = root / "calc/core.py"
    original = target.read_text(encoding="utf-8")
    fixed = original.replace('raise ValueError(f"negative value: {value}")', "return value")
    run = TestRunner.run

    def edit_target(runner: TestRunner, *args: Any, **kwargs: Any) -> Any:
        summary = run(runner, *args, **kwargs)
        target.write_text(original + "\n# concurrent edit\n", encoding="utf-8", newline="\n")
        return summary

    monkeypatch.setattr(TestRunner, "run", edit_target)
    result = verify_patch(
        root, state, directory, "a", 0, diff("calc/core.py", original, fixed), timeout=60
    )
    assert result["verdict"] == "unverified"
    assert result["output"] == "target changed during verification"
    assert "patch" not in result
    assert (state / "work" / "a" / "calc/core.py").read_bytes() == target.read_bytes()


@pytest.mark.parametrize("mode", ["single", "consensus", "compare"])
def test_diagnosis_benchmark_modes(
    fake_server: FakeServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: Literal["single", "consensus", "compare"],
) -> None:
    import encomm_synapse.bench as bench

    root = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "py_bench", root)
    site_id = "shop/pricing.py:15:20:constant"
    sites = bench._sites
    monkeypatch.setattr(
        bench,
        "_sites",
        lambda root, nodes, scope: [s for s in sites(root, nodes, scope) if s.id == site_id],
    )
    cfg = LlmConfig(
        providers={name: provider(fake_server, name) for name in ("a", "b")},
        roles=Roles(a="a", b="b"),
        max_rounds=1,
        timeout_s=60,
    )
    before = snapshot(root)

    def script(mutant: dict[str, Any]) -> None:
        path = Path(mutant["work_root"]) / mutant["path"]
        line = path.read_bytes().splitlines(keepends=True)[mutant["line"] - 1]
        start = mutant["col_offset"]
        original_line = (
            line[:start]
            + mutant["original"].encode()
            + line[start + len(mutant["mutated"].encode()) :]
        )
        fix = answer(
            mutant["node_id"],
            edits=[{"path": mutant["path"], "old": line.decode(), "new": original_line.decode()}],
        )
        wrong = answer(mutant["node_id"])
        fake_server.answers["a"] = [fix, fix]
        fake_server.answers["b"] = [wrong, wrong]

    report = bench.run_benchmark(
        root,
        tmp_path / "state",
        max_mutants=1,
        diagnose=True,
        diagnose_mode=mode,
        llm_config=cfg,
        before_diagnosis=script,
    )
    assert report.mutants[0].status == "detected"
    assert report.diagnosis is not None
    for summary in report.diagnosis["modes"].values():
        assert summary["fixed_rate"] == 1
        assert summary["root_found_rate"] == 1
        assert summary["restores_original_rate"] == 1
        assert summary["mean_tokens"] in (15, 30)
    if mode == "compare":
        assert set(report.diagnosis["comparison"]["per_mutant"][site_id]) == {"single", "pair"}
    saved = json.loads((report.report_dir / "report.json").read_text(encoding="utf-8"))
    assert saved["diagnosis"] == report.diagnosis
    assert "## Diagnosis" in (report.report_dir / "report.md").read_text(encoding="utf-8")
    assert snapshot(root) == before


@pytest.mark.parametrize("winner", ["consensus", "single"])
def test_diagnosis_benchmark_review_and_comparison(
    fake_server: FakeServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, winner: str
) -> None:
    import encomm_synapse.bench as bench

    root = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "py_bench", root)
    site_id = "shop/pricing.py:15:20:constant"
    sites = bench._sites
    monkeypatch.setattr(
        bench,
        "_sites",
        lambda root, nodes, scope: [s for s in sites(root, nodes, scope) if s.id == site_id],
    )
    cfg = LlmConfig(
        providers={name: provider(fake_server, name) for name in ("a", "b")},
        roles=Roles(a="a", b="b"),
        max_rounds=1,
        timeout_s=60,
    )

    def script(mutant: dict[str, Any]) -> None:
        path = Path(mutant["work_root"]) / mutant["path"]
        line = path.read_bytes().splitlines(keepends=True)[mutant["line"] - 1]
        start = mutant["col_offset"]
        original_line = (
            line[:start]
            + mutant["original"].encode()
            + line[start + len(mutant["mutated"].encode()) :]
        )
        fix = answer(
            mutant["node_id"],
            edits=[{"path": mutant["path"], "old": line.decode(), "new": original_line.decode()}],
        )
        wrong = answer(mutant["node_id"])
        is_single = mutant["mode"] == "single"
        fake_server.answers["a"] = (
            [fix, fix] if winner == "single" and is_single else [wrong, wrong]
        )
        fake_server.answers["b"] = [wrong, fix] if winner == "consensus" else [wrong, wrong]

    report = bench.run_benchmark(
        root,
        tmp_path / "state",
        max_mutants=1,
        diagnose=True,
        diagnose_mode="compare",
        llm_config=cfg,
        before_diagnosis=script,
    )
    assert report.diagnosis is not None
    assert report.diagnosis["modes"]["pair"]["fixed_rate"] == (winner == "consensus")
    assert report.diagnosis["modes"]["single"]["fixed_rate"] == (winner == "single")
    assert report.diagnosis["modes"]["pair"]["mean_calls"] == 4
    assert report.diagnosis["modes"]["single"]["mean_calls"] == 2
    assert set(report.diagnosis["comparison"]["per_mutant"][site_id]) == {"single", "pair"}
    assert site_id in (report.report_dir / "report.md").read_text(encoding="utf-8")


def test_diagnosis_benchmark_spending_guard(
    fake_server: FakeServer,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import encomm_synapse.bench as bench
    from encomm_synapse.cli import main

    root = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "py_bench", root)
    cfg = LlmConfig(
        providers={name: provider(fake_server, name) for name in ("a", "b")},
        roles=Roles(a="a", b="b"),
        max_rounds=1,
    )
    with pytest.raises(ValueError, match="max-mutants"):
        bench.run_benchmark(root, tmp_path / "state", diagnose=True, llm_config=cfg)
    with pytest.raises(ValueError, match="--yes"):
        bench.run_benchmark(
            root,
            tmp_path / "state",
            max_mutants=2,
            diagnose=True,
            diagnose_mode="compare",
            llm_config=cfg,
        )
    assert "Maximum model calls: 36" in capsys.readouterr().out
    assert not fake_server.requests
    assert not (tmp_path / "state").exists()
    monkeypatch.setattr(bench, "load_llm_config", lambda: cfg)
    monkeypatch.setattr(bench, "_sites", lambda *args: [])
    assert (
        main(
            [
                "bench",
                str(root),
                "--state-dir",
                str(tmp_path / "state"),
                "--diagnose",
                "--diagnose-mode",
                "compare",
                "--max-mutants",
                "2",
                "--yes",
            ]
        )
        == 0
    )
    assert "Maximum model calls: 36" in capsys.readouterr().out
    assert not fake_server.requests


def test_diagnosis_benchmark_never_copies_configured_keys(
    fake_server: FakeServer, tmp_path: Path
) -> None:
    import encomm_synapse.bench as bench

    root = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "py_bench", root)
    (root / "secret.txt").write_text(SECRET, encoding="utf-8")
    cfg = LlmConfig(providers={"a": provider(fake_server, "a", key=SECRET)}, roles=Roles(a="a"))
    state = tmp_path / "state"
    with pytest.raises(ValueError, match="configured credentials"):
        bench.run_benchmark(root, state, max_mutants=1, diagnose=True, llm_config=cfg)
    assert not fake_server.requests
    assert all(
        SECRET.encode() not in path.read_bytes() for path in state.rglob("*") if path.is_file()
    )


def test_diagnosis_benchmark_reports_errors_without_secrets(
    fake_server: FakeServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import encomm_synapse.bench as bench

    root = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "py_bench", root)
    sites = bench._sites
    monkeypatch.setattr(
        bench,
        "_sites",
        lambda root, nodes, scope: [
            s for s in sites(root, nodes, scope) if s.id == "shop/pricing.py:15:20:constant"
        ],
    )
    cfg = LlmConfig(providers={"a": provider(fake_server, "a", key=SECRET)}, roles=Roles(a="a"))

    def fail(mutant: dict[str, Any]) -> None:
        raise RuntimeError(SECRET)

    report = bench.run_benchmark(
        root,
        tmp_path / "state",
        max_mutants=1,
        diagnose=True,
        llm_config=cfg,
        before_diagnosis=fail,
    )
    assert report.mutants[0].status == "detected"
    assert report.diagnosis is not None
    assert report.diagnosis["mutants"][0]["status"] == "error"
    assert report.diagnosis["mutants"][0]["model_calls"] is None
    assert SECRET not in (report.report_dir / "report.json").read_text(encoding="utf-8")
    assert SECRET not in (report.report_dir / "report.md").read_text(encoding="utf-8")


def test_doctor_online_probes_once_and_redacts_keys(
    fake_server: FakeServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tomllib

    from encomm_synapse import doctor

    root = tmp_path / "project with spaces"
    root.mkdir()
    good = provider(fake_server, "good")
    good.api_key_env = "P3B_TEST_KEY"
    bad = provider(fake_server, "bad", key=SECRET)
    cfg = LlmConfig(providers={"good": good, "bad": bad}, roles=Roles(a="good"))
    monkeypatch.setenv("P3B_TEST_KEY", SECRET)
    monkeypatch.setattr(doctor, "load_config", lambda: cfg)
    fake_server.answers["good"] = ["OK"]
    fake_server.answers["bad"] = ["401"]
    offline = doctor.inspect(root, tmp_path / "state")
    assert not fake_server.requests
    assert all(item["key_present"] for item in offline["providers"])
    online = doctor.inspect(root, tmp_path / "state", online=True)
    assert len(fake_server.requests) == 2
    assert all(request["body"]["max_tokens"] == 8 for request in fake_server.requests)
    good_row, bad_row = online["providers"]
    assert good_row["online"] == "ok" and isinstance(good_row["latency_ms"], int)
    assert bad_row["online"] == "error" and "401" in bad_row["error"]
    assert SECRET not in json.dumps(online)
    registrations = online["mcp"]
    codex = tomllib.loads(registrations["Codex"])["mcp_servers"]["synapse"]
    assert codex == {"command": "synapse", "args": ["mcp", str(root.resolve())]}
    opencode = json.loads(registrations["OpenCode"])["mcp"]["synapse"]
    assert opencode == {"type": "local", "command": ["synapse", "mcp", str(root.resolve())]}
    assert registrations["Claude Code"].startswith("claude mcp add synapse -- synapse mcp ")
    assert str(root.resolve()) in registrations["Claude Code"]

    def leak_in_error(*args: Any, **kwargs: Any) -> str:
        raise LlmError("server replied with " + SECRET)

    monkeypatch.setattr(doctor, "complete", leak_in_error)
    failed = doctor.inspect(root, tmp_path / "state", online=True)
    assert all("[REDACTED]" in item["error"] for item in failed["providers"])
    assert SECRET not in json.dumps(failed)
    sensitive_path = tmp_path / SECRET
    sensitive_path.mkdir()
    assert SECRET not in json.dumps(doctor.inspect(sensitive_path, tmp_path / "state"))


def test_local_model_discovery_is_loopback_and_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from encomm_synapse.llm import discovery

    class ModelsHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.path == "/v1/models"
            data = json.dumps({"data": [{"id": "local-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(discovery, "LOCAL_PORTS", (server.server_port,))
        config_dir = tmp_path / "config"
        app = create_hub_app(config_dir, watch=False, allowed_hosts=["testserver"])
        client = TestClient(app)
        assert (
            client.get("/api/llm/local", headers={"Origin": "http://evil.test"}).status_code == 403
        )
        assert (
            client.get("/api/llm/local", headers={"Sec-Fetch-Site": "cross-site"}).status_code
            == 403
        )
        local = client.get("/api/llm/local").json()
        assert local == [
            {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "models": ["local-model"]}
        ]
        cfg = LlmConfig(
            providers={
                "local": Provider(kind="openai", base_url=local[0]["base_url"], model="local-model")
            }
        )
        save_config(cfg, config_dir)
        assert client.get("/api/llm/models/local").json() == {"models": ["local-model"]}
        assert client.get("/api/llm/models/missing").status_code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_canonical_diff_preserves_crlf_and_missing_final_newline(tmp_path: Path) -> None:
    import subprocess

    from encomm_synapse.diagnosis.patching import apply_diff, canonical_diff

    root, work = tmp_path / "root", tmp_path / "work"
    root.mkdir()
    work.mkdir()
    original = b"first\r\nsecond\r\nthird"
    (root / "f.py").write_bytes(original)
    (work / "f.py").write_bytes(original)
    patch = (
        "--- a/f.py\n+++ b/f.py\n@@ -1,3 +1,3 @@\n first\n-second\n"
        "+changed\n third\n\\ No newline at end of file\n"
    )
    strategy = apply_diff(work, ["git"], patch, time.monotonic() + 5)
    assert strategy in {"recount-ignore-whitespace-C1", "crlf+git-apply", "crlf+recount"}
    canonical = canonical_diff(root, work, ["f.py"])
    assert "\r\n" in canonical and "\\ No newline at end of file" in canonical
    assert (
        subprocess.run(
            ["git", "apply", "--check", "-"], cwd=root, input=canonical.encode(), check=False
        ).returncode
        == 0
    )


def test_root_cause_in_a_test_says_so_and_drops_the_reproduction(
    fake_server: FakeServer, failing_project: tuple[Path, Path]
) -> None:
    root, state = failing_project
    cfg = LlmConfig(
        providers={"a": provider(fake_server, "a")},
        roles=Roles(a="a"),
        max_rounds=0,
        timeout_s=10,
    )
    blamed = "tests/test_calc.py::test_total_rejects_negative_values"
    repro = {"path": "tests/test_repro.py", "content": "def test_x():\n    assert False\n"}
    fake_server.answers["a"] = [answer(blamed, repro_test=repro)] * 3
    result = diagnose(root, state, cfg)
    assert result["root_cause_node"] == blamed
    assert result["root_cause_in_test"] is True
    assert result["repro_test"] is None
    web = Path(diagnose.__code__.co_filename).parents[1] / "web" / "diagnosis.js"
    assert "SYNAPSE never changes tests" in web.read_text("utf-8")
