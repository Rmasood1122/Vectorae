"""Every action written to the security audit trail has a sentence.

tests/test_account_security.py checks the constants declared INSIDE
app/services/security_audit.py. Many actions are declared elsewhere -- a
service's own `AUDIT_ACTION`, a literal passed through a small `_audit`
helper -- and those reached the Security page as raw names
(`lead_search.stalled_cleared`, `admin.onboarding_email`). This file finds
every value that can reach `security_audit.record(action=...)` anywhere in
app/, by reading the code, and requires a label for each.

It resolves, per call: a string literal; a constant of security_audit; a
module-level string constant of the same file or of another app module
(`onboarding.AUDIT_ADMIN_SEND`); both arms of `a if x else b`; and a function
parameter, by following the calls to that function in the same file. The
`mcp.<tool>` family is built from a prefix and labelled by `label_for`. A call
it cannot resolve FAILS, so a new way of passing an action cannot slip by.
"""

from __future__ import annotations

import ast
import pathlib

from app.services import security_audit

APP = pathlib.Path(__file__).resolve().parents[1] / "app"
MCP = "<mcp tool>"


def _module_constants(tree: ast.Module) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in tree.body:
        targets, value = [], None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            for target in targets:
                if isinstance(target, ast.Name):
                    out[target.id] = value.value
    return out


def _load() -> dict[pathlib.Path, tuple[ast.Module, dict[str, str]]]:
    files = {}
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text())
        files[path] = (tree, _module_constants(tree))
    return files


FILES = _load()
#: NAME -> values, across every app module (for `module.NAME` references).
GLOBAL_CONSTANTS: dict[str, set[str]] = {}
for _tree, _constants in FILES.values():
    for _name, _value in _constants.items():
        GLOBAL_CONSTANTS.setdefault(_name, set()).add(_value)


def _is_record_call(node: ast.AST, path: pathlib.Path) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "record":
        return "security_audit" in ast.unparse(func.value)
    return (isinstance(func, ast.Name) and func.id == "record"
            and path.name == "security_audit.py")


def _enclosing_functions(tree: ast.Module) -> dict[ast.AST, ast.FunctionDef]:
    owner: dict[ast.AST, ast.FunctionDef] = {}
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(func):
                owner.setdefault(child, func)
    # Innermost wins: walk again so nested functions overwrite outer ones.
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(func):
                if child is not func:
                    current = owner.get(child)
                    if current is None or func in ast.walk(current):
                        owner[child] = func
    return owner


def _resolve(expr: ast.AST, path: pathlib.Path, func, depth: int = 0) -> set[str] | None:
    """The string values `expr` can take, or None when that cannot be read."""
    tree, constants = FILES[path]
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return {expr.value}
    if isinstance(expr, ast.IfExp):
        left, right = (_resolve(expr.body, path, func, depth),
                       _resolve(expr.orelse, path, func, depth))
        return None if left is None or right is None else left | right
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        prefix = ast.unparse(expr.left)
        if "MCP_TOOL_PREFIX" in prefix or prefix in ("'mcp.'", '"mcp."'):
            return {MCP}
        return None
    if isinstance(expr, ast.Attribute):
        if expr.attr in GLOBAL_CONSTANTS and len(GLOBAL_CONSTANTS[expr.attr]) == 1:
            return set(GLOBAL_CONSTANTS[expr.attr])
        return None
    if isinstance(expr, ast.Name):
        if expr.id in constants:
            return {constants[expr.id]}
        if func is None or depth > 3:
            return None
        params = [a.arg for a in func.args.posonlyargs + func.args.args]
        keyword_only = [a.arg for a in func.args.kwonlyargs]
        if expr.id not in params and expr.id not in keyword_only:
            return None
        owners = _enclosing_functions(tree)
        values: set[str] = set()
        calls = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            called = node.func
            name = called.attr if isinstance(called, ast.Attribute) else getattr(
                called, "id", None)
            if name != func.name:
                continue
            argument = next((kw.value for kw in node.keywords if kw.arg == expr.id), None)
            if argument is None and expr.id in params:
                index = params.index(expr.id)
                if params and params[0] in ("self", "cls"):
                    index -= 1
                if 0 <= index < len(node.args):
                    argument = node.args[index]
            if argument is None:
                return None
            found = _resolve(argument, path, owners.get(node), depth + 1)
            if found is None:
                return None
            values |= found
            calls += 1
        return values if calls else None
    return None


def _actions() -> tuple[dict[str, list[str]], list[str]]:
    """(action value -> where it is written, calls that could not be read)."""
    found: dict[str, list[str]] = {}
    unreadable: list[str] = []
    for path, (tree, _constants) in FILES.items():
        owners = None
        for node in ast.walk(tree):
            if not _is_record_call(node, path):
                continue
            action = next((kw.value for kw in node.keywords if kw.arg == "action"), None)
            where = f"{path.relative_to(APP.parent)}:{node.lineno}"
            if action is None:
                unreadable.append(f"{where} (no action= keyword)")
                continue
            owners = owners or _enclosing_functions(tree)
            values = _resolve(action, path, owners.get(node))
            if values is None:
                unreadable.append(f"{where} ({ast.unparse(action)})")
                continue
            for value in values:
                found.setdefault(value, []).append(where)
    return found, unreadable


ACTIONS, UNREADABLE = _actions()


def test_every_call_that_writes_an_action_can_be_read():
    assert UNREADABLE == [], (
        "security_audit.record(action=...) calls whose action this test cannot "
        f"resolve: {UNREADABLE}. Pass a constant, or teach _resolve the new shape.")


def test_the_scan_finds_the_actions_written_outside_security_audit():
    """Guards the scan itself: these are declared in other modules."""
    assert len(ACTIONS) > 40
    for action in ("lead_search.stalled_cleared", "admin.onboarding_email",
                   "admin.verification_email", "sequence.auto_enroll_on",
                   "guardrails.exclusion_added", "linkedin_task.approved"):
        assert action in ACTIONS, action
    assert MCP in ACTIONS


def test_every_action_written_anywhere_in_app_has_a_label():
    missing = {action: places for action, places in sorted(ACTIONS.items())
               if action != MCP and action not in security_audit.ACTION_LABELS}
    assert missing == {}, f"no plain-English label for: {missing}"


def test_a_connector_tool_action_gets_a_sentence():
    assert security_audit.label_for("mcp.recover_leads") != "mcp.recover_leads"


def test_labels_are_sentences_not_the_raw_name():
    for action in ACTIONS:
        if action == MCP:
            continue
        label = security_audit.label_for(action)
        assert label.strip() and label != action and "_" not in label, action
        assert len(action) <= 60, f"{action}: the action column is String(60) (M-100)"


def test_the_three_the_checker_named_read_as_what_happened():
    label = security_audit.label_for
    assert label("lead_search.stalled_cleared") == "A lead search that had stopped was cleared"
    assert "onboarding email" in label("admin.onboarding_email")
    assert "verification email" in label("admin.verification_email")
