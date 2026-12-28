#!/usr/bin/env python3
"""local_ci: run the required CI jobs here when GitHub Actions cannot run them.

WHY THIS EXISTS
---------------
GitHub refuses to start any job once the account's Actions budget is spent or a
payment fails. Every required check then reads "failure" without having run, so
safe_merge refuses everything and people merge past red checks in the web UI.
That is how 11 failing tests reached master on 2026-12-23.

WHAT IT DOES
------------
It reads the jobs named in scripts/gate/required_checks.txt out of
.github/workflows/*.yml and runs their own `run:` steps, as a pull_request
event would. There is no second copy of the checks to drift from CI. Each job
gets a fresh clone of the exact HEAD commit, its own Python virtualenv, and the
service containers the workflow declares.

It fails closed: a workflow key, action or expression it does not understand is
an error, never a skipped step. A job whose own Scope step says "not touched"
passes, exactly as it does on GitHub.

The result is written to <git-common-dir>/leadpilot-gate/local-ci/<sha>.json.
safe_merge reads it only with --local-ci, only for the same head and the same
master commit, and only for checks GitHub never started. The record lives in
this clone, so run and merge from the same one. It is a guard against mistakes,
not against someone who edits the file by hand.

USAGE
-----
    scripts/gate/local_ci.sh                       # every required job
    scripts/gate/local_ci.sh --jobs verify-image   # re-run some; others are kept
    scripts/gate/local_ci.sh --list                # what would run

Needs: git, bash, the Python and Node versions the workflows name, network
access to the package registries, and Docker for jobs that use it. Exit codes:
0 every required job passed, 1 a job failed, 2 could not run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASE_REF = "origin/master"
# Local machines are often slower than GitHub's; a hung job must still end.
TIMEOUT_FACTOR = 3
SERVICE_WAIT_SECONDS = 120

JOB_KEYS = {"name", "if", "runs-on", "timeout-minutes", "services", "env", "defaults", "steps"}
STEP_KEYS = {"name", "id", "if", "uses", "with", "env", "run", "working-directory"}
SERVICE_KEYS = {"image", "env", "ports", "options"}
# Only these variables reach a job: CI starts clean, so a setting in the
# developer's shell must not decide a result.
KEEP_ENV = re.compile(
    r"^(PATH|HOME|USER|LANG|LC_.*|TERM|DOCKER_.*|RUSTUP_HOME|CARGO_HOME"
    r"|(HTTPS?|NO|ALL)_PROXY|SSL_CERT_(FILE|DIR)|REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE"
    r"|PIP_CERT|NODE_EXTRA_CA_CERTS|CARGO_HTTP_CAINFO|GIT_SSL_CAINFO)$", re.IGNORECASE)


class Unsupported(RuntimeError):
    """The workflow uses something this runner does not implement."""


# ---------------------------------------------------------------- expressions

_TOKEN = re.compile(r"\s*(?:(\|\||&&|==|!=|\(|\))|'([^']*)'|([A-Za-z_][\w.\-]*))")


def evaluate(expression: str, context: dict[str, Any]) -> Any:
    """The small part of GitHub's expression language the workflows use."""
    tokens: list[tuple[str, str]] = []
    pos, text = 0, expression.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match:
            raise Unsupported(f"expression {expression!r}")
        op, literal, name = match.groups()
        tokens.append(("op", op) if op else ("str", literal) if literal is not None else ("name", name))
        pos = match.end()

    def peek(value: str) -> bool:
        return bool(tokens) and tokens[0] == ("op", value)

    def atom() -> Any:
        if not tokens:
            raise Unsupported(f"expression {expression!r}")
        kind, value = tokens.pop(0)
        if kind == "str":
            return value
        if (kind, value) == ("op", "("):
            inner = either()
            if not peek(")"):
                raise Unsupported(f"expression {expression!r}")
            tokens.pop(0)
            return inner
        if kind != "name":
            raise Unsupported(f"expression {expression!r}")
        if value in ("true", "false"):
            return value == "true"
        if value == "always" and peek("("):
            tokens.pop(0)
            if not peek(")"):
                raise Unsupported(f"expression {expression!r}")
            tokens.pop(0)
            return True
        if value.startswith("vars."):
            return ""  # no repository variables locally: the workflow's default applies
        if value not in context:
            raise Unsupported(f"unknown value {value!r} in {expression!r}")
        return context[value]

    def compare() -> Any:
        left = atom()
        while peek("==") or peek("!="):
            op = tokens.pop(0)[1]
            left = (left == atom()) == (op == "==")
        return left

    def both() -> Any:
        left = compare()
        while peek("&&"):
            tokens.pop(0)
            right = compare()
            left = left and right
        return left

    def either() -> Any:
        left = both()
        while peek("||"):
            tokens.pop(0)
            right = both()
            left = left or right
        return left

    result = either()
    if tokens:
        raise Unsupported(f"expression {expression!r}")
    return result


