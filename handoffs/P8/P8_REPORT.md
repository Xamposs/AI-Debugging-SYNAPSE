# P8 report

P8 is incomplete. The preflight and the checks below passed, but §1 still has material gaps. In accordance with the requested section order, §§2–7 and the manual check were not started.

## Status by section

- §0 Preflight: passed. The latest commit subject was `P7: app launch, shortcuts, notifications, first run`; `git status --short` was empty. The baseline test suite passed with a fresh temporary root: `335 passed in 334.08s (0:05:34)`.
- §1 Culprit isolation: partially implemented. Snapshot-bounded hunk replay, bounded delta debugging, repeated failure and complement checks, an append-only `culprit.isolated` event, and proven-diff presentation are present. The CLI, server endpoint, problem-card button, MCP tool, diagnosis context, and `synapse check` formatting are wired. Focused tests cover three changes with one culprit, interacting changes, simulated flaky and unresolved outcomes, the run budget, hunk creation/deletion, proof invalidation, and secret redaction. An end-to-end Python test verifies that replay leaves the changed target source file unchanged.
- §1 remaining: replay currently accepts only exact pytest selections and rejects other adapters. Automatic scheduling is attached to server-managed test runs, not every CLI or MCP test-run path, and it is not fully coordinated with independently running diagnosis work. A regression without a common recorded green run or reconstructible snapshots is rejected. These limitations mean §1 is not complete.
- §2 Fix records: not started.
- §3 Bug memory: not started.
- §4 Model scoreboard: not started.
- §5 Learned ranking and benchmark training: not started.
- §6 Calibrated confidence: not started.
- §7 Dataset export: not started.
- §8 Gates: run on the partial implementation and passed, as shown below. Passing gates do not mean P8 is complete.
- §9 Manual check: not run. The requested fix-record and benchmark-learning commands depend on unimplemented earlier sections; Encomm-Kalhas was not modified or benchmarked.
- §10 Report: written here. No git writes were made.

## Files changed

- Added `src/encomm_synapse/isolate.py`, `src/encomm_synapse/server/isolation.py`, and `tests/test_isolate.py`.
- Modified `src/encomm_synapse/cli.py`, `src/encomm_synapse/diagnosis/context.py`, `src/encomm_synapse/mcp_server.py`, `src/encomm_synapse/problems.py`, `src/encomm_synapse/server/app.py`, and `src/encomm_synapse/web/app.js`.
- Added this report, `handoffs/P8/P8_REPORT.md`.

## Verification

```text
uv run pytest                 344 passed in 355.47s (0:05:55)
uv run ruff check .           All checks passed!
uv run ruff format --check .  119 files already formatted
uv run mypy src tests         Success: no issues found in 115 source files
```

Pytest used a fresh `PYTEST_DEBUG_TEMPROOT` outside the repository because the default Windows pytest temporary root had previously returned access denied. `git diff --check` passed, and the changed text files were checked for LF line endings. One earlier full run had `1 failed, 343 passed` because an empty proven-culprit heading changed the existing diagnosis-context prefix; that was fixed, the affected tests passed, and the full suite was rerun successfully.

## Choices and what did not work

- Unavailable snapshots, differing failures, incomplete selections, and changes during replay do not produce a proven result. Test execution is restricted to pytest until other adapters can guarantee the requested exact selection.
- Proof is invalidated by later observed code changes, a changed failure, or a newer unproven isolation attempt. A repeat of the same failure without a code change retains the proof.
- The configured model secrets are used to scan work copies and redact diffs and hunk paths, including when the hub uses a non-default configuration directory.
- The work stopped with §1 incomplete; no fix records, learned model, confidence calibration, export, or P8 manual results are claimed.
