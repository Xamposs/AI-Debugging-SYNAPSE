"""Independent diagnoses, test-backed patch comparison, review and arbitration."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from encomm_synapse.analysis import current_test_state
from encomm_synapse.diagnosis.context import build_context, node_source
from encomm_synapse.diagnosis.verify import _test_path as _is_test_file
from encomm_synapse.diagnosis.verify import verify_patch
from encomm_synapse.llm.client import LlmError, complete
from encomm_synapse.llm.config import LlmConfig, Provider, redact, secrets, select_mode
from encomm_synapse.paths import db_path
from encomm_synapse.store import Store

SYSTEM_RULES = """Answer with one JSON object only:
{"root_cause_node": "<indexed node id>", "explanation": "...", "confidence": 0.0,
"edits": [{"path": "<relative path>", "old": "<exact source>", "new": "<replacement>"}],
"patch": "<alternative unified diff with a/ and b/ paths, or empty>",
"repro_test": {"path": "<new test file>", "content": "<minimal reproduction>"}}.
Prefer edits: copy old exactly from the source in the context, with enough lines to be unique.
Tests define correct behaviour. Never change, delete or weaken a test;
a patch touching a test file is rejected.
For a runtime problem always propose a minimal new reproduction test;
for other problems it is optional.
The reproduction must be a new test file in an existing test directory, never overwrite a file.
Make the smallest patch that fixes the root cause, not the symptom.
In a review round you see the available answers and their real test results;
review your own answer using that evidence and explain whether you changed it."""
RETRY = (
    "Your previous answer could not be accepted; answer again with a valid JSON object "
    "and an indexed root_cause_node."
)


class Edit(BaseModel):
    """An exact replacement within one file."""

    path: str
    old: str
    new: str


class ReproTest(BaseModel):
    """A proposed new test, which is only created in a verification copy."""

    path: str
    content: str


class Answer(BaseModel):
    """The constrained part of a model response."""

    model_config = ConfigDict(extra="ignore")
    root_cause_node: str = Field(min_length=1)
    explanation: str
    confidence: float = Field(ge=0, le=1)
    patch: str = ""
    edits: list[Edit] | None = None
    choice: str | None = None
    repro_test: ReproTest | None = None


def parse_answer(text: str) -> Answer:
    """Read the first balanced JSON object, respecting strings and escape sequences."""
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object")
    depth = 0
    in_string = False
    escaped = False
    for pos in range(start, len(text)):
        char = text[pos]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return Answer.model_validate_json(text[start : pos + 1])
    raise ValueError("unclosed JSON object")


def _ask(
    provider: Provider,
    user: str,
    timeout: float,
    deadline: float,
    valid_nodes: set[str] | None = None,
    user_rules: str = "",
    source_for_node: Callable[[str], str | None] | None = None,
    *,
    state: Path | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    model_calls = 0
    usage: dict[str, int] = {}

    def rejected(reason: str, detail: str | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "error": reason,
            "verdict": "invalid",
            "duration_ms": int((time.monotonic() - started) * 1000),
            "model_calls": model_calls,
            "usage": usage,
        }
        if detail:
            result["detail"] = detail
        return result

    def parse(text: str) -> tuple[Answer | None, str | None]:
        try:
            answer = parse_answer(text)
        except ValidationError as exc:
            item = exc.errors()[0]
            if item["type"] == "json_invalid":
                return None, "invalid_json"
            field = ".".join(str(part) for part in item["loc"]) or "answer"
            return None, f"schema_error: {field}"
        except ValueError:
            return None, "invalid_json"
        if valid_nodes is not None and answer.root_cause_node not in valid_nodes:
            return None, "unknown_node"
        return answer, None

    system = SYSTEM_RULES + ("\n\nUser rules\n" + user_rules if user_rules else "")
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return rejected("provider_error", "diagnosis time budget exceeded")
        try:
            model_calls += 1
            prompt = user + ("\n\n" + RETRY if attempt else "")
            text = complete(
                provider,
                system,
                prompt,
                min(timeout, remaining),
                state=state,
            )
            for key, count in getattr(text, "usage", {}).items():
                usage[key] = usage.get(key, 0) + count
            answer, reason = parse(text)
            if answer is None:
                if attempt:
                    return rejected(reason or "invalid_json")
                continue
            source = (
                source_for_node(answer.root_cause_node) if source_for_node is not None else None
            )
            if source_for_node is not None and source is None:
                return rejected("source_unavailable", "indexed source could not be read")
            if source is not None and source not in user:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return rejected("provider_error", "diagnosis time budget exceeded")
                followup = (
                    "# Source you asked about\n" + source + "\n\nAnswer again using this evidence."
                )
                model_calls += 1
                revised = complete(
                    provider,
                    system,
                    followup,
                    min(timeout, remaining),
                    history=[("user", prompt), ("assistant", text)],
                    state=state,
                )
                for key, count in getattr(revised, "usage", {}).items():
                    usage[key] = usage.get(key, 0) + count
                answer, reason = parse(revised)
                if answer is None:
                    return rejected(reason or "invalid_json")
                revised_source = (
                    source_for_node(answer.root_cause_node) if source_for_node else None
                )
                if revised_source is None or (
                    revised_source not in user and revised_source not in source
                ):
                    return rejected("source_unavailable", "follow-up named another unsupplied node")
            return {
                **answer.model_dump(),
                "duration_ms": int((time.monotonic() - started) * 1000),
                "usage": usage,
                "model_calls": model_calls,
            }
        except LlmError as exc:
            return rejected("provider_error", str(exc))
    return rejected("invalid_json")


def _changed_lines(patch: str) -> int:
    return sum(
        1
        for line in patch.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


def _sanitize(value: Any, secret_values: list[str]) -> Any:
    if isinstance(value, str):
        return redact(value, secret_values)
    if isinstance(value, list):
        return [_sanitize(item, secret_values) for item in value]
    if isinstance(value, dict):
        return {
            redact(str(key), secret_values): _sanitize(item, secret_values)
            for key, item in value.items()
        }
    return value


def diagnose(
    root: Path,
    state: Path,
    config: LlmConfig,
    *,
    diagnosis_id: str | None = None,
    keep_work: bool = False,
    problem_id: str | None = None,
    mode: str | None = None,
) -> dict[str, Any]:
    """Run the consensus protocol synchronously and persist its redacted evidence."""
    started = time.monotonic()
    if not config.roles.a:
        raise ValueError("roles.a must name a configured provider")
    selected_mode = select_mode(config, mode)
    budget = {
        "single": 2,
        "pair": 2 * (1 + config.max_rounds),
        "pair_arbiter": 2 * (1 + config.max_rounds) + 1,
        "panel": 6,
    }[selected_mode]
    deadline = started + config.timeout_s * budget * 2
    root, state = root.resolve(), state.resolve()
    if state == root or state.is_relative_to(root):
        raise ValueError("diagnosis state directory must be outside the target")
    identifier = diagnosis_id or uuid.uuid4().hex[:16]
    if not identifier.isalnum():
        raise ValueError("invalid diagnosis id")
    directory = state / "diagnosis" / identifier
    directory.mkdir(parents=True, exist_ok=False)
    hidden = secrets(config)
    runtime_root: str | None = None
    if problem_id is None:
        failure_ids = sorted(str(item["test_id"]) for item in current_test_state(state).failures)
    else:
        from encomm_synapse.problems import problems

        selected_problem = next(
            (item for item in problems(state, root) if item["id"] == problem_id), None
        )
        if selected_problem is None:
            raise ValueError("unknown problem")
        failure_ids = sorted(str(item["test_id"]) for item in selected_problem["tests"])
        if selected_problem["kind"] == "runtime":
            runtime_root = selected_problem.get("root_node")
    context = redact(build_context(root, state, config.max_context_chars, problem_id), hidden)[
        : config.max_context_chars
    ]
    (directory / "context.md").write_text(context, encoding="utf-8", newline="\n")
    needed = {
        "single": {"a"},
        "pair": {"a", "b"},
        "pair_arbiter": {"a", "b", "arbiter"},
        "panel": {"a", "b", "arbiter"},
    }[selected_mode]
    roles = {
        role: name for role, name in config.roles.model_dump().items() if name and role in needed
    }
    history: list[dict[str, Any]] = []

    def event(kind: str, payload: dict[str, Any]) -> None:
        with Store(db_path(state)) as store:
            store.append_event(kind, _sanitize(payload, hidden))

    event(
        "diagnosis.started",
        {
            "id": identifier,
            "mode": selected_mode,
            "roles": {
                role: {"provider": name, "model": config.providers[name].model}
                for role, name in roles.items()
            },
        },
    )
    with Store(db_path(state)) as store:
        indexed_nodes = {node.id: node for node in store.nodes()}
    valid_nodes = set(indexed_nodes)

    def requested_source(node_id: str) -> str | None:
        node = indexed_nodes.get(node_id)
        source = node_source(root, node) if node is not None else None
        return redact(source, hidden)[:12000] if source is not None else None

    def verify(record: dict[str, Any], role: str, round_number: int) -> dict[str, Any]:
        record = _sanitize(record, hidden)
        record.update(
            {
                "role": role,
                "round": round_number,
                "provider": roles[role],
                "model": config.providers[roles[role]].model,
                "copy_ms": 0,
                "index_ms": 0,
                "tests_ms": 0,
            }
        )
        record = _sanitize(record, hidden)
        node = record.get("root_cause_node")
        if "error" not in record and node not in valid_nodes:
            record.update(
                {
                    "error": "unknown_node",
                    "verdict": "invalid",
                }
            )
        if (
            "error" not in record
            and selected_mode == "pair_arbiter"
            and role == "arbiter"
            and record.get("choice") in {"a", "b"}
        ):
            record["verdict"] = "not_run"
        elif "error" not in record:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                verification = {"verdict": "unverified", "output": "diagnosis time budget exceeded"}
            else:
                verification = verify_patch(
                    root,
                    state,
                    directory,
                    role,
                    round_number,
                    record["patch"],
                    timeout=min(config.timeout_s, remaining),
                    keep_work=keep_work,
                    secret_values=tuple(hidden),
                    failure_ids=set(failure_ids) if problem_id is not None else None,
                    runtime_root=runtime_root,
                    **({"repro_test": record["repro_test"]} if record.get("repro_test") else {}),
                    **({"edits": record["edits"]} if record.get("edits") is not None else {}),
                )
            record["patch"] = ""
            record.update(_sanitize(verification, hidden))
        history.append(record)
        event(
            "diagnosis.answer",
            {
                "id": identifier,
                "role": role,
                "round": round_number,
                "root_cause_node": record.get("root_cause_node"),
                "confidence": record.get("confidence"),
                "verdict": record.get("verdict"),
            },
        )
        (directory / "answers.json").write_text(
            json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        return record

    def ask_round(
        role_names: list[str], round_number: int, prompts: dict[str, str]
    ) -> dict[str, dict[str, Any]]:
        for role in role_names:
            event("diagnosis.progress", {"id": identifier, "role": role, "status": "asking"})
        with ThreadPoolExecutor(max_workers=len(role_names)) as pool:
            futures = {
                role: pool.submit(
                    _ask,
                    config.providers[roles[role]],
                    prompts[role],
                    config.timeout_s,
                    deadline,
                    valid_nodes,
                    config.rules,
                    requested_source,
                    **({"state": directory} if config.providers[roles[role]].kind == "cli" else {}),
                )
                for role in role_names
            }
            answers = {role: futures[role].result() for role in role_names}
        verified: dict[str, dict[str, Any]] = {}
        for role in role_names:
            event("diagnosis.progress", {"id": identifier, "role": role, "status": "verifying"})
            verified[role] = verify(answers[role], role, round_number)
        return verified

    participants: list[str] = [role for role in ("a", "b", "arbiter") if role in roles]
    if selected_mode == "pair_arbiter":
        participants.remove("arbiter")
    latest = ask_round(participants, 0, {role: context for role in participants})
    winner: dict[str, Any] | None = None
    status = "unverified"

    def fixed_choice(records: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        fixed = [
            records[role]
            for role in ("a", "b", "arbiter")
            if role in records and records[role].get("verdict") in {"fixed", "fixed_with_repro"}
        ]
        return (
            min(
                fixed,
                key=lambda item: (
                    item.get("verdict") != "fixed_with_repro",
                    _changed_lines(item.get("patch", "")),
                    participants.index(item["role"]),
                ),
            )
            if fixed
            else None
        )

    winner = fixed_choice(latest)
    review_count = config.max_rounds if selected_mode in {"pair", "pair_arbiter"} else 1
    for round_number in range(1, review_count + 1):
        if (winner is not None and selected_mode != "single") or time.monotonic() >= deadline:
            break
        prompts: dict[str, str] = {
            role: context
            + "\n\n# Previous answers and verification results\n"
            + json.dumps(latest, ensure_ascii=False)
            + "\nReview your answer on the evidence."
            for role in participants
        }
        latest = ask_round(participants, round_number, prompts)
        reviewed_winner = fixed_choice(latest)
        if reviewed_winner is not None and (
            winner is None
            or (
                reviewed_winner.get("verdict") != "fixed_with_repro",
                _changed_lines(reviewed_winner.get("patch", "")),
            )
            < (
                winner.get("verdict") != "fixed_with_repro",
                _changed_lines(winner.get("patch", "")),
            )
        ):
            winner = reviewed_winner
    if winner is not None:
        agree = (
            len(participants) == 2
            and latest["a"].get("root_cause_node") == latest["b"].get("root_cause_node")
            and latest["a"].get("root_cause_node") is not None
        )
        status = "agreed_verified" if agree else "verified"
    elif len(participants) == 1:
        winner = latest["a"]
        status = "unverified"
    elif selected_mode == "panel":
        counts: dict[str, int] = {}
        for record in latest.values():
            node = record.get("root_cause_node")
            if "error" not in record and isinstance(node, str):
                counts[node] = counts.get(node, 0) + 1
        majority = next((node for node, count in counts.items() if count >= 2), None)
        if majority is None:
            status = "disagreed"
        else:
            order = {"partial": 0, "no_effect": 1}
            agreeing = [
                record
                for record in latest.values()
                if "error" not in record and record.get("root_cause_node") == majority
            ]
            winner = min(
                agreeing,
                key=lambda item: (
                    order.get(str(item.get("verdict")), 2),
                    participants.index(item["role"]),
                ),
            )
            status = "majority_unverified"
    else:
        a, b = latest["a"], latest["b"]
        valid = [record for record in (a, b) if "error" not in record]
        same = a.get("root_cause_node") is not None and a.get("root_cause_node") == b.get(
            "root_cause_node"
        )
        if len(valid) == 1:
            winner, status = valid[0], "unverified"
        elif same:
            order = {"partial": 0, "no_effect": 1}
            winner = min(
                [a, b], key=lambda item: (order.get(str(item.get("verdict")), 2), item["role"])
            )
            status = "agreed_unverified"
        elif "arbiter" in roles and time.monotonic() < deadline:
            prompt = (
                context
                + "\n\n# Answers and all verification results\n"
                + json.dumps(history, ensure_ascii=False)
                + '\nChoose "a", "b", or "own" in the choice field.'
            )
            arbiter = ask_round(["arbiter"], review_count + 1, {"arbiter": prompt})["arbiter"]
            if arbiter.get("verdict") in {"fixed", "fixed_with_repro"}:
                winner, status = arbiter, "verified"
            elif arbiter.get("choice") in {"a", "b"} and "error" not in arbiter:
                winner, status = latest[arbiter["choice"]], "arbitrated"
            elif arbiter.get("choice") == "own" and "error" not in arbiter:
                winner, status = arbiter, "arbitrated"
            else:
                status = "disagreed"
        else:
            status = "disagreed"

    patch = winner.get("patch", "") if winner else ""
    if patch:
        (directory / "winner.patch").write_text(patch, encoding="utf-8", newline="\n")
    with Store(db_path(state)) as store:
        location = next(
            (
                f"{node.path}:{node.start_line}"
                for node in store.nodes()
                if winner and node.id == winner.get("root_cause_node")
            ),
            None,
        )
    root_cause = winner.get("root_cause_node") if winner else None
    in_test = isinstance(root_cause, str) and _is_test_file(root_cause.split("::", 1)[0])
    result: dict[str, Any] = _sanitize(
        {
            "id": identifier,
            "mode": selected_mode,
            "status": status,
            "winner": winner.get("role") if winner else None,
            "root_cause_node": root_cause,
            "root_cause_in_test": in_test and not patch,
            "explanation": winner.get("explanation") if winner else None,
            # A reproduction of a wrong test only calls that test again: it proves nothing.
            "repro_test": winner.get("repro_test")
            if winner and not (in_test and not patch)
            else None,
            "root_cause_location": location,
            "patch_path": str(directory / "winner.patch") if patch else None,
            "patch_changed_lines": _changed_lines(patch),
            "failure_ids": failure_ids,
            "problem_id": problem_id,
            "answers": history,
            "duration_ms": int((time.monotonic() - started) * 1000),
        },
        hidden,
    )
    (directory / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    event(
        "diagnosis.finished",
        {
            "id": identifier,
            "status": status,
            "winner": result["winner"],
            "root_cause_node": result["root_cause_node"],
            "patch_changed_lines": result["patch_changed_lines"],
        },
    )
    return result
