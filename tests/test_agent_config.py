"""Agent configuration must stay true to the code (CLAUDE.md, .claude/, generated docs).

Offline and deterministic. Fails when:
  - a route changes and API_CONTRACTS.md / docs/api/ROUTES.generated.md were not regenerated;
  - a golden case changes and tests/ai-golden-cases/ was not regenerated;
  - .clauderules drifts from .claude/rules/*.md, an error code is unregistered in ERRORS.md,
    a skill/command/agent is malformed, an agent doc cites a missing path or rule id,
    STATUS.md drops a gap, or a file exceeds its line budget.
Fix by running the command each failure message names; never by editing the expectation.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT = REPO / "scripts" / "agent"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"agent_{name}", AGENT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check = _load("check_agent_config")


@pytest.mark.parametrize("name", sorted(check.CHECKS))
def test_agent_config_check(name: str) -> None:
    errors = check.CHECKS[name]()
    assert errors == [], f"{name}: " + "; ".join(errors)


def test_api_inventory_is_current(capsys) -> None:
    assert _load("api_inventory").main(["--check"]) == 0, capsys.readouterr().err


def test_golden_manifest_is_current(capsys) -> None:
    assert _load("golden_manifest").main(["--check"]) == 0, capsys.readouterr().err


def test_error_check_catches_an_unregistered_code(monkeypatch) -> None:
    """The errors check must fire, not just pass: hide one registered code and expect a failure."""
    real = check.app_error_codes()
    monkeypatch.setattr(check, "app_error_codes", lambda: real | {"zz_unregistered_code"})
    assert any("zz_unregistered_code" in e for e in check.check_errors())


def test_rules_check_catches_drift(tmp_path, monkeypatch) -> None:
    """Editing .clauderules by hand (instead of the rule files) must be detected."""
    drifted = tmp_path / ".clauderules"
    drifted.write_text(check.render_clauderules() + "- R-S99 MUST NOT exist\n", encoding="utf-8")
    monkeypatch.setattr(check, "CLAUDERULES", drifted)
    assert check.check_rules() != []
