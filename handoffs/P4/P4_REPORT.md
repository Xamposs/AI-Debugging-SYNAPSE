# P4 report

Status: complete. The amended P4 implementation, tests, manual exercise, and screenshot are in place.

## Preflight

- Latest commit subject: `P4 amended after block; P5 inputs`.
- `git status --short` was empty before this work.
- `uv run pytest`: `203 passed in 203.22s`. `TEMP` and `TMP` were set to `C:\Users\xampos\synapse-p3-temp` because the default temporary directory was inaccessible.

## Section status

- §0: complete; preflight passed.
- §1: complete; content-addressed text snapshots, retention, node-scoped diffs, API and live-feed links. Index and watcher passes reuse existing events; watcher versions link to the `node.changed` event.
- §2: complete; environment, flaky, regression, pre-existing and new-test triage, reruns, history, culprit ranking and test-suspect detection.
- §3: complete; problem grouping, severity, API, panel, diagnosis context and problem-targeted diagnosis and automatic diagnosis.
- §4: complete; run-history API and interactive timeline.
- §5: complete; CLI and MCP check and problems tools, bounded execution and agent instructions in README.
- §5B: complete; expanded candidates, source follow-up for an indexed node outside the initial context, and precise rejection reasons.
- §6: complete; tests added for the new behavior and protected acceptance tests left unchanged.
- §7: complete; final gate results below.
- §8: complete; temporary-copy exercise and screenshot below. The manual exercise was performed before the final snapshot-event linkage correction; that correction was subsequently covered by the focused watcher/snapshot tests and the final gates.
- §9: complete; this report is written.

## Files

- Modified: `README.md`; `src/encomm_synapse/cli.py`, `diagnosis/{consensus,context,verify}.py`, `graph/indexer.py`, `live/watcher.py`, `llm/client.py`, `mcp_server.py`, `model.py`, `runner/{adapters,multirun,run}.py`, `server/{app,diagnosis,tests}.py`, `store.py`, and `web/{app.js,diagnosis.js,index.html,styles.css}`; `tests/{test_diagnosis,test_live,test_multirunner}.py`.
- Added: `src/encomm_synapse/{check,problems,runs,triage}.py`, `src/encomm_synapse/live/snapshots.py`, and `tests/{test_check,test_problems,test_runs,test_snapshots,test_triage}.py`.
- Report: [P4_REPORT.md](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P4/P4_REPORT.md>). Screenshot: [problems.png](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P4/problems.png>).

## Final gates

- `uv run pytest`: `241 passed in 281.78s (0:04:41)`.
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `96 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 93 source files`
- `git diff --check`: passed.

## Manual check

Copied `tests/fixtures/py_failing` to a temporary repository with a separate state directory, started the server, established a baseline, and added `+ 1` to `calc/core.py::add_all`. The baseline already had one failing negative-value test. After the edit, the live run showed two regressions and that pre-existing failure. The following is the actual `/api/problems` JSON from that run:

