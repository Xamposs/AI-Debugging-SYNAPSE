"""Language detection, query composition and per-language parser/query cache."""

from __future__ import annotations

from dataclasses import dataclass

import tree_sitter as ts
import tree_sitter_language_pack as tslp

from encomm_synapse.model import EdgeKind, NodeKind

INHERITS: dict[str, list[str]] = {"typescript": ["javascript"], "tsx": ["javascript"]}
SUPPLEMENTARY: dict[str, str] = {}

PYTHON_IMPORTS = """
(import_statement name: (dotted_name) @import.module)
(import_statement name: (aliased_import
  name: (dotted_name) @import.module alias: (identifier) @import.alias))
(import_from_statement module_name: (_) @from.module name: (dotted_name) @from.name)
(import_from_statement module_name: (_) @from.module name: (aliased_import
  name: (dotted_name) @from.name alias: (identifier) @from.alias))
"""

MAX_FILE_BYTES = 1_000_000

# Insertion order is the collision priority: earlier kinds win (§3.3).
DEFINITION_KINDS: dict[str, NodeKind] = {
    "class": "class",
    "interface": "interface",
    "module": "module",
    "method": "method",
    "function": "function",
    "type": "type",
}

DEFINITION_PRIORITY: dict[str, int] = {kind: index for index, kind in enumerate(DEFINITION_KINDS)}

REFERENCE_KINDS: dict[str, EdgeKind] = {
    "reference.call": "calls",
    "reference.send": "calls",
    "reference.class": "references",
}


def detect_language(path: str) -> str | None:
    """Return the tree-sitter-language-pack language for ``path``."""
    return tslp.detect_language_from_path(path)


def downloaded_languages() -> set[str]:
    """Return the grammars present in the local language-pack cache."""
    return set(tslp.downloaded_languages())


def composed_query_text(lang: str) -> str:
    """Compose inherited, own and supplementary tags queries for ``lang``."""
    parts: list[str] = []
    try:
        for parent in INHERITS.get(lang, []):
            parts.append(tslp.get_tags_query(parent) or "")
        parts.append(tslp.get_tags_query(lang) or "")
    except Exception:  # a language must never crash the run
        return ""
    parts.append(SUPPLEMENTARY.get(lang, ""))
    return "\n".join(parts)


@dataclass(frozen=True)
class LanguagePlan:
    """Compiled query and reusable parser for one language."""

    lang: str
    query: ts.Query
    parser: ts.Parser
    import_query: ts.Query | None = None


class LanguageRegistry:
    """Caches parser/query per language and records missing grammars."""

    def __init__(self) -> None:
        self._downloaded = downloaded_languages()
        self._plans: dict[str, LanguagePlan | None] = {}
        self._missing: set[str] = set()

    @property
    def missing_grammars(self) -> list[str]:
        return sorted(self._missing)

    def plan(self, lang: str, size: int) -> LanguagePlan | None:
        """Return the indexing plan for ``lang``/``size``, or None if it is skipped."""
        if size > MAX_FILE_BYTES:
            return None
        if lang in self._plans:
            return self._plans[lang]
        text = composed_query_text(lang)
        if not text.strip():
            self._plans[lang] = None
            return None
        if lang not in self._downloaded:
            self._missing.add(lang)
            self._plans[lang] = None
            return None
        try:
            query = ts.Query(tslp.get_language(lang), text)
            parser = tslp.get_parser(lang)
            import_query = (
                ts.Query(tslp.get_language(lang), PYTHON_IMPORTS) if lang == "python" else None
            )
        except Exception:  # unsupported language: never crash the run
            self._plans[lang] = None
            return None
        plan = LanguagePlan(lang=lang, query=query, parser=parser, import_query=import_query)
        self._plans[lang] = plan
        return plan
