"""Doc-sync gate (docs/features/doc-sync-gate.md): diff-scoped check that a
change touching something CLAUDE.md's "Where to change what" table says
needs a doc update also touches that doc. Sealed under R-G5 because this is
the test that proves the gate -- same reasoning as every other file in
evals/compliance_testset.yaml's `files:` list.

Each rule gets a bad/good pair, driven against the real functions in
scripts/agent/check_doc_sync.py with a fake, call-recording subprocess
wrapper so no real subprocess runs except in the two places this file says
so explicitly: the branch-prefix identity check (reads protect_sealed.py's
own source) and the one end-to-end CLI invocation.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT / "scripts" / "agent"
HOOKS = ROOT / ".claude" / "hooks"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


doc_sync = _load("agent_check_doc_sync_t", AGENT / "check_doc_sync.py")


class _FakeRun:
    """Records every call made through the injected `run` wrapper. `table`
    maps a substring of the joined command to the (exit_code, output) to
    answer with; anything unmatched answers success with no output, so a
    rule that does not shell out never needs an entry.
    """

    def __init__(self, table: dict[str, tuple[int, str]] | None = None):
        self.table = table or {}
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], cwd: Path) -> tuple[int, str]:
        self.calls.append(cmd)
        joined = " ".join(cmd)
        for needle, result in self.table.items():
            if needle in joined:
                return result
        return (0, "")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


# -------------------------------------------------------------- routes_errors

def test_route_change_without_inventory_update_blocks():
    fake = _FakeRun({"api_inventory.py": (1, "STALE: API_CONTRACTS.md")})
    result = doc_sync.rule_routes_errors(Path("/repo"), ["app/api/leads.py"], run=fake)
    assert result.triggered and not result.ok
    assert fake.calls, "a triggered rule must actually run its checks"


def test_route_change_with_inventory_current_passes():
    fake = _FakeRun()
    result = doc_sync.rule_routes_errors(Path("/repo"), ["app/mcp/tools/campaigns.py"], run=fake)
    assert result.triggered and result.ok


# ---------------------------------------------------------------- rules_mirror

def test_rules_change_with_mirror_stale_blocks():
    fake = _FakeRun({"check_agent_config.py": (1, "FAIL rules")})
    result = doc_sync.rule_rules_mirror(Path("/repo"), [".claude/rules/20-change.md"], run=fake)
    assert result.triggered and not result.ok


def test_rules_change_with_mirror_current_passes():
    fake = _FakeRun()
    result = doc_sync.rule_rules_mirror(Path("/repo"), [".claude/rules/20-change.md"], run=fake)
    assert result.triggered and result.ok


# ------------------------------------------------------------- config_setting

def test_new_setting_fields_detects_an_added_field_inside_the_settings_class():
    config_text = (
        "class Settings(BaseSettings):\n"
        "    app_name: str = 'x'\n"
        "    new_feature_flag: bool = False\n"
        "    other: int = 1\n"
    )
    diff_text = "@@ -2,0 +3,1 @@\n+    new_feature_flag: bool = False\n"
    assert doc_sync.new_setting_fields(diff_text, config_text) == ["new_feature_flag: bool = False"]


def test_new_setting_fields_ignores_additions_outside_the_settings_class():
    config_text = (
        "class Settings(BaseSettings):\n"
        "    app_name: str = 'x'\n"
        "\n"
        "def helper():\n"
        "    local_var: int = 1\n"
        "    return local_var\n"
    )
    diff_text = "@@ -3,0 +4,2 @@\n+    local_var: int = 1\n+    return local_var\n"
    assert doc_sync.new_setting_fields(diff_text, config_text) == []


def test_new_setting_without_env_example_blocks(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "config.py").write_text(
        "class Settings(BaseSettings):\n    new_flag: bool = False\n", encoding="utf-8")
    fake = _FakeRun({"diff": (0, "@@ -0,0 +2,1 @@\n+    new_flag: bool = False\n")})
    result = doc_sync.rule_config_setting(tmp_path, "BASE", ["app/config.py"], run=fake)
    assert result.triggered and not result.ok
    assert ".env.example" in result.detail


def test_new_setting_with_env_example_passes(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "config.py").write_text(
        "class Settings(BaseSettings):\n    new_flag: bool = False\n", encoding="utf-8")
    fake = _FakeRun({"diff": (0, "@@ -0,0 +2,1 @@\n+    new_flag: bool = False\n")})
    result = doc_sync.rule_config_setting(
        tmp_path, "BASE", ["app/config.py", ".env.example"], run=fake)
    assert result.triggered and result.ok


def test_config_change_with_no_new_field_is_ok_and_does_not_require_env_example(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "config.py").write_text(
        "class Settings(BaseSettings):\n    new_flag: bool = False\n", encoding="utf-8")
    # The diff touched the file but added nothing inside the class range.
    fake = _FakeRun({"diff": (0, "@@ -10,0 +11,1 @@\n+# a comment, not a field\n")})
    result = doc_sync.rule_config_setting(tmp_path, "BASE", ["app/config.py"], run=fake)
    assert result.triggered and result.ok


# ------------------------------------------------------------- sealed_branch

def test_sealed_path_off_gate_branch_blocks():
    result = doc_sync.rule_sealed_branch([".github/workflows/verify.yml"], "feature/x")
    assert result.triggered and not result.ok


def test_sealed_path_on_gate_branch_passes():
    result = doc_sync.rule_sealed_branch([".github/workflows/verify.yml"], "claude/gate-doc-sync")
    assert result.triggered and result.ok


def test_sealed_path_on_bare_gate_prefix_branch_passes():
    result = doc_sync.rule_sealed_branch(["scripts/gate/required_checks.txt"], "gate/raise-floor")
    assert result.triggered and result.ok


def test_sealed_rule_skips_entirely_with_no_head_ref():
    result = doc_sync.rule_sealed_branch([".github/workflows/verify.yml"], None)
    assert not result.triggered


def test_branch_prefixes_match_protect_sealed():
    protect_sealed = _load("hooks_protect_sealed_t", HOOKS / "protect_sealed.py")
    assert doc_sync.ALLOWED_BRANCH_PREFIXES == protect_sealed.ALLOWED_BRANCH_PREFIXES, (
        "scripts/agent/check_doc_sync.py's ALLOWED_BRANCH_PREFIXES copy has drifted from "
        ".claude/hooks/protect_sealed.py's; update both together")


# ----------------------------------------------------------- migration_model

def test_new_migration_without_model_change_blocks():
    result = doc_sync.rule_migration_model(["alembic/versions/0200_x.py"])
    assert result.triggered and not result.ok


def test_new_migration_with_model_change_passes():
    result = doc_sync.rule_migration_model(["alembic/versions/0200_x.py", "app/db/models.py"])
    assert result.triggered and result.ok


def test_architecture_reminder_is_printed_but_never_fails():
    assert doc_sync.soft_architecture_reminder(["alembic/versions/0200_x.py"]) is not None
    assert doc_sync.soft_architecture_reminder(["README.md"]) is None
    # The rule itself has no "ok=False" path driven by this -- it is a bare
    # string, never a StepResult, so it cannot fail the job by construction.


# --------------------------------------------------------------------- no-op

def test_unrelated_diff_is_a_no_op_with_zero_subprocess_calls(tmp_path):
    fake = _FakeRun()
    results = doc_sync.run_rules(
        tmp_path, ["README.md", "docs/features/whatever.md"], "BASE", None, run=fake)
    assert not any(r.triggered for r in results)
    assert all(r.ok for r in results)
    assert fake.calls == [], "an untouched category must not shell out at all"


# --------------------------------------------------------------- end-to-end

def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "base")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "feature/x")
    return repo, base_sha


def test_cli_blocks_a_bare_migration_as_a_real_subprocess(tmp_path):
    """One true end-to-end invocation, for the cheapest rule (no app import,
    no git-diff-U0 field parsing): a real `python3 check_doc_sync.py`
    process, real argv, real exit code -- the class of bug GAP-GATE-04 shows
    can hide behind a green run made only of direct Python calls.
    """
    repo, base_sha = _init_repo(tmp_path)
    (repo / "alembic" / "versions").mkdir(parents=True)
    (repo / "alembic" / "versions" / "0200_x.py").write_text("# rev\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add migration, no model change")

    env = {**os.environ, "BASE_SHA": base_sha}
    proc = subprocess.run(
        [sys.executable, str(AGENT / "check_doc_sync.py"), "--base", base_sha],
        cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "migration_model" in proc.stdout
    assert "FAILED" in proc.stdout


def test_cli_passes_when_the_model_change_rides_along(tmp_path):
    repo, base_sha = _init_repo(tmp_path)
    (repo / "alembic" / "versions").mkdir(parents=True)
    (repo / "alembic" / "versions" / "0200_x.py").write_text("# rev\n", encoding="utf-8")
    (repo / "app" / "db").mkdir(parents=True)
    (repo / "app" / "db" / "models.py").write_text("# model\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add migration with matching model change")

    env = {**os.environ, "BASE_SHA": base_sha}
    proc = subprocess.run(
        [sys.executable, str(AGENT / "check_doc_sync.py"), "--base", base_sha],
        cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PASSED" in proc.stdout