```json
[
  {
    "id": "3776927c6707c78d",
    "kind": "regression",
    "tests": [
      {
        "run_id": "19dc76463dbe48a0",
        "test_id": "tests/test_calc.py::test_average",
        "classname": "tests.test_calc",
        "name": "test_average",
        "status": "failed",
        "message": "assert 3.5 == 3\n +  where 3.5 = average([2, 4])",
        "frames": [
          {
            "path": "tests/test_calc.py",
            "line": 9
          }
        ],
        "failure_path": [
          "tests/test_calc.py::test_average"
        ],
        "triage": "regression",
        "introduced_in": "19dc76463dbe48a0",
        "culprit_changes": [
          {
            "id": "calc/core.py::add_all",
            "change": "modified",
            "kind": "function",
            "path": "calc/core.py",
            "before_sha": "610dd7a1ea05dbb05ae4e6ec773fb1dfe111607f66b4cbc62da37041223db5e3",
            "after_sha": "07e72ee54a3b0af8bc1e621c2482deadbbf5b0536875bf5d2e711cf42da0353b",
            "before_lines": [
              7,
              8
            ],
            "after_lines": [
              7,
              8
            ],
            "seq": 8,
            "ts": "2026-11-16T10:28:54.166081+02:00",
            "on_path": false,
            "covered": true,
            "distance": 3,
            "diff": "--- a/calc/core.py\n+++ b/calc/core.py\n@@ -7,2 +7,2 @@\n def add_all(values: list[int]) -> int:\n-    return sum(checked(v) for v in values)\n+    return sum(checked(v) for v in values) + 1\n"
          }
        ],
        "test_suspect": false,
        "flip_history": [
          {
            "run_id": "491f97252eea47ee",
            "status": "passed",
            "seq": 3,
            "rerun": false
          },
          {
            "run_id": "19dc76463dbe48a0",
            "status": "failed",
            "seq": 12,
            "rerun": false
          },
          {
            "run_id": "19dc76463dbe48a0",
            "status": "failed",
            "seq": 14,
            "rerun": true
          }
        ]
      }
    ],
    "root_node": null,
    "culprit_change": {
      "id": "calc/core.py::add_all",
      "change": "modified",
      "kind": "function",
      "path": "calc/core.py",
      "before_sha": "610dd7a1ea05dbb05ae4e6ec773fb1dfe111607f66b4cbc62da37041223db5e3",
      "after_sha": "07e72ee54a3b0af8bc1e621c2482deadbbf5b0536875bf5d2e711cf42da0353b",
      "before_lines": [
        7,
        8
      ],
      "after_lines": [
        7,
        8
      ],
      "seq": 8,
      "ts": "2026-11-16T10:28:54.166081+02:00",
      "on_path": false,
      "covered": true,
      "distance": 3,
      "diff": "--- a/calc/core.py\n+++ b/calc/core.py\n@@ -7,2 +7,2 @@\n def add_all(values: list[int]) -> int:\n-    return sum(checked(v) for v in values)\n+    return sum(checked(v) for v in values) + 1\n"
    },
    "test_suspect": false,
    "severity": 2.0
  },
  {
    "id": "64b62a581b0bd75f",
    "kind": "pre_existing",
    "tests": [
      {
        "run_id": "19dc76463dbe48a0",
        "test_id": "tests/test_calc.py::test_total_rejects_negative_values",
        "classname": "tests.test_calc",
        "name": "test_total_rejects_negative_values",
        "status": "failed",
        "message": "ValueError: negative value: -2",
        "frames": [
          {
            "path": "tests/test_calc.py",
            "line": 13
          },
          {
            "path": "calc/api.py",
            "line": 5
          },
          {
            "path": "calc/core.py",
            "line": 8
          },
          {
            "path": "calc/core.py",
            "line": 8
          },
          {
            "path": "calc/core.py",
            "line": 3
          }
        ],
        "failure_path": [
          "tests/test_calc.py::test_total_rejects_negative_values",
          "calc/api.py::total",
          "calc/core.py::add_all",
          "calc/core.py::checked"
        ],
        "triage": "pre_existing",
        "introduced_in": null,
        "culprit_changes": [],
        "test_suspect": false,
        "flip_history": [
          {
            "run_id": "491f97252eea47ee",
            "status": "failed",
            "seq": 3,
            "rerun": false
          },
          {
            "run_id": "491f97252eea47ee",
            "status": "failed",
            "seq": 5,
            "rerun": true
          },
          {
            "run_id": "19dc76463dbe48a0",
            "status": "failed",
            "seq": 12,
            "rerun": false
          }
        ]
      }
    ],
    "root_node": "calc/core.py::checked",
    "culprit_change": null,
    "test_suspect": false,
    "severity": 2.0
  },
  {
    "id": "be2cb983f16dfe26",
    "kind": "regression",
    "tests": [
      {
        "run_id": "19dc76463dbe48a0",
        "test_id": "tests/test_calc.py::test_total",
        "classname": "tests.test_calc",
        "name": "test_total",
        "status": "failed",
        "message": "assert 7 == 6\n +  where 7 = total([1, 2, 3])",
        "frames": [
          {
            "path": "tests/test_calc.py",
            "line": 5
          }
        ],
        "failure_path": [
          "tests/test_calc.py::test_total"
        ],
        "triage": "regression",
        "introduced_in": "19dc76463dbe48a0",
        "culprit_changes": [
          {
            "id": "calc/core.py::add_all",
            "change": "modified",
            "kind": "function",
            "path": "calc/core.py",
            "before_sha": "610dd7a1ea05dbb05ae4e6ec773fb1dfe111607f66b4cbc62da37041223db5e3",
            "after_sha": "07e72ee54a3b0af8bc1e621c2482deadbbf5b0536875bf5d2e711cf42da0353b",
            "before_lines": [
              7,
              8
            ],
            "after_lines": [
              7,
              8
            ],
            "seq": 8,
            "ts": "2026-11-16T10:28:54.166081+02:00",
            "on_path": false,
            "covered": true,
            "distance": 2,
            "diff": "--- a/calc/core.py\n+++ b/calc/core.py\n@@ -7,2 +7,2 @@\n def add_all(values: list[int]) -> int:\n-    return sum(checked(v) for v in values)\n+    return sum(checked(v) for v in values) + 1\n"
          }
        ],
        "test_suspect": false,
        "flip_history": [
          {
            "run_id": "491f97252eea47ee",
            "status": "passed",
            "seq": 3,
            "rerun": false
          },
          {
            "run_id": "19dc76463dbe48a0",
            "status": "failed",
            "seq": 12,
            "rerun": false
          },
          {
            "run_id": "19dc76463dbe48a0",
            "status": "failed",
            "seq": 14,
            "rerun": true
          }
        ]
      }
    ],
    "root_node": null,
    "culprit_change": {
      "id": "calc/core.py::add_all",
      "change": "modified",
      "kind": "function",
      "path": "calc/core.py",
      "before_sha": "610dd7a1ea05dbb05ae4e6ec773fb1dfe111607f66b4cbc62da37041223db5e3",
      "after_sha": "07e72ee54a3b0af8bc1e621c2482deadbbf5b0536875bf5d2e711cf42da0353b",
      "before_lines": [
        7,
        8
      ],
      "after_lines": [
        7,
        8
      ],
      "seq": 8,
      "ts": "2026-11-16T10:28:54.166081+02:00",
      "on_path": false,
      "covered": true,
      "distance": 2,
      "diff": "--- a/calc/core.py\n+++ b/calc/core.py\n@@ -7,2 +7,2 @@\n def add_all(values: list[int]) -> int:\n-    return sum(checked(v) for v in values)\n+    return sum(checked(v) for v in values) + 1\n"
    },
    "test_suspect": false,
    "severity": 2.0
  }
]
```

