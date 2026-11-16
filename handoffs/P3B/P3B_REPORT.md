# P3B report

Report file: [P3B_REPORT.md](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P3B/P3B_REPORT.md>).

## Status by section

- **§0 Preflight:** complete.
- **§1 Hunk search:** complete. Fenced and unprefixed diffs, unique and nearest matches, trailing whitespace, insertion-only hunks, line endings, and canonical patch checks are covered.
- **§2 Fast verification:** complete. Role copies persist; verification uses a fresh SQLite backup and re-indexes touched files. Prior work-state event logs are retained, selected tests must actually run, and skipped tests cannot yield a fixed verdict. A concurrent change to a touched target file makes the result unverified.
- **§3 Measured protocol:** complete. The CLI and benchmark support single, consensus, and compare modes, spending limits, callback-scripted fake models, call and token accounting, and JSON/Markdown reports.
- **§4 Doctor:** complete. Agent-specific registration, online checks with redaction, and informational data/markup grammars are implemented.
- **§5 Gates:** all passed on the final code.
- **§6 Manual check:** doctor and the five-mutant fake-model check were run. The benchmark check used the Python callback API with the requested CLI-equivalent options, because a Python callback cannot be passed through the CLI. No real-model comparison was possible.

## Preflight

- `git log -1 --format=%s`: `P3 part 1: edits, tolerant patches, settings, doctor`.
- `git status --short`: empty.
- `uv run pytest`: `172 passed in 145.35s (0:02:25)`. `TEMP` and `TMP` were set to `C:\Users\xampos\synapse-p3-temp` because the default pytest temporary directory was inaccessible in P3.
- Section gates passed in order after §§1-4: 180, 185, 194, and 197 tests respectively. Later final-review fixes were followed by the final gates below.

## Files

Source: [bench.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/bench.py>), [bench_diagnosis.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/bench_diagnosis.py>), [cli.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/cli.py>), [consensus.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/diagnosis/consensus.py>), [patching.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/diagnosis/patching.py>), [verify.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/diagnosis/verify.py>), [work.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/diagnosis/work.py>), [doctor.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/doctor.py>), [indexer.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/graph/indexer.py>), [store.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/src/encomm_synapse/store.py>).

Tests: [test_bench.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/tests/test_bench.py>), [test_cli.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/tests/test_cli.py>), [test_diagnosis.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/tests/test_diagnosis.py>), [test_hunk_search.py](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/tests/test_hunk_search.py>). Added this report. No staging, commits, or branch changes were made; Git patch application was confined to work copies.

## Final gates

- `uv run pytest`: `203 passed in 183.03s (0:03:03)`.
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `86 files already formatted`.
- `uv run mypy src tests`: `Success: no issues found in 83 source files`.
- `git diff --check`: passed. Pytest used the writable temporary directory noted above.

## Manual check

`uv run synapse doctor "C:\Users\xampos\Desktop\Encomm-Kalhas"` exited 0 and printed:

```text
python: {"version": "3.12.13", "status": "ok"}
grammars: [{"language": "css", "status": "warning"}, {"language": "csv", "status": "warning"}, {"language": "diff", "status": "warning"}, {"language": "html", "status": "warning"}, {"language": "javascript", "status": "ok"}, {"language": "json", "status": "warning"}, {"language": "markdown", "status": "warning"}, {"language": "python", "status": "ok"}, {"language": "toml", "status": "warning"}, {"language": "vimdoc", "status": "warning"}, {"language": "yaml", "status": "warning"}]
adapters: [{"name": "pytest", "status": "ok", "missing_tool": null}]
git: {"status": "ok"}
providers: [{"name": "none configured", "status": "warning"}]

Codex:
[mcp_servers.synapse]
command = "synapse"
args = ["mcp", "C:\\Users\\xampos\\Desktop\\Encomm-Kalhas"]

Claude Code:
claude mcp add synapse -- synapse mcp "C:\Users\xampos\Desktop\Encomm-Kalhas"

OpenCode:
{
  "mcp": {
    "synapse": {
      "type": "local",
      "command": [
        "synapse",
        "mcp",
        "C:\\Users\\xampos\\Desktop\\Encomm-Kalhas"
      ]
    }
  }
}
state: {"path": "C:\\Users\\xampos\\AppData\\Local\\synapse\\718ad7ddcda619f7", "size_bytes": 181862683, "status": "ok"}
```

