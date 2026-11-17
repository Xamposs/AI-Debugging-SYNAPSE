# P9B report

Report file: [P9B_REPORT.md](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P9B/P9B_REPORT.md>).

Status: **partially implemented; final gates passed**. Preflight found `P9B inputs`, an initially clean working tree, and `uv run pytest`: 364 passed in 406.42s (0:06:46), using a fresh temporary root. Full test gates: §1, 372 passed in 417.70s (0:06:57); §2, 378 passed in 392.81s (0:06:32); §3, 395 passed in 398.93s (0:06:38); §4, 397 passed in 399.57s (0:06:39). The final suite was rerun after an AI chip correction.

§1: The installed Codex CLI is signed in, the installed Claude CLI is signed out, and Gemini and Qwen are not installed. A tiny real Codex prompt through the new adapter returned `OK` in 6.59 seconds; the Models page showed `Connected`. The official visible Claude login was started and is awaiting user action, so a real Claude answer and latency have not been verified. Codex and Claude have fake-process coverage for 60,000-character stdin prompts, empty working directories, flags and output parsing; fakes also exercise login URL/code handling, timeout and cancellation. Gemini and Qwen fail closed because their required no-tools isolation has not been verified. Their working answer adapters and in-app sign-in are not implemented, and their prompt execution has not been tested with fakes. CLI stderr is omitted from the diagnosis log with a generic notice to avoid credential disclosure, so the requested redacted stderr detail is unavailable. The Z.AI Coding Plan preset uses the OpenAI-compatible endpoint documented by [Z.AI](https://zcode.z.ai/en/docs/configuration). Status polling does not send background model prompts.

§2: Central models can be searched and favorited. Projects can save a mode and model roles in `ai.json`, or use the central default. UI, CLI, automatic, and MCP diagnosis paths resolve the project choice; CLI overrides are temporary. An isolated browser check saved a two-model selection and verified the header, Diagnose panel and Change action. Searching the saved-model list re-renders the central options from their saved values, so unsaved changes to those options can be lost. Ruff, formatting, Windows mypy and Linux-targeted mypy passed.

§3: The hub and `synapse add` inspect folder risk before registry changes, with explicit confirmation for confirmable warnings. Selection remains blocked even after confirmation when state would be inside the target, to preserve the target read-only rule. An isolated browser check verified the home-folder refusal and confirmation for a markerless folder. Indexing errors are stored with configured keys redacted, shown on the card, and retryable. Folder-browser marker icons inspect at most 250 entries per candidate and can miss a marker in a very large directory; the actual add check has no such icon limit. Ruff, formatting, Windows mypy and Linux-targeted mypy passed.

A separate invocation using the pre-existing default pytest temporary root failed at setup with `PermissionError: [WinError 5] Access is denied` for `C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos`; fresh temporary roots work.

§4: The viewer now has a resizable left tabbed sidebar, a right tabbed sidebar and a resizable bottom source panel. Explorer root files, disclosure rows, keyboard navigation and selection synchronization were checked in the browser. At 1280 × 720 the measured document width was 1280; the sidebar, map and right panel shared boundaries at x=350 and x=1020, while the map and source panel shared y=500. The cancelled-run and unmapped-coverage wording was visible. The `/` search shortcut opens Map key and focuses search. The AI chip expands to show its choice when space allows, with the full text in a tooltip.

§5 final gates:

- `uv run pytest`: `397 passed in 393.52s (0:06:33)`
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `138 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 134 source files`
- `uv run mypy --platform linux src tests`: `Success: no issues found in 134 source files`
- `git diff --check` and JavaScript syntax checks passed.

§6 Windows manual checks:

- A temporary copy of `tests/fixtures/py_failing` ran three tests: two passed and one failed. Its project choice was two models: real Codex plus a local fake. Diagnose returned `agreed_verified` in 24.11 seconds; model A was `fixed_with_repro`, model B was `empty`. The fake supplied no patch. Verification ran in a copy.
- Attempting to add `C:\Users\xampos` returned HTTP 409: “Your home folder is not a safe project folder. SYNAPSE's configuration or state would be inside the selected folder; choose a different folder or state location.”
- Attempting to add `C:\` returned HTTP 409: “A drive root is not a safe project folder. SYNAPSE's configuration or state would be inside the selected folder; choose a different folder or state location.”
- The owner's registry had no home-folder entry, so nothing was removed. The isolated screenshot server used its own temporary registry and state. Kalhas `git status --short` was identical before and after, including its pre-existing modifications and untracked files.
- Headless Edge screenshots, captured at 1600 × 1000 and visually inspected: [Models](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P9B/models.png>), [project AI panel](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P9B/ai-panel.png>), [Kalhas layout and function](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P9B/layout.png>), and [home-folder refusal](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P9B/picker.png>). The Models and AI screenshots use the isolated Codex-plus-fake configuration.

Files changed:

- Python implementation under `src/encomm_synapse/`: `cli.py`, `diagnosis/consensus.py`, `llm/cli.py`, `llm/client.py`, `llm/config.py`, `llm/discovery.py`, `llm/project_ai.py`, `mcp_server.py`, `proc.py`, `project_safety.py`, `server/diagnosis.py`, and `server/hub.py`.
- Web implementation under `src/encomm_synapse/web/`: `ai.js`, `app.js`, `diagnosis.js`, `explorer.js`, `hub.html`, `hub.js`, `index.html`, `layout.js`, `llm.js`, and `styles.css`.
- Tests: `tests/test_model_page.py`, `tests/test_proc.py`, `tests/test_server_responsiveness.py`, `tests/test_project_ai.py`, `tests/test_project_safety.py`, `tests/test_subscription_cli.py`, and `tests/test_viewer_layout.py`.
- Report and screenshots: `handoffs/P9B/P9B_REPORT.md`, `models.png`, `ai-panel.png`, `layout.png`, and `picker.png` in that directory.
