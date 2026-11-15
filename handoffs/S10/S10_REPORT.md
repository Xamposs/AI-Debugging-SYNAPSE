# S10 report

STATUS: COMPLETE

## Preflight

- `git log -1 --format=%s`: `S09: mutation benchmark; S10 inputs`.
- `git status --short`: empty.
- With `TEMP` and `TMP` set to `C:\Users\xampos\synapse-s07-temp`, the combined preflight
  run of `tests/test_acceptance_s06.py`, `tests/test_acceptance_s07.py`, and
  `tests/test_acceptance_s10.py` returned `5 failed, 4 passed in 23.93s`. The S06/S07
  failures were the expected suspect-order differences; S10 failed on the missing
  proximity field and on uncovered sites remaining in the default benchmark sample.
- The unchanged S06, S07 and S10 acceptance tests passed after implementation, as part of
  the targeted run and the final full suite.

## Files created or changed

- `README.md`
- `src/encomm_synapse/analysis.py`
- `src/encomm_synapse/bench.py`
- `src/encomm_synapse/cli.py`
- `src/encomm_synapse/mcp_server.py`
- `src/encomm_synapse/runner/run.py`
- `src/encomm_synapse/server/app.py`
- `src/encomm_synapse/web/app.js`
- `tests/test_analysis.py`
- `tests/test_bench.py`
- `tests/test_mcp.py`
- `handoffs/S10/S10_REPORT.md` (this report)

## Gates

Last line of each final command. Pytest used the writable `TEMP` and `TMP` above because
the default pytest temporary directory had previously been inaccessible on this machine.

```text
uv run pytest: 132 passed in 113.79s (0:01:53)
uv run ruff check .: All checks passed!
uv run ruff format --check .: 58 files already formatted
uv run mypy src tests: Success: no issues found in 55 source files
```

## Manual check: Encomm-Kalhas

Ran:

```text
uv run synapse bench "C:\Users\xampos\Desktop\Encomm-Kalhas" --scope kalhas/domain_packs/conformance_stockflow --tests tests/test_conformance_stockflow_domain_pack.py --max-mutants 40 --seed 3
```

The elapsed wall time was 441.2014397 seconds. The baseline had 97 tests, all passing.
The benchmark returned:

```text
mutants: 40
detected: 35 (87.5% of mutants)
survived: 5 (12.5% of mutants)
uncovered: 0 (0.0% of mutants)
errors: 0 (0.0% of mutants)
ochiai_top1: 13 (37.1% of detected)
ochiai_top3: 22 (62.9% of detected)
ochiai_top5: 23 (65.7% of detected)
combined_top1: 17 (48.6% of detected)
combined_top3: 24 (68.6% of detected)
combined_top5: 32 (91.4% of detected)
sampling: covered only
uncovered sites dropped: 0
```

The JSON and Markdown benchmark reports are in
`C:\Users\xampos\AppData\Local\synapse\718ad7ddcda619f7\bench\0270e4490dcb4aef`.
The temporary repository copy was removed. The target's `git status --short` output was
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

- The benchmark and displayed suspects share the same `(score, proximity)` key, with
  six-decimal proximity. Benchmark ranks remain pessimistic for ties; the displayed list
  uses node ID to order otherwise equal entries.
- Benchmark proximity uses all current failure details, matching the displayed ranking;
  `path_hit` continues to describe the current mutant run's failure paths.
- The dropped-site count is measured before random sampling. With
  `--include-uncovered`, no sites are dropped and the reported count is zero.
- The existing benchmark behavior for a node with zero Ochiai score but positive path
  proximity is retained; the displayed suspects list still includes only positive scores.
- The UI refreshes suspects after graph indexing and requests current suspects when replaying
  an older event without a proximity field. No interactive browser inspection was performed.

## What did not work

The expected preflight failures occurred before implementation. All final gates and the
manual benchmark passed; the manual check's scope had no uncovered sites to drop before
sampling, while the automated tests exercised both covered-only and include-uncovered modes.