The fake-model benchmark used `scope=kalhas/domain_packs/conformance_stockflow`, `tests/test_conformance_stockflow_domain_pack.py`, `max_mutants=5`, seed 3, consensus mode, two loopback fake roles, and zero review rounds. The [manual driver](<C:/Users/xampos/synapse-p3b-manual/manual.py>) supplied `before_diagnosis`; the full [JSON report](<C:/Users/xampos/synapse-p3b-manual/state/bench/5b2f2c3a977045d1/report.json>) and [Markdown report](<C:/Users/xampos/synapse-p3b-manual/state/bench/5b2f2c3a977045d1/report.md>) are available locally.

Five mutants were sampled: four detected and one survived. For the four detected mutants, fixed, root-found, and original-source-restored rates were each **75%** (3/4). Statuses were {'agreed_verified': 3, 'disagreed': 1}; the mean was 2.5 calls and 23.24 seconds per detected mutant. The fake server returned simulated token usage averaging 37.5 tokens; these are not real-provider costs. Ten fake requests were made, against a printed maximum of 20.

Verification timings in milliseconds (`copy_ms` includes synchronization, database backup, and restoration):

| Mutant | Role | Copy | Index | Tests |
| --- | --- | ---: | ---: | ---: |
| mechanism.py:232:11:compare | a | 3412 | 949 | 11297 |
| mechanism.py:232:11:compare | b | 3381 | 959 | 11198 |
| mechanism.py:274:25:arithmetic | a | 2716 | 973 | 10360 |
| mechanism.py:274:25:arithmetic | b | 2665 | 954 | 10301 |
| pack.py:580:7:compare | a | 2642 | 940 | 10531 |
| pack.py:580:7:compare | b | 2628 | 936 | 10474 |

The remaining detected mutant had no verification timings because both scripted responses were rejected before verification. Its node, `kalhas/domain_packs/conformance_stockflow/mechanism.py::_build_evidence`, was absent from the supplied context.

The target was already dirty. The benchmark driver's `git status --short` snapshots before and after were identical:

```text
 M kalhas/colony_ui/app.js
 M kalhas/colony_ui/index.html
 M kalhas/colony_ui/styles.css
 M tests/gate29_1_helpers.py
 M tests/test_colony_ui.py
?? "Claude outputs/"
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-2026-11-12.md
?? KALHAS_STRATEGIC_HANDOFF_PHASES_28_35-new.md
?? docs/reviews/
?? handoffs/
?? output/
?? tests/test_gate29_1_adaptive_arm.py
```

No LLM provider was configured, so the three-mutant real-model comparison was not run.

## Choices and limitations

- The callback receives a dictionary containing the mutant fields, mode, work root, and work state. The spending guard uses the maximum possible calls including retries and requires `--max-mutants` for diagnosis benchmarks.
- Each verification gets a separate retained work database so previous `events` rows are not overwritten. This preserves append-only history but consumes additional disk space. Source copies remain per role.
- Secret-scan cache entries use a random per-process token rather than storing a fingerprint of configured keys. The first verification in a new process rescans; subsequent unchanged files use the cache. Synchronization follows the existing discovery rules, including excluded dependency directories and Git-ignored untracked files. Size-and-mtime caching can miss an untouched file whose content changes while both metadata values are deliberately preserved; touched patch files receive an additional byte comparison.
- `html`, `xml`, and `css` are informational alongside the explicitly listed data and markup languages. Source comparison ignores formatting whitespace but retains whitespace inside string literals and includes decorators.
- Mean token and call counts exclude unknown values when an exceptional diagnosis prevents accounting. Diagnosis wall time excludes callback preparation and the separate restoration comparison.

## What did not work

- The fake models were given the correct mutation and edit, yet one detected mutant could not be diagnosed because its node was omitted from context. Both answers were labeled `invalid JSON answer`, although the JSON was valid; the missing node caused validation failure. The fake run is not evidence that real models or consensus outperform a single model.
- No real provider was configured. The exact real-model compare check remains unmeasured. The five-mutant run used the callback API rather than a literal CLI invocation; the CLI options and spending guard are separately exercised by tests.
- Matching Git status is the requested before/after check, not a byte-for-byte proof for files that were already dirty. Project-controlled test code remains outside a sandbox under ADR-001's isolation boundary. Blocking filesystem work and SQLite backup are not forcibly stopped at the overall diagnosis deadline.
