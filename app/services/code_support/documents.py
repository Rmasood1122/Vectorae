"""Turn module facts into the documents the support agents are allowed to read.

One document per source file. Each document carries a fingerprint of the source
it came from, so a stale document can be detected, and a citation for every
symbol, route and constant (`path:line`), so an answer can point at the code
without quoting it.

The text is rendered from `ModuleFacts` only. The source string is never
included, and every document passes `redact.scan` before it is kept: a document
with blocking material is withheld and reported, never silently truncated.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from app.services.code_support import extract, redact
from app.services.code_support.reader import ReadOnlyCodeRoot

__all__ = ["CodeDocument", "Withheld", "BuildReport", "build_documents", "render"]


@dataclass(frozen=True)
class CodeDocument:
    doc_id: str
    rel_path: str
    text: str
    fingerprint: str
    citations: tuple[str, ...]
    redactions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Withheld:
    rel_path: str
    reasons: tuple[str, ...]


@dataclass
class BuildReport:
    documents: list[CodeDocument] = field(default_factory=list)
    withheld: list[Withheld] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


def _fingerprint(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def render(facts: extract.ModuleFacts, fingerprint: str) -> tuple[str, tuple[str, ...]]:
    """The document text for one module, and its citations. Source-free by design."""
    path = facts.rel_path
    citations: list[str] = []
    lines: list[str] = [
        f"# Code document: {path}",
        f"Document id: code:{path}",
        f"Source fingerprint: sha256:{fingerprint}",
        "",
        "## Purpose",
        facts.module_summary or "No module summary in the source.",
        "",
    ]

    if facts.syntax_error:
        lines += ["## Parse status", f"The module does not parse: {facts.syntax_error}.", ""]
        return "\n".join(lines), ()

    classes = [s for s in facts.symbols if s.kind == "class"]
    functions = [s for s in facts.symbols if s.kind == "function"]
    methods = [s for s in facts.symbols if s.kind == "method"]

    if classes:
        lines.append("## Classes")
        for cls in classes:
            citations.append(f"{path}:{cls.line}")
            lines.append(f"- {cls.signature} (line {cls.line}). {cls.summary}".rstrip())
            for method in (m for m in methods if m.qualname.startswith(cls.name + ".")):
                citations.append(f"{path}:{method.line}")
                lines.append(
                    f"  - {method.signature} (line {method.line}). {method.summary}".rstrip())
        lines.append("")

    if functions:
        lines.append("## Functions")
        for fn in functions:
            citations.append(f"{path}:{fn.line}")
            lines.append(f"- {fn.signature} (line {fn.line}). {fn.summary}".rstrip())
        lines.append("")

    if facts.routes:
        lines.append("## HTTP routes")
        for route in facts.routes:
            citations.append(f"{path}:{route.line}")
            lines.append(
                f"- {route.method} {route.path} -> {route.handler} (line {route.line})")
        lines.append("")

    if facts.settings_read:
        lines.append("## Settings read")
        lines += [f"- settings.{name}" for name in facts.settings_read]
        lines.append("")

    if facts.constants:
        lines.append("## Constants")
        for const in facts.constants:
            citations.append(f"{path}:{const.line}")
            lines.append(f"- {const.name} = {const.value} (line {const.line})")
        lines.append("")

    if facts.imports:
        lines.append("## Depends on")
        lines += [f"- {module}" for module in facts.imports]
        lines.append("")

    return "\n".join(lines), tuple(citations)


def build_documents(root: ReadOnlyCodeRoot) -> BuildReport:
    """Read every candidate file, render it, and keep only documents that pass."""
    report = BuildReport()
    for source_file in root.files():
        try:
            source = root.read_text(source_file.rel_path)
        except Exception:  # CodeAccessError or an OS error: record it, never crash
            report.unreadable.append(source_file.rel_path)
            continue

        facts = extract.extract_module(source_file.rel_path, source)
        text, citations = render(facts, _fingerprint(source))
        checked = redact.scan(text)
        if checked.blocking:
            report.withheld.append(
                Withheld(rel_path=source_file.rel_path, reasons=checked.blocking))
            continue
        report.documents.append(CodeDocument(
            doc_id=f"code:{source_file.rel_path}",
            rel_path=source_file.rel_path,
            text=checked.text,
            fingerprint=_fingerprint(source),
            citations=citations,
            redactions=checked.redacted,
        ))
    return report
