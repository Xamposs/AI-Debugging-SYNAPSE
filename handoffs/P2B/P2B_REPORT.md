# P2B report

Report file: [handoffs/P2B/P2B_REPORT.md](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P2B/P2B_REPORT.md>)

## Status

**PARTIAL.** Provider configuration and clients, diagnosis context, consensus and patch verification, storage and events, HTTP APIs, CLI, MCP, UI, README, and fake-provider tests are implemented. The hard network-isolation and total-time guarantees are not fully enforced; see “What did not work.”

## Preflight

- `git log -1 --format=%s`: `P2A: multi-language test runners`.
- `git status --short`: empty.
- `uv run pytest`: `156 passed in 119.15s (0:01:59)`. `TEMP` and `TMP` were directed to a writable directory outside the target because the default temporary directory was inaccessible.

## Files

- Added `src/encomm_synapse/llm/{__init__,config,client}.py`, `src/encomm_synapse/diagnosis/{__init__,context,consensus,verify}.py`, and `src/encomm_synapse/server/diagnosis.py`.
- Added `src/encomm_synapse/web/diagnosis.js`, `src/encomm_synapse/web/llm.js`, `tests/conftest.py`, and `tests/test_diagnosis.py`.
- Modified `README.md`; the CLI and MCP server; the runner's environment handling; the project and hub servers; and the project/hub HTML, JavaScript, and CSS.
- Added this report. No repository git metadata was changed. As required for verification, `git apply` was run against temporary work copies only.

## Gates

Last output line from each gate, with `TEMP` and `TMP` set to the writable external temporary directory for pytest:

- `uv run pytest`: `167 passed in 143.54s (0:02:23)`
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `80 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 77 source files`

The diagnosis and S07 MCP acceptance checks passed together: `14 passed in 27.97s`. JavaScript syntax checks for the three changed/new scripts also passed.

## Manual check

No supported provider API-key environment variable or user `llm.json` was found, and no local listener was observed on ports 11434 or 1234. No real model request was made.

I ran `synapse diagnose` through the CLI against a threaded fake OpenAI-compatible server and a temporary copy of `tests/fixtures/py_failing`. It returned exit code 0, status `verified`, winner `a`, root cause `calc/core.py::checked`, and verdict `fixed` for round 0. Diagnosis time was 1,484 ms. The target snapshot was unchanged. The temporary run is under `C:\Users\xampos\synapse-s07-temp\synapse-p2b-manual-57lcan5_`.

## Choices

- Model keys are resolved from the named environment variable before a literal key. Configuration writes use a temporary file and atomic replacement. Keys and extra header values are masked for the hub API and redacted from provider output and diagnosis artifacts; HTTP redirects and environment proxies are disabled for model requests.
- Verification rejects ambiguous, renamed, binary, symlink, escaping, and test-file diffs. It also declines to copy a target containing a configured secret. Tests receive an environment with configured secret values removed.
- Verification state is a sibling of the work copy inside the diagnosis directory: P2A's runner rejects a state directory inside its target. Work copies and their state are removed unless `--keep-work` is set.
- When stored failure data lacks trace text, context uses the corresponding run-log tail. Low-priority context sections are removed first to fit the configured limit.
- MCP diagnosis tools are registered when role `a` is configured at MCP server creation. This preserves the existing S07 acceptance test's exact tool list when no model is configured; restart MCP after adding a provider.
- A lone valid response wins as `unverified` when the other model fails and no patch is fixed. Numeric provider token usage is recorded when returned.

## What did not work

- **Network and process isolation:** verification runs test and build processes in copies, but those processes are not network-sandboxed and can execute project-controlled code. In particular, a [Gradle wrapper](https://docs.gradle.org/current/userguide/gradle_wrapper.html) can download its distribution before Gradle receives `--offline`. Processes can also use absolute paths or read other accessible files. Consequently the requested absolute no-network, secret-containment, and target-read-only guarantees cannot be claimed for arbitrary projects. CLI baseline tests also inherit the existing P2A runner's isolation limitations.
- **Hard total time budget:** model requests and test processes receive timeouts and the remaining budget is checked between stages, but blocking filesystem work, indexing, DNS/streaming operations, and multi-step runner execution are not forcibly terminated at the overall deadline.
- The conservative diff parser rejects paths containing whitespace and rename/copy diffs, even when a model's unified diff would otherwise be valid. Rust files containing both production functions and indexed test functions are conservatively treated as test files.
- Real patch verification was exercised with the Python fixture. The copy excludes dependency directories such as `node_modules` and `.venv`; projects that require those directories or a separate restore may therefore be unverified. Real multi-language patch verification was not tested.
- No real provider or visual browser session was available for the manual check. The UI was syntax-checked and its backing API was tested, but its layout and live interaction were not visually verified.
