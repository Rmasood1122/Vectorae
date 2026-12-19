"""The read-only boundary.

Four barriers, because in this repository a property resting on one
mechanism is one PR from being untrue: M-89 -- `reschedule_messages`, a tool
that MOVES A SEND QUEUE, was callable with a read-scoped token, because the
write-tool union in app/mcp/server.py is hand-written per module and that
module was missing from it. GAP-OUT-16 found a second module missing from
the same union.
"""
from __future__ import annotations

import io
import tokenize

import pytest

from auditor import readonly as ro


class TestTheAllowlistIsEnumerated:
    def test_a_tool_on_NEITHER_list_is_refused(self):
        """Fail closed, and this is the property that matters: a tool added
        to Vectorae tomorrow is unknown to this file, and unknown must not
        mean allowed. The first version of this suite only tried
        run_outbound -- which is on the DENYLIST -- so deleting the
        allowlist branch entirely left all 74 tests green. Caught by
        sabotage, not by review."""
        with pytest.raises(ro.NotReadOnly) as exc:
            ro.guard("a_tool_shipped_next_week")
        assert "on no list" in str(exc.value)

    def test_a_denied_tool_is_refused_by_the_denylist_branch(self):
        with pytest.raises(ro.NotReadOnly):
            ro.guard("run_outbound")

    def test_every_allowlisted_tool_is_refused_if_also_denied(self):
        """A name on both lists is a mistake, and it must fail closed."""
        assert not (set(ro.ALLOWLIST) & set(ro.DENYLIST))

    @pytest.mark.parametrize("tool", sorted(ro.ALLOWLIST))
    def test_allowlisted_tools_pass(self, tool):
        ro.guard(tool)

    @pytest.mark.parametrize("tool", sorted(ro.DENYLIST))
    def test_denylisted_tools_are_refused_with_a_reason(self, tool):
        with pytest.raises(ro.NotReadOnly) as exc:
            ro.guard(tool)
        assert ro.DENYLIST[tool] in str(exc.value)


class TestTheTrapsThatLookHarmless:
    def test_test_smtp_account_is_denied(self):
        """Sends nothing, and still must never be called: it opens a live
        SMTP connection and AUTHENTICATES. Repeated failed logins are
        exactly what retires a mailbox (M-71) and what providers count
        toward abuse."""
        with pytest.raises(ro.NotReadOnly):
            ro.guard("test_smtp_account")

    def test_set_auto_run_schedule_is_denied(self):
        """The most dangerous name on the list: besides arming a daily
        unattended pipeline run, it silently creates a 30-day send
        PRE-AUTHORIZATION as a side effect its own description does not
        mention. One call turns a quiet account into a month of unattended
        mail."""
        with pytest.raises(ro.NotReadOnly) as exc:
            ro.guard("set_auto_run_schedule")
        assert "pre-auth" in str(exc.value).lower()

    def test_update_icp_is_denied_even_though_it_is_the_only_way_to_read_an_icp(self):
        """Reading the ICP through it DESTROYS the thing being audited."""
        with pytest.raises(ro.NotReadOnly):
            ro.guard("update_icp")

    def test_list_workplaces_is_flagged_not_silently_trusted(self):
        """Annotated read-only, but workspaces.memberships ->
        personal_workspace CREATES AND COMMITS a Workspace row on first
        use. No spend, idempotent after the first call -- but it is a
        write, so it is declared rather than assumed."""
        assert "list_workplaces" in ro.WRITES_ON_FIRST_USE
        ro.guard("list_workplaces")                       # allowed
        with pytest.raises(ro.NotReadOnly):
            ro.guard("list_workplaces", strict=True)      # and refusable


class TestDefaultArgumentsAreNotASafetyBoundary:
    @pytest.mark.parametrize("tool", ["recover_leads", "apply_pipeline_health_fix"])
    def test_a_tool_whose_dry_run_default_is_true_is_still_denied(self, tool):
        """dry_run=True spends nothing; dry_run=false spends real money. A
        read-only auditor must not depend on an argument default."""
        with pytest.raises(ro.NotReadOnly) as exc:
            ro.guard(tool)
        assert "default" in str(exc.value).lower()


class TestNoWriteVerbInTheModuleGraph:
    def test_the_auditor_never_imports_the_writing_doctor(self):
        """app/services/doctor_fixes.py applies fixes and its autofix setting
        defaults ON. The most likely future change is not malice -- it is
        someone noticing there is already a POST /doctor/fix and 'finishing
        the job'."""
        import pathlib
        for path in pathlib.Path("auditor").rglob("*.py"):
            src = path.read_text()
            assert "doctor_fixes" not in src, path
            assert "doctor_actions" not in src, path

    #: The one module that legitimately writes -- to the AUDITOR's OWN
    #: tables, never to Vectorae. Scoped out of the scan below, and pinned
    #: separately by the two tests after it.
    #:
    #: The first version of this test scanned every module and so went red
    #: the moment persistence shipped. The requirement it meant to express
    #: is "nothing in this package writes to VECTORAE", not "nothing in this
    #: package writes" -- a store that cannot write cannot persist a
    #: finding, and without persistence nothing self-resolves across real
    #: time (R-G2, M-62: the changed requirement, named).
    OWN_STORE = {"persist.py"}

    def test_no_module_that_touches_vectorae_names_a_write_verb(self):
        """Read as CODE via tokenize, never as text: the comments in this
        package necessarily NAME the things they forbid, and the first
        version of a check like this false-positived on its own comment
        (M-86, the research-claim guard)."""
        import pathlib
        banned = {"post", "put", "patch", "delete", "commit", "add_all"}
        scanned = 0
        for path in pathlib.Path("auditor").rglob("*.py"):
            if path.name in self.OWN_STORE:
                continue
            scanned += 1
            names = {
                tok.string.lower()
                for tok in tokenize.tokenize(io.BytesIO(path.read_bytes()).readline)
                if tok.type == tokenize.NAME
            }
            assert not (names & banned), (path, sorted(names & banned))
        assert scanned >= 10, f"only {scanned} modules scanned; the scope is wrong"

    def test_the_store_writes_ONLY_to_its_own_tables(self):
        """Its scope is its own three tables. A write naming anything else
        is a write into Vectorae, which is the thing this package may never
        do."""
        import pathlib
        import re

        from auditor import persist
        src = pathlib.Path("auditor/persist.py").read_text()
        own = set(persist.METADATA.tables)
        for table in re.findall(r"\b(auditor_[a-z_]+)\b", src):
            assert table in own, table
        assert own == {"auditor_findings", "auditor_sweeps", "auditor_check_runs",
                       "auditor_authorizations", "auditor_fix_attempts"}

    def test_the_store_imports_no_vectorae_model(self):
        import pathlib
        src = pathlib.Path("auditor/persist.py").read_text()
        for forbidden in ("from app.", "import app.", "app.db"):
            assert forbidden not in src, forbidden
