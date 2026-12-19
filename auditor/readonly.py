"""The read-only boundary: barrier 2 of four.

Barrier 1 is a credential the SERVER refuses writes to -- the only one that
does not depend on this code being correct. It is not sufficient alone:
M-89 records that ``reschedule_messages``, a tool that moves a send queue,
was callable with a read-scoped token because the write-tool union in
``app/mcp/server.py`` is hand-written per module and that module was missing
from it; GAP-OUT-16 found a second module missing from the same union. A
read scope is only as good as the hand-written list behind it.

So this enumerates both sides. A name on neither list is refused, because a
tool added to Vectorae tomorrow is unknown to this file and unknown must
not mean allowed.
"""
from __future__ import annotations


class NotReadOnly(Exception):
    """The auditor tried to call something it may not call."""


#: The ONLY tools a sweep may call. Verified read-only by reading each
#: tool's service: none makes a paid provider call or a model call.
ALLOWLIST = frozenset({
    "get_pipeline_health_report",   # the whole in-repo Doctor, pre-computed
    "list_strategies", "get_strategy", "get_pipeline_status", "list_products",
    "list_leads", "get_lead", "get_claim_verification",
    "list_sequences", "list_messages", "get_message",
    "list_review_queue", "get_send_approval_state", "get_pre_auth",
    "list_smtp_accounts", "get_attribution_summary",
    "list_workplaces",
    "list_sequences_in_workspace", "get_leads_in_workspace",
    "list_messages_in_workspace", "workspace_summary",
    "search", "fetch",
})

#: Annotated read-only and NOT purely read-only. Allowed, because the four
#: workspace tools need its workspace_id, but declared rather than assumed,
#: and refusable with ``strict=True``.
WRITES_ON_FIRST_USE = {
    "list_workplaces": (
        "workspaces.memberships -> personal_workspace creates and commits a "
        "Workspace + WorkspaceMember row on first use. No spend, idempotent "
        "after the first call -- but it is a write."
    ),
}

#: Denied, each with the reason, because a list without reasons is a list
#: somebody edits.
DENYLIST = {
    # -- spends money -------------------------------------------------
    "run_outbound": "starts a paid sourcing batch, enrols leads and dispatches due messages -- mails real people",
    "run_outbound_in_workspace": "same as run_outbound, in another workspace",
    "source_dataset_leads": "runs extract_icp_criteria, a model call, then starts a lead chain",
    "rescore_leads": "one model call per lead, up to 5000",
    "rescore_leads_fpta": "one model call per lead; its own docstring says SPENDS MONEY",
    "recover_leads": "dry_run=True is only a default; dry_run=false re-runs find-emails and verify (paid)",
    "resume_lead_verification": "one verifier credit per lead, and not idempotent past the heartbeat window",
    "apply_pipeline_health_fix": "dry_run=True is only a default; dry_run=false costs the same provider and model calls as the web button",
    "create_strategy": "starts an AI research pipeline against the budget",
    # -- causes a real send, or arms one ------------------------------
    "approve_message": "releases mail to the next burst",
    "bulk_approve_messages": "releases mail in bulk",
    "reject_message": "cancels mail and can stop an enrolment for good",
    "approve_send": "flips today's channel gate",
    "decline_send": "flips today's channel gate",
    "create_pre_auth": "up to 30 days of unattended approval",
    "cancel_pre_auth": "changes the approval record",
    "enroll_leads_in_sequence": "schedules first-step messages",
    "enroll_leads_in_sequence_cross_workspace": "schedules first-step messages",
    "approve_sequence": "DRAFT -> ACTIVE; messages generate immediately",
    "activate_sequence_in_workspace": "DRAFT -> ACTIVE; messages generate immediately",
    "append_sequence_steps": "its own description says CAUSES SENDS",
    "reschedule_messages": "rewrites scheduled_at on every pending message; its own description says COSTS MONEY",
    "set_auto_run_schedule": "arms a daily unattended pipeline run AND silently creates a 30-day send pre-auth its description does not mention",
    "clear_auto_run_schedule": "a state change, and it does NOT undo that pre-auth",
    # -- mutates state without spend ----------------------------------
    "pause_campaign": "a state change",
    "resume_campaign": "re-arms sending",
    "pause_sequence": "a state change",
    "resume_sequence": "releases held mail",
    "update_icp": "REPLACES the ICP override -- reading an ICP through it destroys the thing being audited",
    "update_spend_cap": "changes a safety limit",
    "create_sequence": "a state change",
    "delete_sequence": "a state change",
    "update_step_brief": "a state change",
    "remove_sequence_step": "a state change",
    "reorder_sequence_steps": "a state change",
    "set_lead_status": "a state change",
    "unenroll_lead": "a state change",
    "add_smtp_account": "a state change",
    "update_smtp_account_status": "a state change",
    "delete_smtp_account": "erases the stored password irreversibly",
    "test_smtp_account": "opens a live SMTP connection and AUTHENTICATES; repeated failed logins retire a mailbox (M-71) and count toward abuse",
}


def guard(tool: str, *, strict: bool = False) -> None:
    """Raise unless ``tool`` may be called. Unknown names are refused."""
    reason = DENYLIST.get(tool)
    if reason is not None:
        raise NotReadOnly(f"{tool} is denied: {reason}")
    if tool not in ALLOWLIST:
        raise NotReadOnly(
            f"{tool} is on no list; an unknown tool is refused, because a tool "
            f"added to Vectorae tomorrow is unknown to this file")
    if strict and tool in WRITES_ON_FIRST_USE:
        raise NotReadOnly(f"{tool} is allowed but writes on first use: "
                          f"{WRITES_ON_FIRST_USE[tool]}")
