# P8 — proven culprits and learning: delta debugging, fix records, bug memory, model scoreboard, learned ranking, calibrated confidence

You are the single implementer of ONE bounded work package in the SYNAPSE repository. The working
directory is the repository root. P7 (app launch) is done. An independent reviewer re-verifies
everything, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, `live/snapshots.py`,
`triage.py`, `problems.py`, `analysis.py`, `diagnosis/` (especially `work.py`, `verify.py`,
`context.py`), `bench.py`, `bench_diagnosis.py`, `server/`, `web/`, `mcp_server.py`.

**Why.** Two things make SYNAPSE more reliable over time. (1) Proof instead of ranking: when several
recent changes could have broken a test, SYNAPSE can replay them in a copy and find the minimal one
that breaks it. (2) Learning: SYNAPSE sees every fix happen (a red test turns green; the changes in
between are the real fault location), so every fixed problem is a labelled example, for free. From
those examples it can remember similar bugs, score the models, learn how much to trust each signal
in this project, and say honestly how sure it is. **Rule for all learning: a learned behaviour is
used only when it measurably beats the fixed default on this project's own records, and it never
overrides what the tests show.**

Do the sections in order; finish each (tests, green gates) before the next. If you run out of time,
the report says which sections are complete. If two requirements truly conflict, stop and report it.

## Rules

- No git writes. Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`,
  `.gitignore`, `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data under `tests/data/` or `tmp_path`.
- **No new dependencies** (no numpy/scikit-learn: the models here are small; write them in plain
  Python). Fake models and fake tools in tests. The target stays read-only (everything runs in work
  copies). Events append-only. No `skip`, `xfail`, `noqa`, `type: ignore`; LF. Do not stop for
  ambiguity; list choices in the report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `P7: app launch, shortcuts, notifications, first run`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Culprit isolation by delta debugging (`isolate.py`)

- Input: a `regression` problem whose candidate changes (all `node.changed` between the last run
  where its tests passed and `introduced_in`, from P4) touch **more than one hunk**. Build the
  hunks from the snapshot blobs: for each changed file, the diff between its version at the last
  green run and its version at `introduced_in`.
- In a work copy (P3B `work.py`, role `isolate`) synced to the target and then reset to the
  **last-green** versions of those files, run `ddmin` (Zeller) over the hunks: apply a subset, run
  only the problem's failing tests, "fails" = at least one of them fails with the same failure
  (same exception type, or same assertion message prefix when there is no exception); unresolved
  (a different failure, a build error, a timeout) counts as "does not fail" and is recorded.
- Budget: at most 16 test runs (setting), stop early when one hunk remains. Result
  `{proven: bool, hunks: [...], diff, runs, unresolved}`; `proven` only when the minimal set alone
  reproduces the failure and the complement does not.
- Runs automatically for new regression problems when the setting `auto_isolate` is on (default on)
  and nothing else is running; button **Isolate** on the problem card; CLI `synapse isolate
  <path> <problem_id>`; MCP `synapse_isolate`. Event `culprit.isolated`.
- The problem card shows "Proven culprit" with the minimal diff; the diagnosis context puts it
  first; `synapse check` prints it.
- Tests: three unrelated edits of which one breaks the test → exactly that hunk, `proven`; two
  edits that break the test only together → both; a flaky failure → not proven; budget respected.

## §2 Fix records — labels from observed fixes (`learning/records.py`)

- When a problem disappears because its tests pass again (or its static error is gone), write a
  **fix record** in table `fix_records`:
  - problem kind, tests, failure type and message;
  - the **fixed nodes**: nodes changed between the last red run and the first green run (from
    snapshots), with the fix diff (capped at 200 lines);
  - the candidate list **as it was** at the last red run: for each node the features `ochiai`,
    `proximity`, `on_failure_path`, `culprit_rank` (P4, or none), `proven_culprit` (§1),
    `static_error`, `runtime_frame`, `recency_s` (seconds since its last change), `churn` (changes in
    the last 7 days), `callers`, `is_new`;
  - the diagnosis that existed for it, if any (mode, providers/models, root cause, verdict) and two
    outcomes: `diagnosis_hit` (its root cause is among the fixed nodes) and `patch_match` (its
    canonical patch and the real fix change the same lines);
  - `source`: `observed` (real work) or `bench` (from §5 below);
  - excluded: fixes where only test files changed (`test_fix`, recorded but not used for training).
- `GET /api/learning/records`, `synapse learn records [--json]`.
- Tests with the `py_failing` fixture: break, observe red, fix, observe green → one record with the
  right fixed node and features.

## §3 Bug memory in diagnosis

