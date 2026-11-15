# S09 report

STATUS: COMPLETE

## Preflight

- `git log -1 --format=%s`: `S08: import-aware Python resolution; S09 inputs`.
- `git status --short`: empty.
- `uv run pytest tests/test_acceptance_s09.py` failed during collection with the expected
  `ModuleNotFoundError: No module named 'encomm_synapse.bench'`.
- After implementation, the unchanged S09 acceptance tests passed: `2 passed in 31.38s`.

## Files created or changed

- `README.md`
- `src/encomm_synapse/bench.py` (new)
- `src/encomm_synapse/cli.py`
- `src/encomm_synapse/runner/run.py`
- `src/encomm_synapse/store.py`
- `tests/test_bench.py` (new)
- `handoffs/S09/S09_REPORT.md` (this report)

## Gates

Last line of each final command. For pytest, `TEMP` and `TMP` pointed to the writable
`C:\Users\xampos\synapse-s07-temp`; the default pytest temporary directory had previously
been inaccessible on this machine.

```text
uv run pytest: 128 passed in 85.21s (0:01:25)
uv run ruff check .: All checks passed!
uv run ruff format --check .: 57 files already formatted
uv run mypy src tests: Success: no issues found in 54 source files
```

## Manual check: Encomm-Kalhas

Ran:

```text
uv run synapse bench "C:\Users\xampos\Desktop\Encomm-Kalhas" --scope kalhas/api --tests tests/test_colony_ui.py --max-mutants 30 --seed 1
```

Elapsed wall time was 48.0748601 seconds. The baseline had 30 tests, all passing. The
benchmark returned:

```text
mutants: 30
detected: 1 (3.3% of mutants)
survived: 4 (13.3% of mutants)
uncovered: 25 (83.3% of mutants)
errors: 0 (0.0% of mutants)
ochiai_top1: 0 (0.0% of detected)
ochiai_top3: 0 (0.0% of detected)
ochiai_top5: 0 (0.0% of detected)
combined_top1: 0 (0.0% of detected)
combined_top3: 0 (0.0% of detected)
combined_top5: 0 (0.0% of detected)
```

There was only one detected mutant, so three worst-ranked detected mutants do not exist:

```text
kalhas/api/routes.py:1324:95:constant | 1 -> 2 | Ochiai rank 6 | combined rank 6 | path_hit false
```

The JSON and Markdown reports are in
`C:\Users\xampos\AppData\Local\synapse\718ad7ddcda619f7\bench\02898cc2d52b4f85`;
the temporary `repo` directory was removed. The target's `git status --short` output was
identical immediately before and after the benchmark:

```text
 M kalhas/colony_ui/app.js
 M kalhas/colony_ui/index.html
 M kalhas/colony_ui/styles.css
 M tests/test_colony_ui.py
?? "Claude outputs/"
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-2026-11-12.md
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-new.md
?? docs/reviews/
?? handoffs/
?? output/
```

## Choices and limitations

- Baseline coverage and full status rows are snapshotted and restored after each mutant,
  keeping selections and later mutants independent. Event rows remain append-only.
- The existing runner groups parametrized cases under a graph test ID. If any baseline case
  in a group did not pass, the entire group is excluded from mutant runs; this avoids rerunning
  a known failure but may mark a site uncovered despite a passing sibling case.
- Symlinks are omitted from the disposable copy, and state directories inside the target are
  rejected. Invalid or nonrelative test paths are rejected rather than running outside the copy.
- Outcome percentages use all mutants; top-k percentages use detected mutants, with `n/a`
  when there are none. Mutant errors include their exception messages in both reports.
- Python files that cannot be parsed are omitted from mutation sites. The benchmark requires
  tracing and baseline coverage of copied sources.

## What did not work

The requested real-project run detected only one mutant, so a list of three worst-ranked
detected mutants could not be produced. The remaining 29 were either survived or uncovered,
as reported above. All required gates passed.
