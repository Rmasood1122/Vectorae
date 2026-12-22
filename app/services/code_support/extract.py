"""Structural facts about one Python module, taken from its AST.

WHAT IS KEPT, AND WHY IT IS NOT CODE
------------------------------------
The answer agents may read is built from these facts, never from the source:

  kept     names, parameter names and type annotations, return annotations,
           whether a parameter has a default (never the default's value),
           the first prose paragraph of a docstring, HTTP routes, the imports
           that point inside this codebase, the `settings.<name>` attributes a
           module reads, and integer/float/bool module constants.
  dropped  function and method bodies, every string literal except docstrings,
           default values, decorator arguments other than route paths, and any
           docstring line that looks like a code example.

A module-level string constant is dropped on purpose: those are where prompts,
templates and credentials tend to live.
"""

from __future__ import annotations

import ast
import inspect
import re
from dataclasses import dataclass, field

__all__ = ["ModuleFacts", "Symbol", "Route", "Constant", "extract_module",
           "summarise_docstring"]

_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete"})
_SUMMARY_CHARS = 400
_CODEISH = re.compile(r"^\s*(>>>|\.\.\.|```)|^\s{4,}\S")


@dataclass(frozen=True)
class Symbol:
    kind: str  # "function" | "class" | "method"
    name: str
    qualname: str
    line: int
    signature: str
    summary: str
    decorators: tuple[str, ...] = ()


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: str
    line: int


@dataclass(frozen=True)
class Constant:
    name: str
    value: str
    line: int


@dataclass(frozen=True)
class ModuleFacts:
    rel_path: str
    module_summary: str
    symbols: tuple[Symbol, ...] = ()
    routes: tuple[Route, ...] = ()
    constants: tuple[Constant, ...] = ()
    imports: tuple[str, ...] = ()
    settings_read: tuple[str, ...] = ()
    syntax_error: str | None = None
    notes: list[str] = field(default_factory=list)


def summarise_docstring(raw: str | None) -> str:
    """The first prose paragraph of a docstring, with code examples removed."""
    if not raw:
        return ""
    lines = inspect.cleandoc(raw).splitlines()
    kept: list[str] = []
    in_fence = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not stripped:
            if kept:
                break
            continue
        if _CODEISH.match(line):
            continue
        kept.append(stripped)
    text = " ".join(kept)
    if len(text) > _SUMMARY_CHARS:
        text = text[: _SUMMARY_CHARS - 1].rstrip() + "…"
    return text


def _annotation(node: ast.expr | None) -> str:
    return ast.unparse(node) if node is not None else ""


def _signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = fn.args
    parts: list[str] = []

    positional = list(args.posonlyargs) + list(args.args)
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    n_posonly = len(args.posonlyargs)
    for index, (arg, default) in enumerate(zip(positional, defaults)):
        parts.append(_param(arg, has_default=default is not None))
        if n_posonly and index == n_posonly - 1:
            parts.append("/")

    if args.vararg is not None:
        parts.append("*" + _param(args.vararg, has_default=False))
    elif args.kwonlyargs:
        parts.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        parts.append(_param(arg, has_default=default is not None))
    if args.kwarg is not None:
        parts.append("**" + _param(args.kwarg, has_default=False))

    prefix = "async " if isinstance(fn, ast.AsyncFunctionDef) else ""
    ret = _annotation(fn.returns)
    tail = f" -> {ret}" if ret else ""
    return f"{prefix}{fn.name}({', '.join(parts)}){tail}"


def _param(arg: ast.arg, *, has_default: bool) -> str:
    text = arg.arg
    ann = _annotation(arg.annotation)
    if ann:
        text += f": {ann}"
    if has_default:
        text += " = …"
    return text


def _route_from_decorator(dec: ast.expr, prefixes: dict[str, str]) -> tuple[str, str] | None:
    if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
        return None
    method = dec.func.attr
    if method not in _HTTP_METHODS or not dec.args:
        return None
    first = dec.args[0]
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return None
    owner = dec.func.value
    prefix = prefixes.get(owner.id, "") if isinstance(owner, ast.Name) else ""
    return method.upper(), prefix + first.value


def _router_prefixes(tree: ast.Module) -> dict[str, str]:
    """Map a module-level `x = APIRouter(prefix="/...")` to its prefix."""
    out: dict[str, str] = {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        func = node.value.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name != "APIRouter":
            continue
        for kw in node.value.keywords:
            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        out[target.id] = str(kw.value.value)
    return out


def _settings_reads(tree: ast.AST) -> tuple[str, ...]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "settings"):
            names.add(node.attr)
    return tuple(sorted(names))


def _imports(tree: ast.Module) -> tuple[str, ...]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.startswith("app."):
                found.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app."):
                    found.add(alias.name)
    return tuple(sorted(found))


def _constants(tree: ast.Module) -> tuple[Constant, ...]:
    out: list[Constant] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        value = node.value
        if not (isinstance(target, ast.Name) and isinstance(value, ast.Constant)):
            continue
        if isinstance(value.value, bool | int | float):
            out.append(Constant(target.id, repr(value.value), node.lineno))
    return tuple(out)


def _symbol(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
            kind: str, qualname: str) -> Symbol:
    if isinstance(node, ast.ClassDef):
        bases = [ast.unparse(b) for b in node.bases]
        sig = f"class {node.name}" + (f"({', '.join(bases)})" if bases else "")
    else:
        sig = _signature(node)
    decorators = tuple(ast.unparse(d).split("(")[0] for d in node.decorator_list)
    return Symbol(
        kind=kind,
        name=node.name,
        qualname=qualname,
        line=node.lineno,
        signature=sig,
        summary=summarise_docstring(ast.get_docstring(node, clean=False)),
        decorators=decorators,
    )


def extract_module(rel_path: str, source: str) -> ModuleFacts:
    """Facts for one module. Never raises on bad source; reports it instead."""
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return ModuleFacts(rel_path=rel_path, module_summary="",
                           syntax_error=f"line {exc.lineno}: {exc.msg}")

    prefixes = _router_prefixes(tree)
    symbols: list[Symbol] = []
    routes: list[Route] = []

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            symbols.append(_symbol(node, "class", node.name))
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) \
                        and not item.name.startswith("__"):
                    symbols.append(_symbol(item, "method", f"{node.name}.{item.name}"))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            symbols.append(_symbol(node, "function", node.name))
            for dec in node.decorator_list:
                hit = _route_from_decorator(dec, prefixes)
                if hit is not None:
                    routes.append(Route(hit[0], hit[1], node.name, node.lineno))

    return ModuleFacts(
        rel_path=rel_path,
        module_summary=summarise_docstring(ast.get_docstring(tree, clean=False)),
        symbols=tuple(symbols),
        routes=tuple(routes),
        constants=_constants(tree),
        imports=_imports(tree),
        settings_read=_settings_reads(tree),
    )
