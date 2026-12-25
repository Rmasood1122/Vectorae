"""scripts/gate/local_ci.py and `safe_merge --local-ci`.

Production scenario: from 2026-12-23 GitHub refused to start any job (billing),
so every check read "failure" without running, and PRs were merged past red
checks. These tests pin the two halves of the replacement: the runner executes
the workflow's own steps and fails closed, and safe_merge accepts its record
only for jobs GitHub never started. Offline: git and bash only.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"gate_{name}_for_local_ci", ROOT / "scripts" / "gate" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through it
    spec.loader.exec_module(module)
    return module


local_ci, safe_merge = _load("local_ci"), _load("safe_merge")
REPO, HEAD, MASTER = "Owner/Repo", "a" * 40, "c" * 40
REQUIRED = safe_merge.load_required_checks()


# --------------------------------------------------------------- safe_merge

def _blocked_world() -> dict:
    """GitHub as it answers while billing is blocked: every job failed, unstarted."""
    names = [*REQUIRED, "claude-ai-review"]
    world = {
        f"repos/{REPO}/pulls/7": {
            "state": "open", "draft": False, "mergeable": True, "merged_at": None,
            "title": "Add thing", "head": {"sha": HEAD}, "base": {"ref": "master"}},
        f"repos/{REPO}/compare/master...{HEAD}": {"behind_by": 0},
        f"repos/{REPO}/commits/master": {"sha": MASTER},
        f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100": {"check_runs": [
            {"id": i, "name": name, "status": "completed", "conclusion": "failure",
             "app": {"slug": "github-actions"}} for i, name in enumerate(names)]},
        f"repos/{REPO}/commits/{HEAD}/status": {"statuses": []},
    }
    for i in range(len(names)):
        world[f"repos/{REPO}/actions/jobs/{i}"] = {"runner_id": 0, "steps": []}
    return world


def _record(**changes) -> dict:
    return {"head_sha": HEAD, "base_sha": MASTER,
            "jobs": {name: {"conclusion": "success"} for name in REQUIRED}, **changes}


class FakeApi:
    def __init__(self, world: dict) -> None:
        self.world, self.puts = world, []

    def get(self, path: str):
        latest = path.removesuffix("&filter=all")
        if path != latest and path not in self.world:  # no re-runs: both lists agree
            runs = self.world[latest]["check_runs"]
            return {"total_count": len(runs), "check_runs": copy.deepcopy(runs)}
        return copy.deepcopy(self.world[path])

    def put(self, path: str, fields: dict):
        self.puts.append((path, fields))
        return {"sha": "b" * 40}


def _merge(world: dict, record: dict | None, *flags: str) -> tuple[int, list]:
    api = FakeApi(world)
    code = safe_merge.main(["7", "--repo", REPO, *flags], api=api, sleep=lambda s: None,
                           local_record=lambda sha: record)
    return code, api.puts


def test_unstarted_jobs_merge_on_a_full_local_pass_and_the_commit_says_so():
    code, puts = _merge(_blocked_world(), _record(), "--local-ci")
    assert code == 0
    assert puts[0][1]["sha"] == HEAD
    assert all(name in puts[0][1]["commit_message"] for name in REQUIRED)


def test_without_the_flag_a_local_pass_changes_nothing():
    assert _merge(_blocked_world(), _record()) == (1, [])


def test_dry_run_with_local_ci_never_merges():
    assert _merge(_blocked_world(), _record(), "--local-ci", "--dry-run") == (0, [])


@pytest.mark.parametrize("job", [
    {"runner_id": 12, "steps": [{"name": "Gate", "conclusion": "failure"}]},
    {"runner_id": 0, "steps": [{"name": "Gate"}]},
    {"runner_id": 12, "steps": []},
    {},
])
def test_a_job_that_ran_and_failed_on_github_is_never_outvoted(job):
    world = _blocked_world()
    world[f"repos/{REPO}/actions/jobs/0"] = job
    assert _merge(world, _record(), "--local-ci") == (1, [])


def test_one_real_failure_among_unstarted_duplicates_is_refused():
    world = _blocked_world()
    runs = world[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100"]["check_runs"]
    runs.append({**runs[0], "id": 99})
    world[f"repos/{REPO}/actions/jobs/99"] = {"runner_id": 3, "steps": [{"name": "x"}]}
    assert _merge(world, _record(), "--local-ci") == (1, [])


def _history(world: dict, runs: list, total: int) -> None:
    world[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&filter=all"] = {
        "total_count": total, "check_runs": runs}


def test_an_unstarted_rerun_does_not_hide_an_earlier_real_failure():
    world = _blocked_world()
    runs = world[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100"]["check_runs"]
    _history(world, [*runs, {**runs[0], "id": 99}], len(runs) + 1)
    world[f"repos/{REPO}/actions/jobs/99"] = {"runner_id": 3, "steps": [{"name": "Gate"}]}
    assert _merge(world, _record(), "--local-ci") == (1, [])


def test_a_history_too_long_to_read_is_an_error():
    world = _blocked_world()
    runs = world[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100"]["check_runs"]
    _history(world, runs, 101)
    assert _merge(world, _record(), "--local-ci") == (2, [])


@pytest.mark.parametrize("record", [
    None,
    {},
    _record(head_sha="d" * 40),
    _record(base_sha="d" * 40),
    _record(jobs={}),
    _record(jobs={**_record()["jobs"], "gate": {"conclusion": "failure"}}),
], ids=["none", "empty", "other-head", "master-moved", "no-jobs", "one-failed"])
def test_a_local_record_that_does_not_prove_this_merge_is_refused(record):
    assert _merge(_blocked_world(), record, "--local-ci") == (1, [])


@pytest.mark.parametrize("change", [
    {"status": "in_progress", "conclusion": None},
    {"conclusion": "cancelled"},
    {"app": {"slug": "vercel"}},
])
def test_only_an_unstarted_actions_failure_can_be_replaced(change):
    world = _blocked_world()
    world[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100"]["check_runs"][0].update(change)
    assert _merge(world, _record(), "--local-ci") == (1, [])


def test_a_required_check_missing_from_github_is_still_refused():
    world = _blocked_world()
    world[f"repos/{REPO}/commits/{HEAD}/check-runs?per_page=100"]["check_runs"].pop(0)
    assert _merge(world, _record(), "--local-ci") == (1, [])


@pytest.mark.parametrize("path,change", [
    (f"repos/{REPO}/pulls/7", {"draft": True}),
    (f"repos/{REPO}/pulls/7", {"mergeable": False}),
    (f"repos/{REPO}/compare/master...{HEAD}", {"behind_by": 1}),
    (f"repos/{REPO}/commits/{HEAD}/status",
     {"statuses": [{"context": "Vercel", "state": "failure"}]}),
])
def test_every_other_merge_rule_still_applies(path, change):
    world = _blocked_world()
    world[path].update(change)
    assert _merge(world, _record(), "--local-ci") == (1, [])


# ----------------------------------------------------------------- local_ci

def test_the_real_workflows_load_for_every_required_check():
    """A workflow edit this runner cannot execute fails here, not on merge day."""
    jobs = local_ci.load_jobs(ROOT, REQUIRED)
    assert [job.name for job in jobs] == REQUIRED
    for job in jobs:
        runner = local_ci.JobRunner(job, root=ROOT, work=Path("/unused"), log=Path("/unused"),
                                    head=HEAD, base=MASTER, branch="b")
        runner.context.update({f"env.{k}": str(v) for k, v in job.env.items()})
        assert local_ci.condition(job.spec.get("if"), runner.context, failed=False)
        for step in job.spec["steps"]:
            local_ci.condition(step.get("if"), runner.context, failed=False)
            for text in (step.get("run", ""), *(step.get("env") or {}).values(),
                         *(step.get("with") or {}).values()):
                assert "${{" not in local_ci.substitute(text, runner.context)


@pytest.mark.parametrize("expression", [
    "secrets.TOKEN == 'x'", "contains('a', 'b')", "github.actor", "'a' ==", "('a'", "'a' 'b'"])
def test_an_unknown_expression_is_an_error_not_a_guess(expression):
    with pytest.raises(local_ci.Unsupported):
        local_ci.evaluate(expression, {})


def test_a_failed_step_stops_later_steps_except_always():
    assert local_ci.condition(None, {}, failed=False)
    assert not local_ci.condition(None, {}, failed=True)
    assert not local_ci.condition("'a' == 'a'", {}, failed=True)
    assert local_ci.condition("always()", {}, failed=True)


SCOPED = """
on: pull_request
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: {minutes}
    steps:
      - uses: actions/checkout@v4
      - name: Scope
        id: scope
        run: |
          if git diff --name-only "${{{{ github.event.pull_request.base.sha }}}}" HEAD | grep -q '^{area}'; then
            echo "run=true" >> "$GITHUB_OUTPUT"
          else
            echo "run=false" >> "$GITHUB_OUTPUT"
          fi
      - name: Test
        if: steps.scope.outputs.run == 'true'
        run: |
          {body}