def substitute(text: Any, context: dict[str, Any]) -> str:
    def value(match: re.Match[str]) -> str:
        result = evaluate(match.group(1), context)
        return str(result).lower() if isinstance(result, bool) else str(result)
    return re.sub(r"\$\{\{(.*?)\}\}", value, str(text))


def condition(raw: Any, context: dict[str, Any], failed: bool) -> bool:
    """A step's `if`. Without always(), GitHub adds an implicit success()."""
    if raw is None:
        return not failed
    text = str(raw).strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    wanted = bool(evaluate(text, context))
    return wanted and (not failed or "always()" in text)


# ------------------------------------------------------------------ workflows

@dataclass
class Job:
    name: str
    workflow: str
    spec: dict[str, Any]
    env: dict[str, Any]


def _known(keys: Any, allowed: set[str], where: str) -> None:
    extra = set(keys) - allowed
    if extra:
        raise Unsupported(f"{where} uses {', '.join(sorted(map(str, extra)))}")


def load_jobs(root: Path, required: list[str]) -> list[Job]:
    import yaml  # project dependency

    found: dict[str, Job] = {}
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_id, spec in (data.get("jobs") or {}).items():
            name = str(spec.get("name", job_id))
            if name not in required:
                continue
            if name in found:
                raise Unsupported(f"job {name} is defined twice")
            _known(spec, JOB_KEYS, f"job {name}")
            for step in spec["steps"]:
                _known(step, STEP_KEYS, f"a step of {name}")
            for service in (spec.get("services") or {}).values():
                _known(service, SERVICE_KEYS, f"a service of {name}")
            found[name] = Job(name, path.name, spec, data.get("env") or {})
    missing = [name for name in required if name not in found]
    if missing:
        raise Unsupported(f"no workflow defines required job(s): {', '.join(missing)}")
    return [found[name] for name in required]


# -------------------------------------------------------------------- running

@dataclass
class JobResult:
    name: str
    conclusion: str = "failure"
    seconds: int = 0
    log: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


