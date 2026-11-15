"""Incremental shadow synchronization preserves build products."""

from pathlib import Path

from encomm_synapse.runner.shadow import sync_shadow


def test_shadow_tracks_source_and_keeps_build_outputs(tmp_path: Path) -> None:
    root, state = tmp_path / "repo", tmp_path / "state"
    root.mkdir()
    (root / "pom.xml").write_text("old", encoding="utf-8")
    (root / "delete.txt").write_text("remove", encoding="utf-8")
    shadow = sync_shadow(root, state)
    build = shadow / "target" / "output.class"
    build.parent.mkdir()
    build.write_text("build", encoding="utf-8")
    (root / "pom.xml").write_text("new content", encoding="utf-8")
    (root / "delete.txt").unlink()
    (root / "added.txt").write_text("added", encoding="utf-8")
    assert sync_shadow(root, state) == shadow
    assert (shadow / "pom.xml").read_text(encoding="utf-8") == "new content"
    assert (shadow / "added.txt").is_file()
    assert not (shadow / "delete.txt").exists()
    assert build.read_text(encoding="utf-8") == "build"
