# S09 — benchmark: seeded bugs, measured localization

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (roadmap S07 = this
benchmark) and the code it reuses (`runner/run.py`, `analysis.py`, `store.py`, `graph/indexer.py`).

**Goal of this slice:** answer with numbers how good SYNAPSE is at finding bugs. `synapse bench`
plants small bugs (mutations) one at a time into a **temporary copy** of a project, runs only the
tests that cover the mutated function, and records where SYNAPSE ranks the mutated function.

**In scope:** `src/encomm_synapse/bench.py`, a small `TestRunner` extension, the `synapse bench`
command, reports, README section, tests.

**Out of scope, do not start:** UI for the benchmark, languages other than Python, new
localization techniques.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report).
- No new dependencies. No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **The target is never modified.** Mutations happen only in the copy under the state directory;
  the acceptance test checks the target with a snapshot.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S08: import-aware Python resolution; S09 inputs`.
2. `git status --short` → empty.
3. `uv run pytest tests/test_acceptance_s09.py` fails only with
   `ModuleNotFoundError: No module named 'encomm_synapse.bench'`.

## §1 `TestRunner` extension

`TestRunner(root, state_dir, extra_pythonpath: Sequence[Path] = ())`: the given directories are
put at the **front** of `PYTHONPATH` (before the tracing plugin directory and any existing value).
This is required because a project installed in **editable** mode (the owner's real repository
is) would otherwise import its original sources instead of the mutated copy, and every mutant
would wrongly "survive".

## §2 `run_benchmark` (`src/encomm_synapse/bench.py`)

```python
def run_benchmark(
    root: Path,
    state_dir: Path,
    *,
    max_mutants: int | None = None,
    seed: int = 0,
    scope: str | None = None,          # POSIX path prefix of files to mutate
    test_paths: Sequence[str] = (),    # limits the baseline run (pytest paths/node ids)
) -> BenchReport: ...
```

`BenchReport`: `bench_id`, `report_dir: Path`, `baseline_totals`, `mutants: list[MutantResult]`,
`summary: dict[str, int]`. `MutantResult`: `id`, `path`, `node_id`, `line`, `operator`,
`original`, `mutated`, `status` (`detected | survived | uncovered | error`), `ochiai_rank`,
`combined_rank` (`int | None`), `path_hit: bool`, `tests_run: list[str]`, `duration_ms`.

Steps (the reviewer ran exactly these on `tests/fixtures/py_bench/`; the acceptance test pins the
result):

1. **Copy.** `bench_id` = short random hex; `report_dir = state_dir / "bench" / bench_id`. Copy
   the target to `report_dir / "repo"`, skipping the indexer's `SKIP_DIRS`. Bench state lives in
   `report_dir / "state"`. Use `extra_pythonpath=[copy, copy / "src" if it exists]` for every run.
2. **Baseline.** Index the copy, then one full traced run with `trigger="bench-baseline"`
   (`test_paths` appended to the pytest command when given). If the run produced no coverage rows,
   stop with an error explaining that the tests did not execute the copied sources. Tests that
   failed in the baseline are never used for detection. Keep the baseline `test_status` rows.
3. **Sites.** For each non-test `.py` file in the copy (inside `scope` if given; files under a
   `tests`/`test` directory or named `test_*.py`/`*_test.py` are excluded), parse with `ast` and
   collect every node with `lineno == end_lineno` (single line) matching one operator:
   - `compare`: an `ast.Compare` with exactly one operator in
     `Lt↔GtE, LtE↔Gt, Eq↔NotEq, Is↔IsNot, In↔NotIn` (each maps to its opposite);
   - `arithmetic`: an `ast.BinOp` with `Add` ↔ `Sub`;
   - `boolean`: an `ast.BoolOp` with `And` ↔ `Or`;
   - `constant`: an `ast.Constant` whose type is exactly `int` (not `bool`): `n → n + 1`.
   `original = ast.get_source_segment(source, node)`; `mutated = ast.unparse(<copy of the node
   with the change>)`. The site belongs to the innermost `function`/`method` graph node whose line
   range contains the line; sites outside any function are skipped. Mutant id:
   `"<path>:<lineno>:<col_offset>:<operator>"`. Sort sites by `(path, lineno, col_offset,
   operator)`. If `max_mutants` is set and smaller, take `random.Random(seed).sample(sites,
   max_mutants)` and sort again.
4. **Each mutant.** Replace the bytes from `col_offset` to `end_col_offset` on that line (they are
   UTF-8 byte offsets) with `mutated`; the tests to run are the baseline-passing tests that cover
   the node (`test_coverage`); none → `uncovered` (no run). Otherwise run them traced with
   `trigger="bench"`. **Always** restore the original bytes in a `finally`, and restore the
   baseline `test_status` rows before the next mutant. No failed/errored test → `survived`;
   otherwise `detected`, with:
   - `ochiai_rank`: over the `suspects` ranking (non-test, non-file nodes), **pessimistic**:
     `1 + (number of other nodes whose score is >= the target's)`; `None` if the target scores 0;
   - `combined_rank`: the same pessimistic rank with the key `(score, proximity)`, where
     `proximity(n) = max over this run's failure paths of 1 / (1 + distance of n from the end of
     the path)` and 0 if `n` is on no path; `None` if both are 0;
   - `path_hit`: the target appears in a failure path of this run.
   An unexpected exception for one mutant → status `error` with the message in the report; carry
   on with the next one.
5. **Summary**: `mutants, detected, survived, uncovered, errors, ochiai_top1, ochiai_top3,
   ochiai_top5, combined_top1, combined_top3, combined_top5` (counts over detected mutants).
6. **Reports**: `report.json` (summary, baseline totals and every mutant) and `report.md` (a
   readable table plus the summary as percentages) in `report_dir`. Delete `report_dir / "repo"`
   at the end (keep `state` and the reports).

## §3 CLI and README

- `synapse bench PATH [--scope PREFIX] [--tests PATH ...] [--max-mutants N] [--seed S]
  [--state-dir DIR]` prints the summary (one line per metric, with percentages of detected) and
  the report path.
- README section **Benchmark**: what it measures, how to read top-1/top-5, and an example limited
  to one area and one test file for large projects.

## §4 Tests

- `tests/test_acceptance_s09.py` (supplied) must pass unchanged; it runs about 16 short pytest
  sessions on `tests/fixtures/py_bench/`.
- `tests/test_bench.py`: an editable-style install is simulated by putting the **original**
  fixture on `PYTHONPATH` in the environment and checking that the bench still detects the
  `tax` constant mutant (the copy must win); a mutant whose run raises is recorded as `error` and
  the source is restored; `uncovered` when no test covers the function; baseline-failing tests
  are never selected.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check on the real repository (read-only)

1. Record `git -C "C:\Users\xampos\Desktop\Encomm-Kalhas" status --short`.
2. Run `uv run synapse bench "C:\Users\xampos\Desktop\Encomm-Kalhas" --scope kalhas/api
   --tests tests/test_colony_ui.py --max-mutants 30 --seed 1`. Report the summary, the total
   time, and the three worst-ranked detected mutants (id, original → mutated, ranks).
3. Repeat step 1: the output must be identical.

## §7 Report

Write `handoffs/S09/S09_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. The manual check (§6).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
