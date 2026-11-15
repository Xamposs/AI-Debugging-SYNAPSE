# P3 — diagnosis that survives real models and real repositories, measured; doctor; polish

You are the single implementer of ONE large, bounded work package in the SYNAPSE repository.
The working directory is the repository root. P2A and P2B are done and reviewed. An independent
reviewer re-verifies everything, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (the reviewer added the
P2 notes and the isolation boundary), `handoffs/P2A/P2A_REPORT.md`, `handoffs/P2B/P2B_REPORT.md`,
`diagnosis/`, `llm/`, `bench.py`, `runner/`, `server/`, `web/`, `cli.py`, `mcp_server.py`.

**What the reviewer found.** The protocol works end to end against fake models (a model that edited
a test was rejected, the other model fixed the bug in review round 1, the target stayed unchanged,
no key leaked). Four things stop it from being useful with real models on a real repository:

1. **Real models write sloppy diffs.** A one-line patch with a wrong hunk header or without trailing
   context is `does_not_apply` under strict `git apply` (the reviewer reproduced it; GNU `patch`
   applies the same diff with fuzz 1). On Windows, targets often have CRLF files and models answer
   in LF. Today a correct fix in a sloppy diff counts as a failure.
2. **Verification is too slow for a large repository.** Every verification copies the whole target,
   scans all of it for secrets and re-indexes the copy from scratch (on the owner's 11 000-node
   repository that is minutes per patch, times two models, times rounds).
3. **Nobody knows whether two models beat one.** The protocol is unmeasured.
4. **The diagnosis panel is hard to read** (no column headers, explanations shown as unlabeled
   `a: A` lines repeated per round, generic status text, a white border off-theme).

Plus: a fresh machine has no grammars for some languages and indexing then silently produces no
symbols for those files; nothing tells the user.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data under `tests/data/` or `tmp_path`.
- No new dependencies (`difflib` is stdlib). No real network in tests: models are fake
  `ThreadingHTTPServer`s on `127.0.0.1:0`.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings. All existing tests keep passing.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P2B: LLM diagnosis with consensus`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Patches that real models can produce (`diagnosis/patching.py`)

- **Answer schema** gains an optional `edits` list, preferred over `patch`:
  `"edits": [{"path": "calc/core.py", "old": "<exact text from the file>", "new": "<replacement>"}]`.
  `old` must occur **exactly once** in the file (compared after normalising line endings to LF);
  `old: ""` with a non-existing path creates a file. An answer with `edits` ignores `patch`. Update
  `SYSTEM_RULES` to ask for `edits` first ("copy `old` exactly from the source in the context, with
  enough lines to be unique") and to allow `patch` as an alternative.
- **Applying a `patch`**, in the work copy, stop at the first that succeeds:
  1. `git apply --check` / `git apply`;
  2. the same with `--recount`;
  3. `--recount --ignore-whitespace -C1`;
  4. if the target file is CRLF: the patch with its lines for that file converted to CRLF, then
     steps 1–3 again.
  Record which strategy applied (`apply_strategy` in the answer record).
- **Canonical patch.** After edits or a patch are applied, SYNAPSE writes its **own** diff of every
  touched file (original target bytes vs patched work bytes, `difflib.unified_diff`, 3 lines of
  context, `a/` `b/` headers, the file's own line endings kept, `\ No newline at end of file` when
  needed). This canonical diff is what is verified, stored as `winner.patch`, shown, copied,
  downloaded and returned by MCP, and it must pass `git apply --check` against an untouched copy of
  the target (test it).
- Path safety, test-file rejection and secret rules from P2B apply to `edits` exactly as to
  `patch`.

## §2 Fast verification on large repositories

- **Persistent work copies**: `state_dir/work/<role>` (role `a`, `b`, `arbiter`) synchronised with
  the incremental `sync_shadow` logic (new/changed/deleted files, dependency directories excluded
  as today) instead of a full copy per verification. Before each verification the files touched by
  the previous verification are restored from the target, so a work copy always starts equal to the
  target. Parallel A and B never share a copy.
- **Work state without re-indexing**: the work state starts as a SQLite backup
  (`sqlite3.Connection.backup`) of the target's state database (graph, coverage, test statuses);
  then only the touched files are re-indexed with the indexer's existing per-file path (the watcher
  uses one). Events from verification runs go to the work state, never to the target state.
- **Secret scan** only over the files copied or changed in this sync (the first sync scans all),
  with the result cached by (path, size, mtime) in the work state.
- `--keep-work` keeps the work copies and states as they are after the run; otherwise the copies
  persist (that is the point) but the patched files are restored at the end.
- Measure and report in the answer record: `copy_ms`, `index_ms`, `tests_ms`.
- A test proves: the second verification of the same diagnosis copies only the touched files
  (count file writes), and the work copy equals the target after the diagnosis.

## §3 Project rules and user rules in the context

- The context gains a section "Project instructions": the first 4 000 characters each of the
  target's `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `.github/copilot-instructions.md` when they
  exist (read-only).
- `llm.json` gains `"rules": "<free text>"`, appended to `SYSTEM_RULES` under "User rules", and
  editable in the hub settings page. Both are shown in the "Rules sent to models" disclosure.

## §4 Measuring the protocol: `synapse bench --diagnose`