Culprit diff:

```diff
--- a/calc/core.py
+++ b/calc/core.py
@@ -7,2 +7,2 @@
 def add_all(values: list[int]) -> int:
-    return sum(checked(v) for v in values)
+    return sum(checked(v) for v in values) + 1
```

`synapse check --json` returned `broken`, exit code **1**, with both regression problems and the culprit diff (run `1e37d609c3194130`). After restoring the original file and waiting for the watcher, the command returned `clean`, exit code **0**, with `"problems": []` (run `c8c5f4847ace41d8`); the copied target's file hashes matched their original values. The pre-existing failure remains present but does not make the check broken.

The headless Playwright screenshot shows three problem cards and the timeline; the browser reported no page errors. A separate timeline interaction displayed the earlier regression, its failing test and the preceding change.

## Choices and what did not work

- Snapshots accept UTF-8 text up to 1,000,000 bytes. The default blob cap is 300,000,000 bytes; the last 2,000 change sequences and versions needed for current diffs are protected, so protected data can exceed the cap.
- Environment failures or incomplete, unsettled, unselected, capped or timed-out checks return `unknown` rather than a false clean. Tests are rerun in an isolated state copy; the observed target remains read-only during SYNAPSE operations.
- Historical runs that predate problem snapshots report an unknown problem count. The CLI enables the new MCP tools; the embedded server constructor retains its prior default tool inventory for compatibility.
- Nodes outside the initial diagnosis context get one source follow-up turn. If source cannot be read, the rejection is `source_unavailable`.
- Earlier during implementation, Windows SQLite backup connections prevented temporary-directory cleanup until their lifetimes were closed explicitly. Existing multi-run tests also needed to account for the newly required isolated rerun. Both were corrected. No final gate failures remain.
