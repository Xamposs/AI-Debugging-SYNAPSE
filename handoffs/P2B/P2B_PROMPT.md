# P2B — LLM diagnosis: any provider, two models in consensus, an arbiter, verified patches

You are the single implementer of ONE large, bounded work package in the SYNAPSE repository.
The working directory is the repository root. P2A (multi-language runners) is already done. An
independent reviewer re-verifies everything, so report facts, not intentions.

Read first: `AGENTS.md` (rules 1 and 2: LLM patches only in copies; network only to endpoints the
user configured, only when a diagnosis is requested; keys never in a repo, log, event or report),
`docs/decisions/ADR-001-synapse-architecture.md`, `paths.py` (`default_config_dir`),
`projects.py`, `analysis.py`, `bench.py` (its repository copy with `extra_pythonpath` for
editable installs), `runner/`, `server/`, `mcp_server.py`, `cli.py`, `web/`.

**Goal.** SYNAPSE already knows *where* a failure is (failure paths, suspects). Now it asks LLMs
*why* and *how to fix it*, from **any provider the user configures** (OpenAI, Anthropic, Google,
DeepSeek, OpenRouter, Groq, Mistral, or a local Ollama / LM Studio / llama.cpp / vLLM server), and
it does not trust a single model: **two models diagnose independently, every proposed patch is
verified by actually running the tests in a copy of the project, the models review each other's
work when no patch is proven, and a third model (the arbiter) decides when they still disagree.**
The tests are the ground truth; opinions only break ties. SYNAPSE never applies a patch to the
target: it shows it, saves it, and hands it to the user or the coding agent.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data under `tests/data/` or `tmp_path`.
- **No new dependencies.** HTTP with the standard library (`urllib.request`, `json`,
  `concurrent.futures`). No SDKs.