Extend the benchmark: for each **detected** mutant (as in S09/S10), keep the mutated copy, run the
test baseline on it, then run a diagnosis on it with the configured roles, and record:
`status`, winner verdict, `root_found` (winner's `root_cause_node` equals the mutated node),
`fixed` (winner verdict `fixed`), `restores_original` (the canonical patch makes the mutated
function's source equal to the original again, ignoring whitespace), number of model calls, the
provider token usage when returned, and wall time.

- `--diagnose-mode consensus|single|compare` (default `consensus`; `single` uses only role `a`;
  `compare` runs both on every mutant and reports them side by side).
- Report (JSON + Markdown, like the existing bench report): per mode the rates of `fixed`,
  `root_found`, `restores_original`, the mean calls, tokens and seconds per mutant, and the status
  distribution. In `compare`, also the mutants where consensus fixed and single did not, and the
  reverse.
- `--max-mutants` bounds model spending; print the number of model calls before starting and
  require `--yes` when more than 20 calls are expected.
- Tests with fake models whose answers are scripted per mutant (one model always right, one always
  wrong; one right only in review) prove the rates and the compare output.

## §5 Settings: any provider in two clicks, local models found automatically

- Hub settings page: a **preset** select that fills `kind` and `base_url`: OpenAI, Anthropic,
  Google Gemini (`https://generativelanguage.googleapis.com/v1beta/openai`), DeepSeek
  (`https://api.deepseek.com/v1`), OpenRouter (`https://openrouter.ai/api/v1`), Groq
  (`https://api.groq.com/openai/v1`), Mistral (`https://api.mistral.ai/v1`), xAI
  (`https://api.x.ai/v1`), Ollama (`http://127.0.0.1:11434/v1`), LM Studio
  (`http://127.0.0.1:1234/v1`), llama.cpp (`http://127.0.0.1:8080/v1`), vLLM
  (`http://127.0.0.1:8000/v1`), Custom.
- **Find local models** button: `GET /api/llm/local` probes only `127.0.0.1` on 11434, 1234, 8080
  and 8000 (`GET /v1/models`, 1.5 s timeout each) and lists the servers and model ids found; one
  click adds a provider. This is a user-requested action, so it is allowed under AGENTS rule 2.
- **Models list** for a configured provider: `GET /api/llm/models/{provider}` calls
  `{base_url}/models` (OpenAI-compatible) or `{base_url}/v1/models` (Anthropic) and fills a model
  select; failure falls back to free text.
- A warning in the settings when roles `a` and `b` use the same provider and model ("two copies of
  the same model agree with each other; use two different model families").

## §6 Diagnosis panel and agent hand-off (UI)

- Use the existing dark theme for the dialog (no white border).
- Status sentence per status: `agreed_verified` "Both models found the same cause and the patch
  makes the failing tests pass"; `verified` "A patch makes the failing tests pass (model X)";
  `agreed_unverified` "Both models blame the same code, but no patch was proven";
  `arbitrated` "The models disagreed; the arbiter chose X"; `disagreed` "The models disagreed and
  there is no arbiter"; `unverified` "No patch could be proven".
- A table with headers Round, Role, Provider / model, Root cause, Confidence, Verdict, Applied
  with, Time; clicking a row expands that answer's explanation and its test output tail.
- Root cause chip → focuses the node on the map with the distinct ring (as P2B specified; check it
  works).
- Buttons: **Copy patch**, **Download .patch**, and **Copy for agent**: a ready text for Codex,
  Claude Code or OpenCode: the failing tests, the root cause node with file:line, the explanation,
  the canonical patch, "SYNAPSE verified this patch in a copy: <tests> pass. Apply it, then run
  <tests>."
- Live progress while running: one line per role showing "asking", "verifying", the verdict.

## §7 `synapse doctor` and missing grammars

- Indexing records the languages it skipped because their grammar is not available locally;
  `graph.indexed` carries `missing_grammars: [{language, files}]`; the project page shows a banner
  "N files in C, Ruby are not mapped: run `synapse grammars fetch`".
- `synapse doctor [path]` prints, each with ok / warning / missing: Python version, grammars present
  and missing for the languages of the target, each detected test adapter and whether its tool is
  found (`resolve_tool`), git, the configured LLM providers (config valid, key present via env or
  file — never printed — and, with `--online`, a tiny request with latency), the MCP command lines
  for Codex, Claude Code and OpenCode for this target, and the state directory with its size.
  Exit code 0 when nothing is missing, 1 otherwise. `--json` for machines.

## §8 Tests

Every section above has tests; in particular: sloppy diffs (wrong counts, missing trailing
context, CRLF target) apply and yield a canonical patch that `git apply --check` accepts against
the untouched target; `edits` with a non-unique or missing `old` → `does_not_apply`; work-copy
reuse and restore; work state from backup with only touched files re-indexed; rules in the context;
bench `--diagnose` in all three modes; settings presets and local discovery (a fake server on a
free port, with the probe ports injectable for the test); `missing_grammars` (monkeypatch the
grammar check); `synapse doctor --json`.

## §9 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §10 Manual check

1. `uv run synapse doctor "C:\Users\xampos\Desktop\Encomm-Kalhas"` → paste the output.
2. On the real repository (read-only; record `git status --short` before and after, it must be
   identical): with fake models scripted to answer the mutated node with an `edits` fix, run
   `synapse bench --diagnose` with `--scope kalhas/domain_packs/conformance_stockflow
   --tests tests/test_conformance_stockflow_domain_pack.py --max-mutants 5 --seed 3` and report the
   verification timings (`copy_ms`, `index_ms`, `tests_ms`) of the first and of later
   verifications.
3. If a real model is configured on this machine, run the same with `--max-mutants 3
   --diagnose-mode compare` and report the rates; otherwise say so.

## §11 Report

Write `handoffs/P3/P3_REPORT.md` and print the same text: status, preflight, files, the last line
of each gate, the manual check, choices where the prompt was silent, and what did not work.
