"""Exercise imperfect model diffs against untouched copies of their source files."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from encomm_synapse.diagnosis.patching import (
    _search_hunks,
    apply_diff,
    apply_edits,
    canonical_diff,
    normalize_patch,
)
from encomm_synapse.diagnosis.verify import patch_paths

FIXTURE = Path(__file__).parent / "fixtures" / "py_failing"
DIFF = """--- a/calc/api.py
+++ b/calc/api.py
@@ -4,2 +4,2 @@
 def total(values: list[int]) -> int:
-    return add_all(values)
+    return add_all([abs(v) for v in values])
"""


def assert_canonical_applies(root: Path, work: Path, paths: list[str]) -> None:
    patch = canonical_diff(root, work, paths)
    assert patch
    assert (
        subprocess.run(
            ["git", "apply", "--check", "-"], cwd=root, input=patch.encode(), check=False
        ).returncode
        == 0
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_missing_trailing_context_in_fixture(tmp_path: Path, newline: str) -> None:
    root, work = tmp_path / "original", tmp_path / "work"
    shutil.copytree(FIXTURE, root)
    target = root / "calc/api.py"
    target.write_bytes(target.read_bytes().replace(b"\n", newline.encode()))
    shutil.copytree(root, work)
    assert apply_diff(work, ["git"], DIFF, time.monotonic() + 10) == "hunk-search"
    changed = (work / "calc/api.py").read_bytes()
    assert b"add_all([abs(v) for v in values])" in changed
    if newline == "\r\n":
        assert b"\n" not in changed.replace(b"\r\n", b"")
    assert_canonical_applies(root, work, ["calc/api.py"])


def test_hunks_match_nearest_and_ignore_trailing_space(tmp_path: Path) -> None:
    root, work = tmp_path / "original", tmp_path / "work"
    root.mkdir()
    (root / "sample.py").write_bytes(b"same  \nold\nA\nB\nsame  \nold\nend\n")
    shutil.copytree(root, work)
    patch = "--- sample.py\n+++ sample.py\n@@ -15,2 +15,2 @@\n same\n-old\n+new\n"
    normalized = normalize_patch("```diff\n" + patch + "```\n")
    assert patch_paths(normalized) == ["sample.py"]
    assert apply_diff(work, ["git"], normalized, time.monotonic() + 10) == "hunk-search"
    assert (work / "sample.py").read_bytes() == b"same  \nold\nA\nB\nsame  \nnew\nend\n"
    assert_canonical_applies(root, work, ["sample.py"])


def test_wrong_hunk_line_and_git_header_without_index(tmp_path: Path) -> None:
    root, work = tmp_path / "original", tmp_path / "work"
    root.mkdir()
    (root / "sample.py").write_bytes(b"intro\nold\nend\n")
    shutil.copytree(root, work)
    patch = (
        "diff --git a/sample.py b/sample.py\n"
        "--- a/sample.py\n+++ b/sample.py\n@@ -12,1 +12,1 @@\n-old\n+new\n"
    )
    assert patch_paths(patch) == ["sample.py"]
    assert apply_diff(work, ["git"], patch, time.monotonic() + 10) == "hunk-search"
    assert (work / "sample.py").read_bytes() == b"intro\nnew\nend\n"
    assert_canonical_applies(root, work, ["sample.py"])


def test_hunk_missing_and_ambiguous_are_rejected_without_writes(tmp_path: Path) -> None:
    root = tmp_path / "work"
    root.mkdir()
    source = root / "sample.py"
    original = b"old\nx\nold\nx\nold\nend\n"
    source.write_bytes(original)
    for old, header in [("missing", 1), ("old", 3)]:
        patch = f"--- a/sample.py\n+++ b/sample.py\n@@ -{header},1 +{header},1 @@\n-{old}\n+new\n"
        with pytest.raises(ValueError):
            apply_diff(root, ["git"], patch, time.monotonic() + 10)
        assert source.read_bytes() == original


def test_normalized_headers_preserve_path_safety() -> None:
    for path in ("../escape", "tests/test_x.py", ".git/config"):
        patch = normalize_patch(f"```diff\n--- {path}\n+++ {path}\n@@ -1 +1 @@\n-a\n+b\n```\n")
        parsed = patch_paths(patch)
        if path == "tests/test_x.py":
            assert parsed == [path]
        else:
            assert parsed is None


def test_edits_preserve_mixed_line_endings_and_reject_overlaps(tmp_path: Path) -> None:
    path = tmp_path / "sample.py"
    path.write_bytes(b"first\r\nchange\nlast\r\n")
    apply_edits(tmp_path, [{"path": "sample.py", "old": "change\n", "new": "changed\n"}])
    assert path.read_bytes() == b"first\r\nchanged\nlast\r\n"
    path.write_bytes(b"aaa")
    with pytest.raises(ValueError, match="exactly once"):
        apply_edits(tmp_path, [{"path": "sample.py", "old": "aa", "new": "x"}])
    assert path.read_bytes() == b"aaa"


def test_hunk_search_preserves_mixed_line_endings(tmp_path: Path) -> None:
    root, work = tmp_path / "original", tmp_path / "work"
    root.mkdir()
    (root / "sample.py").write_bytes(b"first\r\nchange\nlast\r\n")
    shutil.copytree(root, work)
    patch = "--- a/sample.py\n+++ b/sample.py\n@@ -1,2 +1,2 @@\n first\n-change\n+changed\n"
    _search_hunks(work, patch)
    assert (work / "sample.py").read_bytes() == b"first\r\nchanged\nlast\r\n"
    assert_canonical_applies(root, work, ["sample.py"])


def test_hunk_search_inserts_against_unique_context(tmp_path: Path) -> None:
    root, work = tmp_path / "original", tmp_path / "work"
    root.mkdir()
    (root / "sample.py").write_bytes(b"first\r\ninsert here\nlast\r\n")
    shutil.copytree(root, work)
    patch = "--- a/sample.py\n+++ b/sample.py\n@@ -2,1 +2,2 @@\n insert here\n+inserted\n"
    _search_hunks(work, patch)
    assert (work / "sample.py").read_bytes() == b"first\r\ninsert here\ninserted\nlast\r\n"
    assert_canonical_applies(root, work, ["sample.py"])
    patch = "--- a/sample.py\n+++ b/sample.py\n@@ -2,0 +2,1 @@\n+inserted\n"
    with pytest.raises(ValueError, match="requires existing context"):
        _search_hunks(work, patch)
