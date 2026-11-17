# P9D report

Status: **PARTIAL.** The static baseline and reset, package labels, requested FlowForge checks, and eight screenshots are in place. The Gemini adapter now gets past exit 55, but a real Gemini answer has not been obtained; the provider rejects the account configuration. Comprehensive automated banner and status-ring coverage remains incomplete. No commit or push was made.

## §0 Preflight

- Continuation started at `dcd386b` (`P9D part 3: test results UI, account models, portability`) with a clean working tree. The original preflight was performed in earlier work; this continuation did not run a full preflight suite before changes.

## §1 Models

- The previously implemented account synchronization provides connected subscription models in the pickers. The FlowForge AI panel showed the central Codex default and 19 options including None.
- Current CLI status reports Codex, Claude, and Gemini installed and connected; Qwen installed but not connected. Gemini's status check only verifies the presence of its OAuth credential file and does not establish that the account can answer.

## §2 CLI installations and adapters — PARTIAL

- Claude, Gemini, and Qwen are installed in the SYNAPSE npm prefix. A real Claude `sonnet` adapter prompt returned `hello` in 3.2 seconds. The real Codex diagnosis described below produced model responses.
- The exact previous Gemini adapter command with `gemini-2.5-pro` reproduced exit 55. Its stderr identified the untrusted fresh working directory in headless mode. The adapter now passes `--skip-trust` for its own newly created empty directory and prepends `Answer only; do not run tools.` The UI marks Gemini's restriction as partial. Stderr was not written to a file or report.
- With this flag Gemini gets past exit 55 but exits 1; the service reports that this CLI is no longer supported for Gemini Code Assist for individuals. This matches [reports in the Gemini CLI project](https://github.com/google-gemini/gemini-cli/discussions/29642) about the individual OAuth tier. Attempts using `gemini-2.5-pro`, `auto`, and `gemini-3.5-flash` did not yield an answer. A compatible account or API configuration would be needed; neither was available for a real answer in this session. Qwen was not verified with a real answer because it remained disconnected.
- Gemini flags: `-p "" --approval-mode plan --skip-trust -o json -m <model>`. Qwen: `-p "" --approval-mode plan --safe-mode --max-tool-calls 0 -o json -m <model>`. Claude: `-p --model <model> --output-format json --tools "" --safe-mode --strict-mcp-config --no-session-persistence --no-chrome`. Codex uses `exec`, read-only sandbox, ephemeral execution, disabled web search/tools/plugins and JSON output. Prompts are delivered via stdin in an empty temporary working directory.

## §3 Test runs — PARTIAL

- The existing menu, progress, result banner, Tests tab, and test status rings were exercised visually on the passed and failed FlowForge runs. The Tests list API has focused automated coverage. Comprehensive automated tests for every banner, menu state, and ring aggregation remain incomplete.

## §4 Static baselines and small fixes

- A checker's first completed snapshot is its baseline. A `checks.baseline` event is appended for new runs and for legacy state when first read. Reset appends a baseline event pointing to each checker's latest completed snapshot. Baseline diagnostics remain visible in Checks but do not become Problems; a later new error does, and a fixed then reappearing error is new again. Tests cover initial/legacy state, reset, new errors and reappearance.
- Architecture labels are shortened independently by source root; IDs and hover retain full paths. This was verified with a FlowForge map containing both main and test source roots. Earlier work supplied Windows flag fallbacks, map label collision avoidance, one-line Explorer labels, and the unresolved-reference explanation in the Map key.
- Encomm-Kalhas completed Ruff (0 errors, 1 warning) and mypy (41 errors). All 42 diagnostics were baseline; static Problems were 0. Its Git status was identical before and after the check.

## §5 Gates

- `uv run pytest` — `421 passed in 381.46s (0:06:21)`
- `uv run ruff check .` — `All checks passed!`
- `uv run ruff format --check .` — `142 files already formatted`
- `uv run mypy src tests` — `Success: no issues found in 138 source files`
- `uv run mypy --platform linux src tests` — `Success: no issues found in 138 source files`
- `node --check` passed for `app.js` and `llm.js`; `git diff --check` passed.

## §6 Windows manual checks

- Original FlowForge's most recent full Maven run showed 38 passed, 0 failed, and the passed banner, Tests tab, and green ring. The earlier run completed in 3.748 seconds. The original Git status was unchanged during the later copy check.
- A temporary copy had one assertion changed, was added as a project, and ran the full Maven suite: 37 passed and 1 failed. The failed banner, one Problem, and red ring were visible. A Codex single-model diagnosis returned `unverified` in 40.3 seconds; the UI reported no patch could be proven. The temporary project and copy were removed afterward. A separate isolated run also returned `unverified` in 32.1 seconds.
- Headless Edge screenshots in `handoffs/P9D/`: `models.png`, `ai-panel.png`, `passed.png`, `tests-tab.png`, `failed.png`, `diagnose.png`, `checks-baseline.png`, and `labels.png`. The failed and diagnosis captures precede the final source-root label adjustment; `labels.png` shows the final labels.

## Files changed in this continuation

- `src/encomm_synapse/checks/runner.py`, `problems.py`, `server/app.py`, `view/aggregate.py`, `llm/cli.py`.
- `src/encomm_synapse/web/app.js`, `llm.js`.
- `tests/test_checks.py`, `test_subscription_cli.py`, `test_view.py`.
- `handoffs/P9D/P9D_REPORT.md` and the eight PNG screenshots listed above.

## Remaining limitations

- A real Gemini answer is still required. The exit-55 trust problem is fixed, but the subsequent service/account rejection is unresolved. No successful real Qwen answer was obtained.
- Complete automated banner, disabled-menu and ring-aggregation tests were not added in this continuation; visual evidence is not a substitute for all of them. The result is not a complete P9D acceptance verdict.
