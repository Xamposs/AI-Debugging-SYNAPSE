# P3B — finish P3: hunk search, fast verification, measured protocol, doctor

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. An independent reviewer re-verifies everything, so report facts,
not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`,
`handoffs/P3/P3_PROMPT.md` (the specification) and `handoffs/P3/P3_REPORT.md` (what was done).
**This package is exactly the unfinished part of P3.** Where this prompt says "as P3 §N", the text of
P3 §N is the requirement. Do the sections in the order below and finish each one, with its tests and
green gates, before starting the next; if you run out of time, the report says which sections are
complete.

## Rules

As in P3 (no git writes; do-not-edit list; no new dependencies; fake models only; no `skip`,
`xfail`, `noqa`, `type: ignore`; LF; do not stop for ambiguity; list choices in the report).

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P3 part 1: edits, tolerant patches, settings, doctor`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Hunk search (finish P3 §1)

The reviewer's check of P3: an LF patch on a CRLF file now applies (strategy
`recount-ignore-whitespace-C1`) and the canonical CRLF diff applies to the target. But this diff,
typical of real models, is still `does_not_apply` (no trailing context, so `git apply` anchors the
hunk to the end of file; GNU `patch` applies it with fuzz 1):

```diff
--- a/calc/api.py
+++ b/calc/api.py
@@ -4,2 +4,2 @@
 def total(values: list[int]) -> int:
-    return add_all(values)
+    return add_all([abs(v) for v in values])
```

Add strategy 5, `hunk-search`, after the Git strategies: parse each hunk into
`old` = context + removed lines and `new` = context + added lines, and apply it as an exact edit:
the unique occurrence of `old` in the file (line endings normalised); if not found, the same with
trailing whitespace ignored per line; if not unique, extend nothing and fail. Line numbers in the
header are only a tie-breaker when two occurrences exist (take the one nearest the header line). The
file's own line endings are kept. Also accept: diffs inside a fenced block (```diff), headers without
`a/` `b/` prefixes, and `diff --git` headers whose index lines are missing. Tests: the diff above on
`py_failing` (LF and CRLF target), a hunk whose header line number is wrong by 10, a hunk matching
twice (nearest wins), a hunk matching nowhere (`does_not_apply`), and the canonical output passing
`git apply --check` in every success case.

## §2 Fast verification (as P3 §2)

Persistent per-role work copies under `state_dir/work/<role>` with incremental sync and restore,
the work state from a SQLite backup of the target state with only touched files re-indexed, the
cached secret scan, and `copy_ms`, `index_ms`, `tests_ms` in every answer record. Tests exactly as
P3 §2 and §8 list. Make the consensus timing test that flaked in P3 deterministic (inject the clock
or the deadline instead of a 30 ms real timeout).

## §3 Measured protocol (as P3 §4)

`synapse bench --diagnose` with `--diagnose-mode consensus|single|compare`, the spending guard,
JSON and Markdown reports with the rates and the compare lists. `run_benchmark` accepts an optional
callback `before_diagnosis(mutant_record)` so tests and the manual check can script fake models from
the known mutation (the fake model answers an `edits` fix that restores the original source).

## §4 Doctor (finish P3 §7)

- Agent-specific MCP registration for this target, printed ready to paste:
  Codex: the `~/.codex/config.toml` block `[mcp_servers.synapse]` with `command` and `args`;
  Claude Code: `claude mcp add synapse -- synapse mcp "<path>"`;
  OpenCode: the `opencode.json` `"mcp"` block (`"type": "local"`, `"command": [...]`).
- `--online` sends one tiny request per configured provider and prints ok + latency or the redacted
  error. Keys are never printed. Tests for both.
- Grammars: report only languages of **code** files in the target as missing errors; data and
  markup languages (`json`, `yaml`, `toml`, `csv`, `markdown`, `vimdoc`, `diff`) are informational
  and do not make the exit code 1.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check

1. `uv run synapse doctor "C:\Users\xampos\Desktop\Encomm-Kalhas"`.
2. On the real repository (read-only; `git status --short` before and after must be identical):
   `bench --diagnose` with fake models scripted through `before_diagnosis`, `--scope
   kalhas/domain_packs/conformance_stockflow --tests
   tests/test_conformance_stockflow_domain_pack.py --max-mutants 5 --seed 3`; report the rates and
   `copy_ms`, `index_ms`, `tests_ms` of the first and of later verifications.
3. If a real model is configured, `--max-mutants 3 --diagnose-mode compare`; otherwise say so.

## §7 Report

Write `handoffs/P3B/P3B_REPORT.md` and print the same text: status per section, preflight, files,
the last line of each gate, the manual check, choices, what did not work.
