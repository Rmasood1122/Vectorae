"""Connector write tools (Phase 3): create_strategy, pause_campaign,
resume_campaign -- and list_products, which create_strategy needs.

What must hold: each is destructive and needs leadpilot:write (HTTP 403
scope challenge otherwise); each goes through the same service as the web
app's route, so a plan limit, a rate limit or a deliverability block refuses
it with the same detail the route gives; another account's strategy is "not
found" and untouched; every call is audited with actor_channel="mcp" and
the OAuth client id.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db import models as m
from tests.mcp.conftest import call_tool, data, error_text, list_tools, mcp_token

WRITE_TOOLS = {"create_strategy", "pause_campaign", "resume_campaign",
               "set_lead_status", "delete_sequence",
               "resume_lead_verification", "rescore_leads_fpta"}
WRITE = "leadpilot:read leadpilot:write"
MCP_HEADERS = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "MCP-Protocol-Version": "2025-11-25"}


@pytest.fixture()
def pipelines(monkeypatch, enqueued):
    """Pipeline enqueues are recorded, never sent to Celery."""
    from app.workers import tasks as worker_tasks

    monkeypatch.setattr(worker_tasks.run_pipeline, "delay",
                        lambda strategy_id: enqueued.append(strategy_id), raising=False)
    return enqueued


def _audit_rows(db, action):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent)
                      .where(m.SecurityAuditEvent.action == action)).scalars().all()


def _http_call(client, token, name, arguments):
    return client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
                       json={"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                             "params": {"name": name, "arguments": arguments}})


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------


def test_write_tools_are_destructive_and_titled(world):
    tools = {t.name: t for t in list_tools(world.me).tools}
    assert WRITE_TOOLS <= set(tools)
    for name in WRITE_TOOLS:
        annotations = tools[name].annotations
        assert tools[name].title and annotations.title == tools[name].title
        assert annotations.destructive_hint is True, name
        assert annotations.read_only_hint is False, name
    assert tools["list_products"].annotations.read_only_hint is True
    # v2: approve_send, decline_send, get_send_approval_state now exist.
    # This guard refuses any tool whose NAME says it schedules something,
    # except the ones deliberately added. REQUIREMENT CHANGED 2026-12-06
    # (R-G2/M-62 both want this said out loud, not absorbed): until today the
    # connector could not put anything on a clock at all, and the only
    # exception was `reschedule_messages`, which only moves messages that
    # already exist. `set_auto_run_schedule` / `clear_auto_run_schedule` give
    # it a real one -- a DAILY unattended run_outbound at a local time
    # (docs/features/auto-run-schedule.md) -- so they are named here rather
    # than the assertion being dropped. Its teeth are unchanged: a fourth
    # tool with "schedule" in its name still fails here.
    SCHEDULING_TOOLS = {"reschedule_messages", "set_auto_run_schedule",
                        "clear_auto_run_schedule"}
    assert not {n for n in tools if "schedule" in n and n not in SCHEDULING_TOOLS}


# ---------------------------------------------------------------------------
# list_products
# ---------------------------------------------------------------------------


def test_list_products_is_tenant_scoped(world):
    out = data(call_tool(world.me, "list_products"))
    assert [p["id"] for p in out["items"]] == [str(world.mine.product.id)]
    assert out["items"][0]["strategies"] == 1
    other = data(call_tool(world.other, "list_products"))
    assert [p["id"] for p in other["items"]] == [str(world.theirs.product.id)]
    assert "limit" in error_text(call_tool(world.me, "list_products", {"limit": 51}))


# ---------------------------------------------------------------------------
# create_strategy
# ---------------------------------------------------------------------------


def test_create_strategy_creates_and_enqueues(world, pipelines, db_session):
    out = data(call_tool(world.me, "create_strategy",
                         {"product_id": str(world.mine.product.id), "max_budget_usd": 5},
                         scope=WRITE))
    assert out["flow_type"] == "no_clients" and out["status"] == "pending"
    assert out["budget_usd"] == 5.0
    assert pipelines == [out["id"]]
    row = db_session.get(m.Strategy, __import__("uuid").UUID(out["id"]))
    assert row is not None and row.product_id == world.mine.product.id
    rows = _audit_rows(db_session, "mcp.create_strategy")
    assert len(rows) == 1
    assert rows[0].details_json == {"actor_channel": "mcp", "oauth_client_id": "test-client",
                                    "outcome": "created"}
    assert rows[0].user_id == world.me.id and str(rows[0].target_id) == out["id"]


def test_create_strategy_invalid_input(world, pipelines):
    assert "product_id must be a Vectorae id" in error_text(
        call_tool(world.me, "create_strategy", {"product_id": "x"}, scope=WRITE))
    assert "flow_type" in error_text(call_tool(
        world.me, "create_strategy",
        {"product_id": str(world.mine.product.id), "flow_type": "both"}, scope=WRITE))
    # Flow 1 needs past clients: the route's own 422 text.
    text = error_text(call_tool(
        world.me, "create_strategy",
        {"product_id": str(world.mine.product.id), "flow_type": "with_clients"}, scope=WRITE))
    assert "requires at least one past client" in text
    assert pipelines == []


def test_create_strategy_on_another_accounts_product_is_not_found(world, pipelines, db_session):
    text = error_text(call_tool(world.me, "create_strategy",
                                {"product_id": str(world.theirs.product.id)}, scope=WRITE))
    assert "product not found" in text
    assert pipelines == []
    assert db_session.execute(select(m.Strategy).where(
        m.Strategy.product_id == world.theirs.product.id)).scalars().all() == \
        [world.theirs.strategy]
    rows = _audit_rows(db_session, "mcp.create_strategy")
    assert [r.details_json["outcome"] for r in rows] == ["refused_404"]


def test_plan_limit_gives_the_same_error_as_the_http_route(client, world, pipelines,
                                                          db_session):
    from app.core.plans import PLANS

    limit = PLANS[world.me.plan.value if hasattr(world.me.plan, "value") else world.me.plan][
        "max_strategies"]
    assert limit > 0
    for _ in range(limit - 1):           # world.mine already has one strategy
        db_session.add(m.Strategy(product_id=world.mine.product.id,
                                  flow_type=m.FlowType.NO_CLIENTS))
    db_session.commit()

    route = client.post(f"/products/{world.mine.product.id}/strategies", json={})
    assert route.status_code == 402
    detail = route.json()["detail"]
    assert detail["error"] == "plan_limit_exceeded"

    text = error_text(call_tool(world.me, "create_strategy",
                                {"product_id": str(world.mine.product.id)}, scope=WRITE))
    # The SDK frames a tool error as "Error executing tool <name>: <detail>".
    assert text.endswith(": " + detail["message"])
    assert pipelines == []
    rows = _audit_rows(db_session, "mcp.create_strategy")
    assert rows[-1].details_json["outcome"] == "refused_402"


def test_rate_limit_is_shared_with_the_web_app(client, world, pipelines, monkeypatch,
                                               fake_redis):
    from app.core.config import settings as core_settings

    monkeypatch.setattr("app.core.redis_client.get_sync_redis", lambda: fake_redis)
    monkeypatch.setattr(core_settings, "RATE_LIMIT_STRATEGIES", 1)
    first = client.post(f"/products/{world.mine.product.id}/strategies", json={})
    assert first.status_code == 202
    text = error_text(call_tool(world.me, "create_strategy",
                                {"product_id": str(world.mine.product.id)}, scope=WRITE))
    assert "rate limit exceeded" in text and "retry_after=" in text
    assert len(pipelines) == 1


def test_create_strategy_without_write_scope_is_refused(world, pipelines):
    text = error_text(call_tool(world.me, "create_strategy",
                                {"product_id": str(world.mine.product.id)}))
    assert "leadpilot:write" in text
    assert pipelines == []


def test_http_scope_challenge_for_a_read_only_token(client, world, pipelines):
    r = _http_call(client, mcp_token(world.me), "create_strategy",
                   {"product_id": str(world.mine.product.id)})
    assert r.status_code == 403
    header = r.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in header
    assert 'scope="leadpilot:read leadpilot:write"' in header
    assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"' \
        in header
    assert pipelines == []
    # A read tool with the same token is unaffected, and a write token passes.
    assert _http_call(client, mcp_token(world.me), "list_products", {}).status_code == 200
    ok = _http_call(client, mcp_token(world.me, scope=WRITE), "create_strategy",
                    {"product_id": str(world.mine.product.id)})
    assert ok.status_code == 200 and ok.json()["result"]["isError"] is False


# ---------------------------------------------------------------------------
# pause / resume
# ---------------------------------------------------------------------------


def test_pause_then_resume(world, db_session, monkeypatch):
    from app.workers import notification_tasks

    events = []
    monkeypatch.setattr(notification_tasks, "enqueue_event",
                        lambda *a, **k: events.append((a, k)))
    sid = str(world.mine.strategy.id)
    out = data(call_tool(world.me, "pause_campaign", {"strategy_id": sid}, scope=WRITE))
    assert out["campaign_state"] == "paused_manual"
    db_session.expire_all()
    assert db_session.get(m.Strategy, world.mine.strategy.id).campaign_state == "paused_manual"
    assert events and events[0][0][1] == "campaign_paused"     # same webhook as the route

    out = data(call_tool(world.me, "resume_campaign", {"strategy_id": sid}, scope=WRITE))
    assert out["campaign_state"] == "active"
    db_session.expire_all()
    assert db_session.get(m.Strategy, world.mine.strategy.id).campaign_state == "active"
    assert [r.details_json["outcome"] for r in _audit_rows(db_session, "mcp.pause_campaign")] \
        == ["paused"]
    assert [r.details_json["outcome"] for r in _audit_rows(db_session, "mcp.resume_campaign")] \
        == ["resumed"]


def test_resume_blocked_by_the_preflight_gives_the_routes_409_detail(client, world,
                                                                      monkeypatch, db_session):
    from app.services import deliverability_autopilot

    monkeypatch.setattr(deliverability_autopilot, "launch_block",
                        lambda db, strategy, action: "SPF record missing for example.com")
    route = client.post(f"/strategies/{world.mine.strategy.id}/campaign/resume")
    assert route.status_code == 409
    text = error_text(call_tool(world.me, "resume_campaign",
                                {"strategy_id": str(world.mine.strategy.id)}, scope=WRITE))
    assert text.endswith(": " + route.json()["detail"])
    assert _audit_rows(db_session, "mcp.resume_campaign")[-1].details_json["outcome"] == \
        "refused_409"


@pytest.mark.parametrize("tool", ["pause_campaign", "resume_campaign"])
def test_another_accounts_campaign_is_not_found_and_untouched(world, db_session, tool):
    theirs = world.theirs.strategy
    theirs.campaign_state = "paused_manual"
    db_session.commit()
    text = error_text(call_tool(world.me, tool, {"strategy_id": str(theirs.id)}, scope=WRITE))
    assert "strategy not found" in text
    db_session.expire_all()
    assert db_session.get(m.Strategy, theirs.id).campaign_state == "paused_manual"


@pytest.mark.parametrize("tool,args", [
    ("pause_campaign", {"strategy_id": "nope"}),
    ("resume_campaign", {}),
])
def test_invalid_input(world, tool, args):
    text = error_text(call_tool(world.me, tool, args, scope=WRITE))
    assert "strategy_id" in text


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
def test_suspended_account_is_refused(world, db_session, pipelines, tool):
    world.me.is_suspended = True
    db_session.commit()
    args = {"create_strategy": {"product_id": str(world.mine.product.id)},
            "set_lead_status": {"lead_id": str(world.mine.leads[0].id),
                                "status": "dropped"},
            "delete_sequence": {"sequence_id": str(world.mine.sequence.id)},
            }.get(tool, {"strategy_id": str(world.mine.strategy.id)})
    assert "account suspended" in error_text(call_tool(world.me, tool, args, scope=WRITE))
    db_session.expire_all()
    assert db_session.get(m.Strategy, world.mine.strategy.id).campaign_state == "active"
    assert pipelines == []


# ---------------------------------------------------------------------------
# set_lead_status (GAP-LV-04). Added after the #270 review: the tool shipped
# with no test of its own and a comment in test_read_tools.py claiming tests
# here that did not exist. These are the five behaviours that claim made.
# ---------------------------------------------------------------------------


def _enroll(db, lead, sequence):
    """One LIVE enrollment, so a drop has something to stop."""
    row = m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                               status=m.EnrollmentStatus.ACTIVE, current_step=1)
    db.add(row)
    db.commit()
    return row


def test_set_lead_status_drops_a_lead_and_persists_it(world, db_session):
    lead = world.mine.leads[0]
    out = data(call_tool(world.me, "set_lead_status",
                         {"lead_id": str(lead.id), "status": "dropped"}, scope=WRITE))

    assert out["moved"] is True
    assert (out["previous_status"], out["status"]) == ("verified", "dropped")
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED, (
        "the tool depends on audit() committing; if it stops, this fails")


def test_a_connector_drop_is_counted_as_an_authorised_removal(world, db_session):
    """The #270 Major: the connector's stop reason must categorise the same
    way the kanban's does.

    `sequence_completion.categorize()` reports anything outside its vocabulary
    as an UNAUTHORISED drop. The tool used to pass its own default
    ("mcp_set_lead_status") or the model's free text straight into
    stop_for_status, which overrides status_stop_reason(), so a deliberate
    removal through the connector landed in that bucket while the identical
    move through PATCH /leads/{id} landed in `lead_removed`. The service this
    tool shares with the web app then gave the two surfaces different answers,
    which is the whole thing it exists to prevent.
    """
    from app.services import sequence_completion

    lead = world.mine.leads[0]
    enrollment = _enroll(db_session, lead, world.mine.sequence)

    data(call_tool(world.me, "set_lead_status",
                   {"lead_id": str(lead.id), "status": "dropped",
                    "reason": "wrong company, outside the US-only scope"}, scope=WRITE))

    db_session.expire_all()
    stored = db_session.get(m.SequenceEnrollment, enrollment.id).stop_reason
    assert sequence_completion.categorize(stored) == sequence_completion.LEAD_REMOVED, (
        f"stored reason {stored!r} categorises as "
        f"{sequence_completion.categorize(stored)}, so a deliberate removal is "
        f"reported as an unauthorised drop")
    assert sequence_completion.categorize(stored) in sequence_completion.AUTHORISED


def test_the_model_s_free_text_never_reaches_the_stored_stop_reason(world, db_session):
    """Lead PII in a reason would end up in completion reports (R-S5 spirit)."""
    lead = world.mine.leads[0]
    enrollment = _enroll(db_session, lead, world.mine.sequence)
    secret = "Jane Doe jane@acme.example said stop"

    data(call_tool(world.me, "set_lead_status",
                   {"lead_id": str(lead.id), "status": "dropped", "reason": secret},
                   scope=WRITE))

    db_session.expire_all()
    stored = db_session.get(m.SequenceEnrollment, enrollment.id).stop_reason
    assert secret not in stored
    assert "jane@acme.example" not in stored
    # ...but the operator's reason is still recoverable, in the audit trail.
    detail = _audit_rows(db_session, "mcp.set_lead_status")[-1].details_json["detail"]
    assert secret[:40] in detail


def test_setting_the_same_status_is_a_no_op_not_an_error(world, db_session):
    lead = world.mine.leads[0]
    out = data(call_tool(world.me, "set_lead_status",
                         {"lead_id": str(lead.id), "status": "verified"}, scope=WRITE))
    assert out["moved"] is False
    assert _audit_rows(db_session, "mcp.set_lead_status")[-1].details_json["outcome"] == \
        "unchanged"


def test_a_bulk_imported_lead_can_be_manually_verified_through_the_connector(
        world, db_session):
    """docs/features/bulk-import-manual-verify.md: the one new move
    set_lead_status gains, through the same lead_status.set_status every
    other caller shares -- EMAIL_FOUND -> DROPPED was the only option before
    this (see the disallowed-move test below, same shape with "verified")."""
    lead = m.Lead(strategy_id=world.mine.strategy.id, source="bulk_import",
                  email="imported@example.com", status=m.LeadStatus.EMAIL_FOUND)
    db_session.add(lead)
    db_session.commit()

    out = data(call_tool(world.me, "set_lead_status",
                         {"lead_id": str(lead.id), "status": "verified"}, scope=WRITE))

    assert out["moved"] is True
    assert (out["previous_status"], out["status"]) == ("email_found", "verified")
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED


def test_a_sourced_leads_email_found_cannot_be_force_verified_the_same_way(
        world, db_session):
    """The allowance is keyed on Lead.source, not status: an identical
    EMAIL_FOUND lead from the strategy's own sourcing pipeline gets none of
    it -- GAP-LV-16/17's title and geography gates stand for that lead."""
    lead = m.Lead(strategy_id=world.mine.strategy.id, source="apollo",
                  email="sourced@example.com", status=m.LeadStatus.EMAIL_FOUND)
    db_session.add(lead)
    db_session.commit()

    text = error_text(call_tool(world.me, "set_lead_status",
                                {"lead_id": str(lead.id), "status": "verified"},
                                scope=WRITE))

    assert "cannot move a lead from email_found to verified" in text
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.EMAIL_FOUND


