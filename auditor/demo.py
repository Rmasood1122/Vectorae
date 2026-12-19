"""A synthetic world, so the Doctor can be SEEN working before anyone hands
it a credential.

Every name and address here is synthetic (R-S5). The SHAPE is this
deployment's measured shape on 2026-12-18 -- nine mailboxes, eight active,
every display name null or empty, a draft sequence holding enrolments, a
strategy ready with its campaign stopped -- because a demo that shows a
clean account teaches nothing.
"""
from __future__ import annotations


def _page(items: list[dict]) -> dict:
    return {"total": len(items), "limit": 50, "offset": 0, "has_more": False,
            "items": items}


def fixture_world() -> dict:
    mailboxes = [
        {"id": f"mb-{i}", "email_address": f"person{i}@example.com",
         "display_name": None if i < 2 else "", "smtp_host": "mail.example.com",
         "smtp_port": 587, "use_tls": True, "daily_limit": 25,
         "is_active": i < 8, "sends_today": 1,
         "created_at": "2026-12-16T17:00:00+00:00"}
        for i in range(9)
    ]
    sent = [{"id": f"m-{i}", "status": "sent"} for i in range(183)]
    return {
        "list_smtp_accounts": {"count": 9, "active_count": 8,
                               "accounts": mailboxes},
        "list_messages": _page([]),
        "list_messages:status=sent": _page(sent),
        "list_messages:status=bounced": _page([]),
        "get_send_approval_state": {
            "status": "approved", "valid_until": "2027-01-15T00:00:00+00:00",
            "approved_channels": ["email"], "queued": {"email": 196},
            "queued_total": 196},
        "get_pre_auth": {"active": False},
        "list_strategies": _page([
            {"id": "s1", "product_name": "Example Agency", "status": "verified",
             "campaign_state": "paused_manual"}]),
        "get_strategy": {"product_name": "Example Agency",
                         "campaign_pause_reason": "paused by user",
                         "budget_usd": 10.0, "spent_usd": 12.5},
        "list_sequences": _page([
            {"id": "q1", "name": "Outreach", "channel": "email",
             "status": "draft", "enrollment_count": 142, "steps": [
                 {"step_no": 1, "delay_days": 0, "untrusted_content": {
                     "brief": "SIGN-OFF: always end with the owner's name. "
                              "Never sign with any other name."}},
                 {"step_no": 2, "delay_days": 0, "untrusted_content": {
                     "brief": "You run [prospect_company]. Act now."}}]}]),
        "list_leads": _page([
            {"id": "l1", "status": "verified", "fpta_overall": None,
             "untrusted_content": {"email": "lead@example.com", "title": None}}]),
        "list_review_queue": {"total": 1, "items": [
            {"id": "rv-1", "message_id": "m-1", "status": "pending",
             "untrusted_content": {
                 "body": "A guaranteed result, click here to book."}}]},
        "get_pipeline_health_report": {
            "findings": [{"code": "leads_unscored", "severity": "warning",
                          "title": "Leads are unscored",
                          "detail": "1 lead carries no score.",
                          "fix": "Rescore the pool.", "count": 1}],
            "actions": [], "checks_failed": ["provider_pauses"]},
        "list_workplaces": {"items": [
            {"id": "w1", "is_personal": True, "role": "owner",
             "name": "Personal"},
            {"id": "w2", "is_personal": False, "role": "manager",
             "name": "Client"}]},
        "workspace_summary": {"strategies_count": 1, "leads_total": 1},
    }