class JobRunner:
    def __init__(self, job: Job, *, root: Path, work: Path, log: Path,
                 head: str, base: str, branch: str) -> None:
        self.job, self.root, self.work, self.log_path = job, root, work, log
        self.head, self.base, self.branch = head, base, branch
        self.repo = work / "repo"
        self.path_prefix: list[str] = []
        self.containers: list[str] = []
        self.services_started = False
        self.context: dict[str, Any] = {
            "github.event_name": "pull_request",
            "github.sha": head,
            "github.head_ref": branch,
            "github.event.before": "",
            "github.event.pull_request.base.sha": base,
            "github.event.pull_request.draft": False,
        }
        for step in job.spec["steps"]:
            if "id" in step:
                self.context[f"steps.{step['id']}.outputs.run"] = ""

    def run(self) -> JobResult:
        result, started = JobResult(self.job.name, log=str(self.log_path)), time.monotonic()
        limit = float(self.job.spec.get("timeout-minutes", 30)) * 60 * TIMEOUT_FACTOR
        self.deadline = started + limit
        with self.log_path.open("w", encoding="utf-8") as self.log:
            try:
                self._clone()
                self.context.update({f"env.{k}": v for k, v in self._job_env().items()})
                if not condition(self.job.spec.get("if"), self.context, failed=False):
                    raise Unsupported(f"job {self.job.name} would not run on a pull request")
                failed = False
                for number, step in enumerate(self.job.spec["steps"], 1):
                    label = str(step.get("name") or step.get("uses") or f"step {number}")
                    if not condition(step.get("if"), self.context, failed):
                        result.steps.append({"name": label, "result": "skipped"})
                        continue
                    self.log.write(f"\n##### {label}\n")
                    self.log.flush()
                    code = self._step(step)
                    result.steps.append({"name": label, "result": code})
                    failed = failed or code != 0
                result.conclusion = "failure" if failed else "success"
            except (Unsupported, RuntimeError, OSError, subprocess.SubprocessError) as exc:
                self.log.write(f"\nlocal_ci: ERROR: {exc}\n")
                result.steps.append({"name": f"could not run: {exc}", "result": 1})
                result.conclusion = "failure"
            finally:
                for name in self.containers:
                    subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, check=False)
        result.seconds = int(time.monotonic() - started)
        return result

    def _job_env(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        for source in (self.job.env, self.job.spec.get("env") or {}):
            merged.update({k: substitute(v, self.context) for k, v in source.items()})
        return merged

    def _clone(self) -> None:
        """A clean clone of the commit, like actions/checkout with full history."""
        _git(self.root, "clone", "--quiet", "--shared", "--no-checkout", str(self.root), str(self.repo))
        _git(self.repo, "checkout", "--quiet", "--detach", self.head)
        _git(self.repo, "update-ref", "refs/remotes/" + BASE_REF, self.base)
        for name in ("temp", "files"):
            (self.work / name).mkdir()

    def _env(self, step: dict[str, Any]) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if KEEP_ENV.match(k)}
        files = self.work / "files"
        env.update({
            "CI": "true", "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_SHA": self.head, "GITHUB_HEAD_REF": self.branch, "GITHUB_BASE_REF": "master",
            "GITHUB_WORKSPACE": str(self.repo), "RUNNER_TEMP": str(self.work / "temp"),
            "GITHUB_OUTPUT": str(files / "output"), "GITHUB_STEP_SUMMARY": str(files / "summary"),
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        })
        env.update(self._job_env())
        env.update({k: substitute(v, self.context) for k, v in (step.get("env") or {}).items()})
        env["PATH"] = os.pathsep.join([*self.path_prefix, env.get("PATH", os.defpath)])
        return env

    def _step(self, step: dict[str, Any]) -> int:
        if "uses" in step:
            return self._action(step)
        if step.get("id") != "scope":
            self._start_services()
        defaults = (self.job.spec.get("defaults") or {}).get("run") or {}
        _known(defaults, {"working-directory"}, f"defaults of {self.job.name}")
        folder = step.get("working-directory", defaults.get("working-directory", "."))
        script = self.work / "files" / "step.sh"
        script.write_text(substitute(step["run"], self.context), encoding="utf-8")
        output = self.work / "files" / "output"
        output.write_text("", encoding="utf-8")
        code = self._command(["bash", "-e", str(script)], self.repo / folder, self._env(step))
        if "id" in step:
            for line in output.read_text(encoding="utf-8").splitlines():
                key, sep, value = line.partition("=")
                if not sep or "<<" in key:
                    raise Unsupported(f"output line {line!r}")
                self.context[f"steps.{step['id']}.outputs.{key}"] = value
        return code

    def _action(self, step: dict[str, Any]) -> int:
        action, options = str(step["uses"]).split("@", 1)[0], step.get("with") or {}
        if action == "actions/checkout":
            _known(options, {"fetch-depth"}, action)
            return 0  # done by _clone
        if action == "actions/upload-artifact":
            self.log.write("artifact upload has no local equivalent: nothing to do\n")
            return 0
        if action == "actions/setup-python":
            _known(options, {"python-version", "cache"}, action)
            version = substitute(options["python-version"], self.context)
            python = shutil.which(f"python{version}")
            if not python:
                raise RuntimeError(f"python{version} is not installed")
            self.path_prefix.insert(0, str(self.work / "venv" / "bin"))
            return self._command([python, "-m", "venv", str(self.work / "venv")],
                                 self.repo, self._env(step))
        if action == "actions/setup-node":
            _known(options, {"node-version", "cache", "cache-dependency-path"}, action)
            want = substitute(options["node-version"], self.context)
            have = subprocess.run(["node", "--version"], capture_output=True, text=True,
                                  check=False).stdout.strip()
            if have.lstrip("v").split(".")[0] != want.split(".")[0]:
                raise RuntimeError(f"Node {want} is needed, found {have or 'none'}")
            return 0
        raise Unsupported(f"action {action}")

    def _command(self, command: list[str], cwd: Path, env: dict[str, str]) -> int:
        """Exit code read directly, never through a pipe. The whole process
        group is killed at the deadline, so no test worker outlives its job."""
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            return process.wait(timeout=max(1.0, self.deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            self.log.write("\nlocal_ci: job timed out\n")
            return 124
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()

    def _start_services(self) -> None:
        """Started on the first real step, so a job out of scope needs no Docker."""
        if self.services_started:
            return
        self.services_started = True
        for key, spec in (self.job.spec.get("services") or {}).items():
            name = f"local-ci-{self.head[:8]}-{os.getpid()}-{key}"
            command = ["docker", "run", "--detach", "--name", name]
            for var, value in (spec.get("env") or {}).items():
                command += ["--env", f"{var}={value}"]
            for port in spec.get("ports") or []:
                command += ["--publish", f"127.0.0.1:{port}"]
            command += [*shlex.split(spec.get("options") or ""), spec["image"]]
            self.containers.append(name)
            done = subprocess.run(command, capture_output=True, text=True, check=False)
            if done.returncode != 0:
                raise RuntimeError(f"service {key} did not start: {done.stderr.strip()[-400:]}")
        for name in self.containers:
            self._wait_healthy(name)

    def _wait_healthy(self, name: str) -> None:
        template = "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}"
        end = time.monotonic() + SERVICE_WAIT_SECONDS
        while time.monotonic() < end:
            state = subprocess.run(["docker", "inspect", "--format", template, name],
                                   capture_output=True, text=True, check=False).stdout.strip()
            if state in ("healthy", "running"):
                return
            time.sleep(1)
        raise RuntimeError(f"service container {name} never became healthy")


# --------------------------------------------------------------------- record

def record_path(root: Path, head: str) -> Path:
    common = Path(_git(root, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = root / common
    return common / "leadpilot-gate" / "local-ci" / f"{head}.json"


def read_record(root: Path, head: str) -> dict[str, Any] | None:
    try:
        data = json.loads(record_path(root, head).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_results(root: Path, head: str, base: str, results: list[JobResult]) -> dict[str, Any]:
    """Merge into the record for this head, dropping it if master has moved."""
    record = read_record(root, head)
    if record is None or record.get("base_sha") != base:
        record = {"head_sha": head, "base_sha": base, "jobs": {}}
    for result in results:
        record["jobs"][result.name] = {
            "conclusion": result.conclusion, "seconds": result.seconds, "steps": result.steps,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    path = record_path(root, head)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def required_checks(root: Path) -> list[str]:
    lines = (root / "scripts" / "gate" / "required_checks.txt").read_text(encoding="utf-8").splitlines()
    return [name for name in (line.split("#", 1)[0].strip() for line in lines) if name]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local_ci", description="Run the required CI jobs here.")
    parser.add_argument("--jobs", help="comma list of required jobs to run (default: all)")
    parser.add_argument("--parallel", type=int, default=2, help="jobs at a time (default 2)")
    parser.add_argument("--list", action="store_true", help="print the jobs and exit")
    args = parser.parse_args(argv)
    try:
        root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel"))
        required = required_checks(root)
        jobs = load_jobs(root, required)
        if args.jobs:
            wanted = [name.strip() for name in args.jobs.split(",")]
            unknown = [name for name in wanted if name not in required]
            if unknown:
                raise RuntimeError(f"not a required job: {', '.join(unknown)}")
            jobs = [job for job in jobs if job.name in wanted]
        if args.list:
            for job in jobs:
                print(f"{job.name}  ({job.workflow})")
            return 0
        if _git(root, "status", "--porcelain"):
            raise RuntimeError("the working tree has uncommitted changes; commit first")
        _git(root, "fetch", "--quiet", "origin", "master")
        head, base = _git(root, "rev-parse", "HEAD"), _git(root, "rev-parse", BASE_REF)
        if _git(root, "merge-base", head, base) != base:
            raise RuntimeError("this branch does not contain the latest master; merge it in first")
        branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    except (RuntimeError, Unsupported, OSError) as exc:
        print(f"local_ci: ERROR: {exc}", file=sys.stderr)
        return 2

    logs = record_path(root, head).parent / f"{head[:12]}-logs"
    logs.mkdir(parents=True, exist_ok=True)
    print(f"local_ci: {head[:7]} against master {base[:7]}; logs in {logs}", flush=True)
    # ignore_cleanup_errors: containers can leave files a non-root user cannot delete.
    with tempfile.TemporaryDirectory(prefix="local-ci-", ignore_cleanup_errors=True) as tmp:
        def one(job: Job) -> JobResult:
            work = Path(tmp) / job.name
            work.mkdir()
            result = JobRunner(job, root=root, work=work, log=logs / f"{job.name}.log",
                               head=head, base=base, branch=branch).run()
            print(f"  [{'PASS' if result.conclusion == 'success' else 'FAIL'}] "
                  f"{result.name:<24} {result.seconds:5}s", flush=True)
            for step in result.steps:
                if step["result"] not in (0, "skipped"):
                    print(f"         {step['name']}: exit {step['result']}", flush=True)
            shutil.rmtree(work, ignore_errors=True)
            return result

        with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
            results = list(pool.map(one, jobs))

    record = save_results(root, head, base, results)
    not_green = [name for name in required
                 if record["jobs"].get(name, {}).get("conclusion") != "success"]
    if not_green:
        print(f"local_ci: NOT GREEN: {', '.join(not_green)}")
        return 1
    print("local_ci: every required job passed. Merge with: scripts/gate/safe_merge.sh <PR> --local-ci")
    return 0


if __name__ == "__main__":
    sys.exit(main())
