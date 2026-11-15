"""Selection translation for every adapter and cross-language identities."""

from pathlib import Path

from encomm_synapse.runner.frames import Frame, extract_frames
from encomm_synapse.runner.run import failure_path, resolve_test_id
from encomm_synapse.runner.selection import selection_args


def test_selection_translations() -> None:
    assert selection_args("pytest", ["tests/test_a.py::TestX.test_a"]) == [
        ["tests/test_a.py::TestX::test_a"]
    ]
    assert selection_args("pytest", ["pkg/a_test.go::TestOne"]) == [[]]
    for tool in ("jest", "vitest"):
        assert selection_args(tool, ["src/a.test.ts::a", "src/a.test.ts::b"]) == [["src/a.test.ts"]]
    assert selection_args(
        "go", ["p/a_test.go::TestOne", "p/a_test.go::TestTwo", "q/b_test.go::TestA"]
    ) == [["./p", "-run", "^(TestOne|TestTwo)$"], ["./q", "-run", "^(TestA)$"]]
    java = ["src/test/FooTest.java::FooTest.one", "src/test/FooTest.java::FooTest.two"]
    assert selection_args("maven", java) == [["-Dtest=FooTest#one+two"]]
    assert selection_args("gradle", java) == [["--tests", "FooTest.one", "--tests", "FooTest.two"]]
    assert selection_args("cargo", ["tests/a.rs::test_a", "tests/a.rs::test_b"]) == [["test_"]]
    assert selection_args("cargo", ["src/lib.rs::tests.test_a"]) == [["tests::test_a"]]
    for tool in ("ctest", "rspec", "dotnet", "custom"):
        assert selection_args(tool, ["tests/a.py::test_a"]) == [[]]


def test_java_frames_and_unique_suffix_mapping() -> None:
    assert extract_frames("at a.b.C$Inner.m(C.java:42)") == [Frame("a/b/C.java", 42)]
    frames, _ = failure_path(
        Path("."),
        "at a.b.C.m(C.java:42)",
        None,
        {"src/main/java/a/b/C.java": []},
    )
    assert frames == [{"path": "src/main/java/a/b/C.java", "line": 42}]
    frames, _ = failure_path(
        Path("."),
        "at a.b.C.m(C.java:42)",
        None,
        {"one/a/b/C.java": [], "two/a/b/C.java": []},
    )
    assert frames == []


def test_java_and_go_test_identity() -> None:
    files = {"src/test/java/a/b/ExampleTest.java", "pkg/core_test.go"}
    nodes = {
        "src/test/java/a/b/ExampleTest.java::ExampleTest.testBad",
        "pkg/core_test.go::TestBroken",
    }
    assert resolve_test_id("a.b.ExampleTest", "testBad", files, nodes) == (
        "src/test/java/a/b/ExampleTest.java::ExampleTest.testBad",
        "src/test/java/a/b/ExampleTest.java::ExampleTest.testBad",
    )
    assert resolve_test_id("src/test/java/a/b/ExampleTest.java", "testBad", files, nodes) == (
        "src/test/java/a/b/ExampleTest.java::ExampleTest.testBad",
        "src/test/java/a/b/ExampleTest.java::ExampleTest.testBad",
    )
    assert resolve_test_id("example.com/app/pkg", "TestBroken", files, nodes) == (
        "pkg/core_test.go::TestBroken",
        "pkg/core_test.go::TestBroken",
    )