def test_a_disallowed_move_is_refused_audited_and_changes_nothing(world, db_session):
    lead = world.mine.leads[0]
    text = error_text(call_tool(world.me, "set_lead_status",
                                {"lead_id": str(lead.id), "status": "closed_won"},
                                scope=WRITE))
    assert "cannot move a lead from verified to closed_won" in text
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED
    assert _audit_rows(db_session, "mcp.set_lead_status")[-1].details_json["outcome"] == \
        "refused", "CONN-AUDIT: a refusal must be visible, not silent"


def test_an_unknown_status_lists_the_valid_values(world):
    """A real lead_id, so the status error is what comes back and not the
    id parse error that is raised first."""
    text = error_text(call_tool(world.me, "set_lead_status",
                                {"lead_id": str(world.mine.leads[0].id),
                                 "status": "banana"}, scope=WRITE))
    assert "banana" in text and "dropped" in text and "verified" in text


def test_another_accounts_lead_is_not_found_and_untouched(world, db_session):
    theirs = world.theirs.leads[0]
    text = error_text(call_tool(world.me, "set_lead_status",
                                {"lead_id": str(theirs.id), "status": "dropped"},
                                scope=WRITE))
    assert "lead not found" in text, "R-C4: another tenant's id is a 404"
    db_session.expire_all()
    assert db_session.get(m.Lead, theirs.id).status is m.LeadStatus.VERIFIED


