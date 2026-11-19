# P9E report

Implemented directly by the reviewer (Claude) on a byte-identical copy of the repository at
`P9D: test results, baselines, labels, subscriptions` (the SHA-256 of every tracked source, test and
lock file was compared with the owner's machine before starting). No git writes on the owner's
machine; the owner commits.

## Status by section

- **§1 Large suites — done.** User-started runs (`manual`, `full`, `map`, `affected`, `failed`)
  have **no time limit by default**; `tests.json` gains `manual_limit_s` (Never · 10 · 30 · 60 ·
  120 min, selectable in the Run tests menu). Runs SYNAPSE starts itself (auto-run, agent check,
  verification, isolation) keep `timeout_s` (20 min). Old `tests.json` files mean "Never" for user
  runs. A heartbeat refreshes the run lock every 30 s, so an unlimited run is never treated as
  stale. When a limit stops a run, the results already received are kept (pytest streams them;
  other adapters parse whatever report exists), the run finishes with `stopped: "time_limit"` and
  `limit_s`, the banner says "Stopped after 20 min (time limit) — 1 412 tests ran, 0 failed" with
  **Run again without limit**, and the header says "Last run: stopped after …". "Could not run" is
  shown only when no test ran. A run stopped by its limit or by Cancel no longer creates an
  "environment" problem.
- **§2 Problems on real state — done (reasoned fix + reproduction).** Root cause class: a baseline
  stored only as a run number. If a later checker run dropped the findings once (a broken or partial
  mypy run) and the next run reported them again, they counted as "new" after the baseline and became
  problems — 41 on Encomm-Kalhas. Baselines now record the **findings themselves**
  (`checks.baseline` payload `findings: {checker: [[path, code, message], …]}`), and a baseline
  written by an older SYNAPSE without findings is taken again from the latest completed run on first
  read. A finding is baseline when it is in the baseline set and has not disappeared and come back
  since. A new test reproduces the legacy state (fails on the P9D code, passes now). The status
  badge is green only with 0 problems, amber with problems but no failing tests, red with failing
  tests. Not verified on the owner's real state directory: the reviewer has no access to
  `%LOCALAPPDATA%\synapse`; the owner checks it after restarting the app.
- **§3 Live feed — done.** New `GET /api/feed?after=&limit=` (reads only the feed's event types,
  newest first, max 500): test runs (passed / failed / stopped / cancelled / could not run), checks
  (new and fixed per checker, unfinished checkers), baselines, diagnoses, runtime errors, culprit
  isolation, and code changes with their diff link. The panel loads the last 200 on open, refreshes
  on new events, and explains itself when empty.
- **§4 Current models — done.** Codex models come from `codex debug models` (live catalog) with
  `--bundled` only as fallback. Each connected account has **Refresh models** and **Check for
  updates** (`npm view` only on that button press). An update is installed through the confirmed
  npm flow only for CLIs SYNAPSE installed itself (SYNAPSE prefix); for others (Codex here lives in
  `…\Programs\OpenAI\Codex`) the vendor's update instruction is shown. Picker labels show only the
  model id inside an account group.
- **§5 Polish — done.** Diagnosis whose root cause is a test file and has no patch: "The model
  thinks the test itself is wrong (…). SYNAPSE never changes tests — check the test.", and its
  reproduction test (which only calls the wrong test) is dropped. Tests tab rows: name in bold, file
  small, duration, relative time, coloured icon. Gemini: when the CLI reports that personal Google
  accounts are no longer supported, SYNAPSE remembers it as a flag file (no CLI output stored) and
  the row says so with a **Use a Gemini API key** button. Also: `ini`, `properties`,
  `requirements`, `bibtex`, `rst` are data files (no grammar warning); feed notices wrap.

## Gates (Linux container)

- `uv run pytest`: `450 passed in 170.63s`
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `146 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 142 source files`
- `uv run mypy --platform win32 src tests`: `Success: no issues found in 142 source files`
- `node --check` on every file in `src/encomm_synapse/web/`.

## UI check (headless Chromium, temporary project with a fast, a failing and a 60 s test)

Run limit set to 6 s through the API, Full suite started from the menu: the banner read "Stopped
after 6 s (time limit) — 2 tests ran, 1 failed" with Run again without limit; the header "Last run:
stopped after 2 tests, 1 failed"; the Tests tab listed `test_broken` (red ✕) and `test_fast` (green)
with file, duration and age; the Live feed showed the stopped run; no page errors.

## Owner's checks on Windows (not done by the reviewer)

1. Restart the app; open Encomm-Kalhas: problems from static checks must be 0 and the badge not
   green-with-problems; the Checks tab shows the 41 mypy findings as baseline.
2. Run tests → Full suite on Kalhas with "Stop a run after: Never": it must finish (it takes longer
   than 20 minutes).
3. Live feed shows the history. Models → Codex → Refresh models / Check for updates.

## Files

`checks/runner.py`, `diagnosis/consensus.py`, `doctor.py`, `feed.py` (new), `graph/indexer.py`,
`llm/cli.py`, `llm/install.py`, `runner/adapters.py`, `runner/multirun.py`, `runner/run.py`,
`server/app.py`, `server/hub.py`, `server/tests.py`, `triage.py`, `web/ai.js`, `web/app.js`,
`web/diagnosis.js`, `web/explorer.js`, `web/index.html`, `web/llm.js`, `web/styles.css`; tests
`test_checks.py`, `test_current_models.py` (new), `test_diagnosis.py`, `test_feed.py` (new),
`test_run_limits.py` (new), `test_runner.py` (the old timeout test now uses an automatic run).

## Follow-up (same day): Codex lists only old models

The owner's picker showed exactly the catalog bundled in codex-cli 0.154.0 (checked against
`rust-v0.154.0/codex-rs/models-manager/models.json`), and Refresh did not change it. Codex asks its
server for the models **its own version** supports (`list_models(client_version)` in
`codex-rs/models-manager`), and newer models carry a `minimal_client_version` (gpt-6.2-* need
0.166). An old CLI therefore never lists the new models; no listing trick in SYNAPSE can fix that.
The installed copy lives in `…\Programs\OpenAI\Codex` (outside SYNAPSE).

- **Refresh models** now also checks the CLI version and says "Update available (0.154.0 → 0.170.0).
  Newer models need the newer version." with an **Install Codex CLI 0.170.0** button.
- For a CLI installed elsewhere SYNAPSE never touches that copy: the button installs SYNAPSE's own
  copy into its prefix (`npm install -g @openai/codex --prefix %LOCALAPPDATA%\synapse\npm`, the
  same confirmed flow and allowlist), and SYNAPSE then **prefers its own copy** over one on PATH.
  The Codex sign-in lives in `~/.codex` and is shared, so the account stays connected. After the
  install SYNAPSE re-lists the models by itself.
- The picker shows only models Codex itself offers (`visibility: "list"`), in Codex's priority
  order; internal entries (`gpt-daybreak-*`, `codex-auto-review`, hidden `gpt-5.4*`) are no longer
  added. Account models are kept in the CLI's order; models the CLI no longer lists stay (a role or
  project may use them) and move to the end.
- Tests: catalog filtering and order, SYNAPSE copy preferred over PATH, account order with a stale
  model still used by role A, Refresh returns the version, update command for an outside copy.
- Gates: `453 passed`, ruff clean, `146 files already formatted`, mypy linux and win32 clean.
  Headless check of the Models page with a fake 0.154 CLI: the message and the button appear, no
  page errors.
