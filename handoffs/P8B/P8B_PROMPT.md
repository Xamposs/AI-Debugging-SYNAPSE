# P8B — finish P8: fix records, bug memory, model scoreboard, learned ranking, calibration, export

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`,
`handoffs/P8/P8_PROMPT.md` (**the specification**), `handoffs/P8/P8_REPORT.md` (what exists).

## Reviewer decision on P8 §1

§1 (culprit isolation) is **accepted as delivered**: pytest-only replay, scheduling from
server-managed runs, and rejection when no common green run or snapshots exist are acceptable
limits for now. Do not continue §1 except to fix a defect you find.

**Important about stopping.** In P8 the whole package stopped because §1 had limitations. That is
not what "finish each section before the next" means. A section is finished when its specified
behaviour works, is tested, and the gates are green; **limitations you cannot remove in reasonable
time are written in the report and you continue with the next section.** Stop the package only for a
true conflict between requirements or an unsafe action.

## Rules

As in P8 (no git writes; the do-not-edit list; no new dependencies, no numpy; fake models and tools
in tests; target read-only; events append-only; no `skip`, `xfail`, `noqa`, `type: ignore`; LF).

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P9B: subscriptions, per-project models, layout, project picking` (P9 and P9B ran before P8B; read `handoffs/P9/P9_REPORT.md` and `handoffs/P9B/P9B_REPORT.md` too and keep its rules: no blocking work on the event loop, every subprocess through `proc.py`).
2. `git status --short` → empty.
3. `uv run pytest` passes.

## Work

Implement **P8 §2, §3, §4, §5, §6, §7** exactly as specified in `handoffs/P8/P8_PROMPT.md`, in that
order, each with its tests and green gates before the next. Then the P8 §8 gates and **P8 §9 manual
check** (both parts: the `py_failing` copy with isolation and a fix record, and
`synapse bench --learn` on Encomm-Kalhas, read-only, with `git status --short` identical before and
after, followed by `synapse learn status --json`).

Two clarifications:

- **§2 trigger.** Fix records are written wherever a problem leaves the current problem set because
  its tests passed or its static error disappeared: server-managed runs, `synapse check`, and the
  CLI/MCP run paths alike (one function, called from all of them).
- **§5 bench records.** `bench --learn` must not need an LLM; it only records candidates and
  features as the benchmark already computes them.

## Report

Write `handoffs/P8B/P8B_REPORT.md` and print the same text: status per section (P8 §2–§7, §8, §9),
preflight, files, the last line of each gate, the manual check with the learn status JSON, choices,
limitations, what did not work.