- Retrieve up to 3 past fix records of the same project similar to the current problem: score =
  same failure type (+2), token overlap of messages (Jaccard), overlap of nodes on the failure path
  with the record's fixed nodes and candidate list (+1 per node), same file (+0.5). Minimum score
  setting.
- The diagnosis context gets a section "Similar past problems in this project" with each record's
  message, fixed nodes and fix diff (capped), placed after the proven culprit and before the source.
- Optional **global memory** (user setting, default off): records from all projects in
  `default_config_dir()/memory.db`, used the same way, marked with their project name.
- Tests: the right record is retrieved; the global memory is used only when switched on.

## §4 Model scoreboard

- From fix records with a diagnosis: per provider/model and per role: diagnoses, root-cause hit
  rate, verified-fix rate, patch-match rate, mean model calls, tokens and seconds.
- LLM settings page: the scoreboard table, and when there are at least 10 scored diagnoses a
  suggestion ("Best root-cause hit rate: X; suggested roles: a = X, b = Y (different family),
  arbiter = Z"). Suggestions are never applied automatically.
- `synapse learn models [--json]`. Tests with synthetic records.

## §5 Learned ranking per project, gated by measurement

- Model: logistic regression over the §2 features (standardised), trained per project on records
  (positives = fixed nodes in the candidate list; negatives = the other candidates), L2-regularised,
  plain-Python gradient descent, deterministic seed.
- **Gate**: evaluate with leave-one-record-out top-1 and top-5 of the true fixed node, against the
  current fixed key `(-score, -proximity, node_id)` on the same records. The learned ranking is
  **adopted only if** there are at least 20 usable records **and** its top-5 is not lower and its
  top-1 is higher than the default. Otherwise the default stays. The decision, the numbers and the
  weights are stored and shown.
- When adopted, suspects are ordered by the learned score; a proven culprit (§1) always comes first;
  each suspect row shows "why" (the top three weighted features). The UI shows "Ranking: default"
  or "Ranking: learned (top-1 45% → 58% on 31 fixes)".
- **Training data from the benchmark**: `synapse bench --learn` writes a fix record (`source:
  bench`) for every detected mutant (fixed node = the mutated node, candidates and features as the
  bench saw them), so a project can be trained from mutants before it has real history. Records from
  the bench and observed records are reported separately, and the gate is evaluated on observed
  records when there are at least 20 of them, otherwise on all.
- `synapse learn status|retrain|reset [--json]`. Retraining runs after every new record (cheap).
- Tests: synthetic records where one feature is decisive → adopted with that weight largest; noise
  → not adopted; `reset` restores the default; the proven culprit stays first.

## §6 Calibrated confidence and honest "not sure"

- From the records, calibrate the probability that the **top** suspect is a fixed node, as a
  function of the margin between the first and the second suspect's score (5 bins, monotone,
  Laplace-smoothed). With fewer than 15 records: "uncalibrated".
- UI: the suspects panel shows "Top suspect: 72% likely (from 40 past fixes)" or "uncalibrated";
  below the threshold (setting, default 0.35) it shows "No confident suspect — look at these 5"
  and does not single one out on the map. MCP `synapse_suspects` returns `confidence` and
  `calibrated`.
- Tests for binning, smoothing, threshold behaviour.

## §7 Dataset export (opt-in)

- `synapse learn export --out <dir> --tier features|full`:
  - `features`: JSON Lines with the record's features, outcomes, failure type, language, counts;
    node ids, paths and messages replaced by salted hashes (salt per export, not stored); no source,
    no diffs;
  - `full`: everything including diffs and messages, only with `--i-own-this-code`.
  - A `SCHEMA.md` written next to the data describing every field, and a `manifest.json` with
    counts, tier, SYNAPSE version and date.
- Tests: no path, message or source text appears in a `features` export; `full` refuses without the
  flag.

## §8 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §9 Manual check

1. On a temporary copy of `tests/fixtures/py_failing` with the server running: make three edits in
   one go of which one breaks `test_total`; show the isolated proven hunk and the number of runs.
   Then fix it and show the resulting fix record.
2. On Encomm-Kalhas (read-only; `git status --short` before and after identical):
   `synapse bench --learn --scope kalhas/domain_packs/conformance_stockflow --tests
   tests/test_conformance_stockflow_domain_pack.py --max-mutants 40 --seed 3`, then
   `synapse learn status --json`: number of records, default vs learned top-1/top-5, adopted or not,
   the weights.

## §10 Report

Write `handoffs/P8/P8_REPORT.md` and print the same text: status per section, preflight, files, the
last line of each gate, the manual check, choices, what did not work.
