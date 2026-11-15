"""Translate graph test identities into adapter-specific command arguments."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import PurePosixPath

from encomm_synapse.analysis import to_pytest_node_id


def selection_args(adapter: str, test_ids: list[str]) -> list[list[str]]:
    """Return one argument list per invocation; an empty list means full suite."""
    if not test_ids:
        return [[]]
    if adapter == "pytest":
        return [
            [
                to_pytest_node_id(test_id)
                for test_id in test_ids
                if PurePosixPath(test_id.partition("::")[0]).suffix in ("", ".py")
            ]
        ]
    if adapter in {"jest", "vitest"}:
        paths = sorted(
            {
                item.partition("::")[0]
                for item in test_ids
                if item.partition("::")[0].endswith((".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"))
            }
        )
        return [paths]
    if adapter == "go":
        packages: dict[str, set[str]] = defaultdict(set)
        for item in test_ids:
            path, _, name = item.partition("::")
            if path.endswith("_test.go") and name:
                directory = PurePosixPath(path).parent.as_posix()
                packages[directory].add(name.split(".")[-1].split("/")[0])
        return [
            [
                "./" + ("" if directory == "." else directory),
                "-run",
                "^(" + "|".join(re.escape(name) for name in sorted(names)) + ")$",
            ]
            for directory, names in sorted(packages.items())
        ] or [[]]
    if adapter in {"maven", "gradle"}:
        classes: dict[str, set[str]] = defaultdict(set)
        for item in test_ids:
            path, _, qual = item.partition("::")
            if not path.endswith((".java", ".kt")) or not qual:
                continue
            class_name, dot, method = qual.rpartition(".")
            if not dot:
                class_name, method = PurePosixPath(path).stem, qual
            classes[class_name].add(method)
        if adapter == "maven":
            value = ",".join(
                f"{name}#{'+'.join(sorted(methods))}" for name, methods in sorted(classes.items())
            )
            return [[f"-Dtest={value}"]] if value else [[]]
        return [
            [
                arg
                for name, methods in sorted(classes.items())
                for method in sorted(methods)
                for arg in ("--tests", f"{name}.{method}")
            ]
        ]
    if adapter == "cargo":
        names = [
            item.partition("::")[2].replace(".", "::")
            for item in test_ids
            if item.partition("::")[0].endswith(".rs") and item.partition("::")[2]
        ]
        common = os.path.commonprefix(names) if names else ""
        return [[common]] if common else [[]]
    return [[]]