"""


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    return subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def make_repo(tmp_path, monkeypatch):
    def build(body: str, *, area: str = "app/", minutes: float = 1) -> Path:
        origin, repo = tmp_path / "origin.git", tmp_path / "repo"
        _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=master", str(origin))
        _git(tmp_path, "init", "--quiet", "--initial-branch=master", str(repo))
        _git(repo, "remote", "add", "origin", str(origin))
        for name, text in {
            "scripts/gate/required_checks.txt": "check  # the only one\n",
            ".github/workflows/ci.yml": SCOPED.format(body=body, area=area, minutes=minutes),
        }.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "base")
        _git(repo, "push", "--quiet", "origin", "master")
        _git(repo, "switch", "--quiet", "-c", "work")
        (repo / "app").mkdir()
        (repo / "app" / "x.txt").write_text("committed\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "--quiet", "-m", "change")
        monkeypatch.chdir(repo)
        return repo
    return build


def _job(repo: Path) -> dict:
    record = local_ci.read_record(repo, _git(repo, "rev-parse", "HEAD"))
    assert record["base_sha"] == _git(repo, "rev-parse", "origin/master")
    return record["jobs"]["check"]


def test_a_passing_job_is_recorded_where_safe_merge_reads_it(make_repo):
    repo = make_repo('test "$(cat app/x.txt)" = committed')
    assert local_ci.main([]) == 0
    assert _job(repo)["conclusion"] == "success"
    head = _git(repo, "rev-parse", "HEAD")
    assert safe_merge.load_local_record(head) == local_ci.read_record(repo, head)


def test_a_failing_step_fails_the_job_and_replaces_an_earlier_pass(make_repo):
    repo = make_repo("false\n          echo not-reached")
    head, base = _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "origin/master")
    local_ci.save_results(repo, head, base, [local_ci.JobResult("check", "success")])
    assert local_ci.main([]) == 1
    assert _job(repo)["conclusion"] == "failure"


def test_an_untouched_area_is_skipped_by_the_jobs_own_scope_step(make_repo):
    repo = make_repo("false", area="frontend/")
    assert local_ci.main([]) == 0
    assert {"name": "Test", "result": "skipped"} in _job(repo)["steps"]


def test_a_shell_setting_of_the_developer_does_not_reach_the_job(make_repo, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")
    make_repo('test -z "$PYTEST_ADDOPTS"')
    assert local_ci.main([]) == 0


def test_a_hung_job_is_killed_and_fails(make_repo, monkeypatch):
    monkeypatch.setattr(local_ci, "TIMEOUT_FACTOR", 1)
    repo = make_repo("sleep 300", minutes=0.02)
    assert local_ci.main([]) == 1
    assert _job(repo)["steps"][-1]["result"] == 124


def test_uncommitted_changes_are_refused(make_repo):
    repo = make_repo("true")
    (repo / "app" / "x.txt").write_text("edited\n", encoding="utf-8")
    assert local_ci.main([]) == 2


def test_a_branch_behind_master_is_refused(make_repo):
    repo = make_repo("true")
    _git(repo, "switch", "--quiet", "master")
    _git(repo, "commit", "--quiet", "--allow-empty", "-m", "newer")
    _git(repo, "push", "--quiet", "origin", "master")
    _git(repo, "switch", "--quiet", "work")
    assert local_ci.main([]) == 2


def test_results_from_before_master_moved_are_dropped(make_repo):
    repo = make_repo("true")
    local_ci.save_results(repo, HEAD, "old", [local_ci.JobResult("a", "success")])
    record = local_ci.save_results(repo, HEAD, "new", [local_ci.JobResult("b", "success")])
    assert list(record["jobs"]) == ["b"]
    assert json.loads(local_ci.record_path(repo, HEAD).read_text())["base_sha"] == "new"


@pytest.mark.parametrize("line", ["continue-on-error: true", "shell: python"])
def test_a_workflow_key_the_runner_does_not_know_is_an_error(make_repo, line):
    repo = make_repo("true")
    path = repo / ".github/workflows/ci.yml"
    path.write_text(path.read_text().replace("      - name: Test\n", f"      - name: Test\n        {line}\n"))
    with pytest.raises(local_ci.Unsupported):
        local_ci.load_jobs(repo, ["check"])