- **No real network in the test suite.** Every LLM in tests is a fake HTTP server on
  `127.0.0.1:0` started in a thread (`http.server.ThreadingHTTPServer`) that returns scripted
  answers and records the requests it received.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings. All existing tests keep passing.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P2A: multi-language test runners`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Providers (`src/encomm_synapse/llm/`)

User-level file `default_config_dir() / "llm.json"` (outside every repository), written
atomically like `projects.json`:

```json
{
  "providers": {
    "gpt":    {"kind": "openai",    "base_url": "https://api.openai.com/v1", "model": "gpt-5.1", "api_key_env": "OPENAI_API_KEY"},
    "claude": {"kind": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"},
    "local":  {"kind": "openai",    "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3-coder:30b"}
  },
  "roles": {"a": "gpt", "b": "claude", "arbiter": "local"},
  "max_rounds": 2,
  "timeout_s": 180,
  "max_context_chars": 60000,
  "auto_diagnose": false
}
```

- `kind: "openai"` = any OpenAI-compatible endpoint: `POST {base_url}/chat/completions`,
  header `Authorization: Bearer <key>` (omitted when there is no key, e.g. local servers), body
  `{"model", "messages": [{"role": "system"}, {"role": "user"}], "temperature": 0}`; answer text =
  `choices[0].message.content`. This covers OpenAI, Google Gemini's OpenAI endpoint, DeepSeek,
  OpenRouter, Groq, Mistral, Ollama, LM Studio, llama.cpp server and vLLM.
- `kind: "anthropic"`: `POST {base_url}/v1/messages`, headers `x-api-key`,
  `anthropic-version: 2023-06-01`, `content-type: application/json`, body
  `{"model", "max_tokens": 8192, "system", "messages": [{"role": "user", "content": ...}]}`; answer
  text = concatenation of the `text` blocks of `content`.
- Optional per provider: `api_key` (literal, stored only in this user file), `api_key_env` (name of
  an environment variable, preferred), `headers` (extra headers), `max_tokens`.
- Pydantic models, validation errors with the field name. `roles` may name only `a` (single-model
  mode), `a` and `b` (two models, no arbiter), or all three.
- One function `complete(provider, system, user, timeout) -> str`. Errors become `LlmError` with
  a message that **never contains the key** (redact any header value from exceptions and logs).
- Keys never leave the user file / environment: not in events, run logs, diagnosis files, reports,
  API responses (the API returns `"api_key": "••••"` + last 4 characters when set), or exceptions.

## §2 Context (`diagnosis/context.py`)

Build one text context, at most `max_context_chars`, cut in this priority order (lowest first
removed): the project's language mix and test adapters; the current failures (test id, message,
the trace text cut to 4 000 characters each, at most 10); each failure path as a list of node ids
with file:line; the top 5 suspects (combined key) with score and proximity; the **source** of every
node on the failure paths and of the top 5 suspects (exact line range from the graph, at most 150
lines per node, with line numbers); the last 20 `node.changed` events (node id, kind, time); the
file list of the failure-path files' directories. Every part has a heading. The context is saved
in the diagnosis directory so the user can see exactly what was sent.

## §3 The protocol (`diagnosis/consensus.py`)

System rules given to every model (one constant, also shown in the UI):

1. Answer with **one JSON object only**:
   `{"root_cause_node": "<node id from the context>", "explanation": "...", "confidence": 0.0-1.0,
   "patch": "<unified diff, paths relative to the project root, a/ and b/ prefixes, or empty>"}`.
2. The tests define correct behaviour. Never change, delete or weaken a test; a patch that
   touches a test file is rejected.
3. Make the smallest patch that fixes the root cause, not the symptom.
4. In a review round you see the other model's answer and the real test results of both patches;
   keep or change your answer on evidence, and say which in `explanation`.

Parsing: take the first balanced `{...}` in the answer (models wrap JSON in prose or fences). One
retry with "Your previous answer was not valid JSON for the schema; answer again with the JSON
object only." Then the answer is `invalid`.

**Patch verification** (`diagnosis/verify.py`): copy the project into
`state_dir/diagnosis/<id>/work-<role>-<round>` (reuse the bench copy logic, including
`extra_pythonpath` for editable installs; shadow-style for other languages), `git apply --check`
then `git apply` (through `resolve_tool("git")`; without git → status `unverified`), refuse
patches that touch test files (`is_test_node` rules on paths) → `rejected_test_edit`, then run the
**previously failing tests plus the tests selected for the nodes the patch touches** with the
existing adapters (state for that run under the work directory, never the target's state).
Verdicts: `fixed` (all previously failing tests pass and no selected test fails), `partial` (some
fixed, none newly failing), `regressed` (a selected test that passed before now fails),
`no_effect`, `does_not_apply`, `rejected_test_edit`, `unverified`, `empty`.

**Decision:**

1. Round 0: A and B answer **independently and in parallel** on the same context. Verify both.
2. If at least one patch is `fixed`: the winner is the `fixed` patch (both fixed → the smaller diff
   in changed lines; equal → A). Status `verified`; if both named the same `root_cause_node`,
   status `agreed_verified`. Stop.
3. Otherwise, review rounds 1..`max_rounds`: each model receives the context, its own answer, the
   other's answer and both verdicts with the failing test output from the verification runs, and
   answers again. Verify. Apply rule 2 after each round.
4. After the last round with no `fixed` patch:
   - same `root_cause_node` → status `agreed_unverified` (the better verdict's patch is shown, in
     the order `partial` > `no_effect` > the rest);
   - otherwise, with an arbiter: it receives the context, both final answers, all verdicts and
     outputs, and answers with the same JSON plus `"choice": "a" | "b" | "own"`. If it gives its own
     patch, verify it (rule 2 applies). Status `arbitrated` (or `verified` if its patch is fixed);
   - without an arbiter → `disagreed`.
5. Single-model mode: round 0 plus one self-review round with the verdict; status `verified` or
   `unverified`.

A diagnosis has a hard total time budget (`timeout_s × (2 + 2 × max_rounds + 1)`); a model that
times out or errors is recorded with that error and the protocol continues with the other.

## §4 Storage, events, API, CLI, MCP

- `state_dir/diagnosis/<id>/`: `context.md`, `answers.json` (every round, every role, verdicts,
  timings, token usage if returned), `result.json`, and `winner.patch` when there is one. Work
  copies are deleted after the diagnosis (keep them with `--keep-work`).
- Events (append-only): `diagnosis.started` (id, roles → provider name + model), `diagnosis.answer`
  (id, role, round, root_cause_node, confidence, verdict), `diagnosis.finished` (id, status,
  winner role, root_cause_node, patch stats). No keys, no full context, no full patches in events.
- API (same Host/origin protection as today): `POST /api/diagnose` (starts in the background;
  409 when one is running; 400 when no `a` role is configured), `GET /api/diagnoses`,
  `GET /api/diagnoses/{id}`, `GET /api/diagnoses/{id}/patch` (`text/x-diff`), and on the hub
  `GET /api/llm` (keys masked) and `PUT /api/llm` (a masked value keeps the stored key),
  `POST /api/llm/test/{provider}` (one tiny request, returns ok + latency or the redacted error).
- `auto_diagnose: true`: after a test run whose current failure set is new (not diagnosed before,
  compare the sorted failing test ids), start a diagnosis if none is running.
- CLI: `synapse diagnose <path> [--json] [--keep-work]` (prints status, root cause, explanation,
  verdicts per round, and the patch path), `synapse llm list`, `synapse llm test <provider>`.
- MCP: `synapse_diagnose` (runs one diagnosis and returns `result.json` plus the winning patch
  text) and `synapse_diagnosis` (latest result). An agent may then apply the patch itself;
  SYNAPSE does not.

## §5 UI

- Project page: a **Diagnose** button and panel. While running: per role, the provider and model,
  the round, and the verdict as it arrives (live from events). When finished: the status in plain
  words ("Both models agree and the patch makes the failing tests pass", "Models disagreed; the
  arbiter chose B", ...), the root-cause node (click → focus it on the map, it gets a distinct
  ring), each model's explanation, the verdict table per round, and the winning patch with
  **Copy** and **Download .patch**. No apply button.
- Hub: an **LLM settings** page: providers (add, edit, delete, test), roles a / b / arbiter,
  `max_rounds`, `auto_diagnose`. Key fields are password inputs and show only the mask.
- Plain JS/CSS like the existing UI, no CDN, relative URLs.

## §6 Tests (all through fake servers and the `py_failing` fixture copied to `tmp_path`)

- Both provider kinds: request path, headers, body; the answer extraction; no `Authorization`
  header without a key; extra headers; timeout → `LlmError`; HTTP 401 → `LlmError` whose message
  does not contain the key.
- JSON extraction from prose and fenced answers; the retry; `invalid`.
- Verification: a correct patch → `fixed`; a no-op patch → `no_effect`; a patch breaking another
  test → `regressed`; a malformed patch → `does_not_apply`; a patch touching `tests/` →
  `rejected_test_edit`; the target snapshot is unchanged in every case.
- Protocol: (1) A fixed, B wrong → `verified`, winner A; (2) both wrong in round 0, B fixed in
  round 1 → `verified`, winner B, A's review request contained B's answer and verdict;
  (3) disagreement to the end → arbiter called with both answers → `arbitrated`; (4) same root
  cause, no fix → `agreed_unverified`, arbiter not called; (5) no arbiter → `disagreed`;
  (6) single model; (7) A times out → the protocol finishes with B.
- Secrets: configure a key `sk-test-SECRET-123`, run a full diagnosis with a fake server that fails
  once with 401 and then answers; the string appears in **no** event, file under the state
  directory, API response, CLI output or log.
- API: 409 while running; masked keys on GET; PUT with the mask keeps the key; origin protection.
- MCP `synapse_diagnose` returns the winning patch.
- `auto_diagnose` starts once per new failure set.

## §7 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §8 README

A section "LLM diagnosis": what the protocol does, the `llm.json` format, and ready examples for
OpenAI, Anthropic, Google Gemini (OpenAI-compatible endpoint), DeepSeek, OpenRouter, Ollama and
LM Studio; how to keep keys in environment variables; that patches are never applied.

## §9 Manual check

If an LLM is reachable on this machine (a local Ollama / LM Studio, or a key in the environment),
configure it as `a` (and `b` if there are two), run `synapse diagnose` on a temporary copy of
`tests/fixtures/py_failing` and report status, verdicts and time. Otherwise report that no model was
reachable and show the same run against the fake servers via the CLI.

## §10 Report

Write `handoffs/P2B/P2B_REPORT.md` and print the same text: status, preflight, files, the last
line of each gate, the manual check, choices where the prompt was silent, and what did not work.
