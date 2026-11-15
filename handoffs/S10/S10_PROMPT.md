# S10 — final: combined suspect ranking, covered-only benchmark sampling

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (updated by the
reviewer: it now records the measured benchmark results), `analysis.py`, `bench.py`,
`mcp_server.py`, `server/app.py`, `web/app.js`.

**Why this slice exists:** the reviewer ran the S09 benchmark on the owner's real repository
(`kalhas/domain_packs/conformance_stockflow`, two seeds, 37 mutants, 30 detected). Ranking by
Ochiai alone put the mutated function in the top 5 for 20/30; ranking by **Ochiai, then proximity
to the failing point** put it in the top 5 for **27/30** (top 1: 12/30 instead of 8/30). The UI and
the MCP server still rank by Ochiai alone. Also, sampling mutants among uncovered code wastes the
benchmark (the S09 manual run had 25/30 uncovered).

**In scope:** the ranking change everywhere suspects are shown, covered-only sampling, tests.
**Out of scope:** anything else.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report).
- No new dependencies. No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S09: mutation benchmark; S10 inputs`.
2. `git status --short` → empty.
3. The reviewer **changed `tests/test_acceptance_s06.py` and `tests/test_acceptance_s07.py` on
   purpose**: the expected suspect order on `py_failing` is now `checked`, `add_all`, `total`
   (the failing point first). Before your work those two files fail only on that order, and
   `uv run pytest tests/test_acceptance_s10.py` fails (no `proximity`, no `include_uncovered`).

## §1 Combined ranking (`analysis.py`)

- `Suspect` gains `proximity: float`.
- `proximity(n)` = the maximum, over the failure paths of the **current failures** (the stored
  failure details used by `/api/tests/failures`), of `1 / (1 + d)`, where `d` is the distance of
  `n` from the end of that path (the failing point has `d = 0`); `0.0` if `n` is on no current
  failure path. Rounded to 6 decimals.
- `suspects()` keeps the same members (Ochiai score `> 0`, non-test, non-file nodes) and sorts by
  `(-score, -proximity, node_id)`.
- Everything that shows suspects uses this order and includes `proximity`: `GET /api/suspects`,
  the `suspicion.updated` payload, MCP `synapse_suspects`, and the UI suspects panel (show
  `on failure path` next to rows with `proximity > 0`).
- The benchmark's `combined_rank` must use exactly the same key (reuse one function, so the
  measured ranking and the shown ranking can never diverge).

## §2 Covered-only sampling (`bench.py`)

- `run_benchmark(..., include_uncovered: bool = False)`. By default, after the baseline, drop the
  sites whose node is not covered by any baseline-passing test **before** sampling, so
  `max_mutants` is spent only on code the tests execute. With `include_uncovered=True` keep the S09
  behaviour.
- CLI flag `--include-uncovered`. The report states which mode was used and how many sites were
  dropped as uncovered.
- README: the benchmark example uses `--scope` and `--tests` of the same area, e.g.
  `--scope kalhas/domain_packs/conformance_stockflow --tests tests/test_conformance_stockflow_domain_pack.py`.

## §3 Tests

- `tests/test_acceptance_s10.py` (supplied) and the updated S06/S07 acceptance files must pass
  unchanged, together with every other acceptance test.
- `tests/test_analysis.py`: a node on two failure paths takes the larger proximity; proximity
  disappears when the failing test passes later; the bench and `suspects()` share the key.

## §4 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §5 Manual check on the real repository (read-only)

Record `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short`, then run

```text
uv run synapse bench "C:\Users\xampos\Desktop\Encomm-Kalhas" --scope kalhas/domain_packs/conformance_stockflow --tests tests/test_conformance_stockflow_domain_pack.py --max-mutants 40 --seed 3
```

Report the summary and the time, then repeat the status command: it must be identical.

## §6 Report

Write `handoffs/S10/S10_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. The manual check (§5).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