# ---------------------------------------------------------------------------
# delete_sequence (GAP-LV-06). The #270 review's Major 2 was that a new write
# tool shipped with no test of its own; these exist so that does not repeat.
# ---------------------------------------------------------------------------


def _sent_message(db, sequence, lead):
    from datetime import datetime, timezone

    row = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                    channel=m.ChannelType.EMAIL, step_no=1, template="brief",
                    subject="Hi", body="body", status=m.MessageStatus.SENT,
                    sent_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
    db.add(row)
    db.commit()
    return row


def test_delete_sequence_removes_it_and_is_audited(world, db_session):
    sequence_id = world.mine.sequence.id
    # the fixture's messages are SENT, which the guard refuses -- this case is
    # about an ordinary removable cadence, so give it one of its own.
    fresh = m.Sequence(strategy_id=world.mine.strategy.id,
                       channel=m.ChannelType.EMAIL, name="Duplicate Outreach",
                       status=m.SequenceStatus.ACTIVE)
    db_session.add(fresh)
    db_session.commit()

    out = data(call_tool(world.me, "delete_sequence",
                         {"sequence_id": str(fresh.id)}, scope=WRITE))

    assert out["name"] == "Duplicate Outreach"
    db_session.expunge_all()
    left = db_session.execute(
        select(m.Sequence.id).where(m.Sequence.id == fresh.id)).all()
    assert left == [], (
        "the tool depends on audit() committing; if it stops, this fails")
    assert db_session.get(m.Sequence, sequence_id) is not None, "only one went"
    assert _audit_rows(db_session, "mcp.delete_sequence")[-1].details_json["outcome"] \
        == "deleted"


