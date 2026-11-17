# P9C report

Status: **in progress; §1 is partially implemented**.

## Requirement conflict

The earlier runtime-network conflict was resolved by the reviewer: `AGENTS.md` now permits npm installation of the four listed official CLIs only after explicit confirmation showing the exact command. Work has resumed from §2.

## §0 Preflight

- Repository root verified; `git log -1 --format=%s`: `P9C inputs`; initial `git status --short`: empty. The first Git executable on PATH was inaccessible; Git for Windows worked.
- First `uv run pytest`: `1 warning, 52 errors in 6.75s`; collection loaded Pydantic from the inherited Hermes `PYTHONPATH` instead of the project's environment.
- Retried with `PYTHONPATH` and `PYTHONHOME` unset, Git for Windows first on PATH, and a fresh scratch pytest base: `397 passed in 410.26s (0:06:50)`.

## §1 Models page — partial

Saved models remain above a new subscription section with account-state rows; the API-key section is collapsed by default, and Z.AI appears in the subscription section. Sign-out instructions are shown without signing out. Codex and Claude sign-out help was checked locally; Qwen's `/logout` is documented upstream. Gemini's sign-out command was not verified.

**Important limitation:** installation now has a confirmation flow, but account rows do not yet update live during login, and Gemini/Qwen connection status and Gemini sign-out guidance are incomplete. This is not a completed one-click connection flow. The existing P9B login behavior remains underneath the new interface. The page-structure test was expanded; it does not prove end-to-end sign-in.

## §2 One-click connection — in progress

Added an allowlisted background npm installer with command confirmation, safe progress, per-install cancellation, and an explicitly re-confirmed user-prefix retry on permission errors. Targeted fake-process tests passed (13 tests including existing subscription and model-page tests); Ruff and both platform mypy checks passed. This is not yet a completed connection flow: Gemini/Qwen sign-in and status, connected-state model saving, and custom-config prefix resolution remain incomplete and have not been tested against the real providers. As a manual development-time lookup, `npm view <package> name version` returned `@openai/codex` 0.169.0, `@anthropic-ai/claude-code` 2.1.326, `@google/gemini-cli` 0.68.0, and `@qwen-code/qwen-code` 0.28.0. No packages were installed.

After approval was requested, the owner approved Gemini and Qwen only, explicitly prohibited the Hermes Node prefix, and selected the SYNAPSE npm prefix. System Node appeared at `C:\Program Files\nodejs\node.exe` (v26.13.1) and npm at `C:\Program Files\nodejs\npm.cmd` (11.20.0); the session's inherited PATH still lists Hermes first, so discovery and child PATHs were changed to prefer system Node and exclude Hermes. The SYNAPSE prefix `C:\Users\xampos\AppData\Local\synapse\npm` did not exist at the last check. No CLI packages have yet been installed. A fake test confirmed system-Node precedence and Hermes exclusion; the expanded targeted suite passed 14 tests. A full post-change suite is still required.

## §3 Gemini and Qwen adapters — not started

The existing adapters still fail closed for Gemini and Qwen. They were not installed, signed in, or tested with real prompts or new fakes.

## §4 Static baseline and §5 small fixes — not started

No baseline migration, reset action, static-check change, subprocess portability fix, label collision handling, or Explorer layout fix was implemented.

## §6 Gates after the partial §1 changes

- `uv run pytest` with the clean environment and fresh scratch pytest base: `397 passed in 410.40s (0:06:50)`.
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `138 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 134 source files`
- `uv run mypy --platform linux src tests`: `Success: no issues found in 134 source files`
- `node --check src/encomm_synapse/web/llm.js` and `git diff --check` exited successfully without output.

## §7 Manual checks — partial

An isolated local hub with an empty scratch configuration showed Codex `Connected ✓`, Claude `Not signed in`, and Gemini and Qwen `Not installed`. The API-key section started closed and opened on click; Codex Remove displayed `codex logout` and Copy. No login, sign-out, diagnosis, Kalhas check, or requested screenshots were performed.

The installed `codex login --help`, `codex login status --help`, `claude auth login --help`, `claude auth status --help`, `codex logout --help`, and `claude auth logout --help` were inspected. No answer adapter was exercised for real in this session. The unchanged P9B Codex answer command uses `exec --sandbox read-only --skip-git-repo-check --ephemeral --ignore-user-config --config 'web_search="disabled"' --disable shell_tool --disable view_image --disable image_generation --disable in_app_browser --disable browser_use_external --disable browser_use_full_cdp_access --disable remote_plugin --disable code_mode_host --disable tool_suggest --disable skill_mcp_dependency_install --disable hooks --disable plugins --disable apps --disable browser_use --disable computer_use --disable multi_agent --json -m <model> -`; Claude uses `-p --model <model> --output-format json --tools '' --safe-mode --strict-mcp-config --no-session-persistence --no-chrome`. Both receive the prompt on stdin in an empty temporary working directory. These are existing source flags, not newly verified real answers.

## Files changed

- `src/encomm_synapse/web/hub.html`
- `src/encomm_synapse/web/llm.js`
- `src/encomm_synapse/web/styles.css`
- `tests/test_model_page.py`
- `src/encomm_synapse/llm/install.py`
- `src/encomm_synapse/llm/cli.py`
- `src/encomm_synapse/runner/adapters.py`
- `src/encomm_synapse/server/hub.py`
- `tests/test_cli_install.py`
- `handoffs/P9C/P9C_REPORT.md`

No git write was performed. The partial UI changes remain in the working tree for review; their limitations are stated above.