def test_a_sequence_that_has_sent_is_refused_and_audited(world, db_session):
    """The guard that protects the record of what was mailed."""
    sequence = world.mine.sequence
    _sent_message(db_session, sequence, world.mine.leads[0])

    text = error_text(call_tool(world.me, "delete_sequence",
                                {"sequence_id": str(sequence.id)}, scope=WRITE))

    assert "already sent" in text and "Pause it instead" in text
    db_session.expire_all()
    assert db_session.get(m.Sequence, sequence.id) is not None
    assert _audit_rows(db_session, "mcp.delete_sequence")[-1].details_json["outcome"] \
        == "refused", "CONN-AUDIT: a refusal must be visible, not silent"


def test_another_accounts_sequence_is_not_found_and_untouched(world, db_session):
    theirs = world.theirs.sequence
    text = error_text(call_tool(world.me, "delete_sequence",
                                {"sequence_id": str(theirs.id)}, scope=WRITE))
    # _owned_sequence resolves the sequence, then its STRATEGY against the
    # caller, so the refusal names the strategy. Either way it is a not-found
    # that leaks nothing and changes nothing (R-C4).
    assert "not found" in text, "R-C4: another tenant's id must be a 404"
    db_session.expire_all()
    assert db_session.get(m.Sequence, theirs.id) is not None


def test_a_malformed_id_is_rejected(world):
    text = error_text(call_tool(world.me, "delete_sequence",
                                {"sequence_id": "nope"}, scope=WRITE))
    assert "sequence_id" in text


def test_list_sequences_returns_newest_first_with_created_at(world, db_session):
    """Without an order_by the rows came back in arbitrary order, so "delete
    the older duplicates, keep the newest" was not answerable from the API."""
    from datetime import datetime, timezone

    for n, when in ((1, datetime(2026, 11, 1, tzinfo=timezone.utc)),
                    (2, datetime(2026, 11, 20, tzinfo=timezone.utc))):
        row = m.Sequence(strategy_id=world.mine.strategy.id,
                         channel=m.ChannelType.EMAIL, name=f"Outreach {n}",
                         status=m.SequenceStatus.ACTIVE)
        db_session.add(row)
        db_session.commit()
        db_session.query(m.Sequence).filter(m.Sequence.id == row.id).update(
            {"created_at": when}, synchronize_session=False)
        db_session.commit()

    out = data(call_tool(world.me, "list_sequences",
                         {"strategy_id": str(world.mine.strategy.id)}))

    names = [i["name"] for i in out["items"]]
    assert names.index("Outreach 2") < names.index("Outreach 1"), "newest first"
    assert all(i["created_at"] for i in out["items"])
