"""Security audit log -- who did what to an account, and when.

record() ADDS a row and never commits: the caller commits it in the same
transaction as the action it describes, so a deletion and the record of it land
together or not at all. For a REFUSED action (wrong password) the caller commits
the record on its own before raising, because there is no action to share a
transaction with and the attempt is exactly what must not be lost.

The same event is also written to the application log, so it is greppable even
where nobody queries the table -- without the IP address, which stays in the
table only (docs/features/gdpr-erasure.md).
"""

from __future__ import annotations

import logging
import uuid

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.rate_limiting import client_ip
from app.db.models import SecurityAuditEvent

logger = logging.getLogger(__name__)

STRATEGY_DELETED = "strategy.deleted"
# Local business mode (docs/features/local-business-mode.md).
PRODUCT_BUSINESS_TYPE_CHANGED = "product.business_type_changed"
CUSTOMERS_IMPORTED = "customers.imported"
STRATEGY_DELETE_DENIED = "strategy.delete_denied"
STRATEGY_PASSES_OVERRIDDEN = "strategy.passes_overridden"
STRATEGY_PASSES_OVERRIDE_DENIED = "strategy.passes_override_denied"
# Autopilot launch (docs/features/autopilot-launch.md): the per-strategy opt-in
# and its lawful-basis confirmation, and turning it off.
AUTOPILOT_OPT_IN = "autopilot.opt_in"
AUTOPILOT_OPT_OUT = "autopilot.opt_out"
# Voice twin (docs/features/voice-twin.md): the owner's biometric consent,
# its revocation, the account switches, the pause after a disclosure incident
# and a live takeover.
VOICE_CLONE_CONSENTED = "voice_clone.consented"
VOICE_CLONE_REVOKED = "voice_clone.revoked"
VOICE_TWIN_SETTINGS_CHANGED = "voice_twin.settings_changed"
VOICE_TWIN_PAUSED = "voice_twin.paused"
VOICE_TWIN_RESUMED = "voice_twin.resumed"
VOICE_TWIN_TAKEOVER = "voice_twin.takeover"
# Review fix M3: a provider voice whose delete failed after an account
# erasure (operator alert) and its eventual deletion.
VOICE_CLONE_DELETE_PENDING = "voice_clone.delete_pending"
VOICE_CLONE_PROVIDER_DELETED = "voice_clone.provider_deleted"
VOICE_TWIN_NUMBER_ASSIGNED = "voice_twin.number_assigned"
LINKEDIN_NETWORK_IMPORTED = "linkedin_network.imported"
LINKEDIN_NETWORK_ERASED = "linkedin_network.erased"
# Email network: counts only (never names, addresses, subjects or bodies).
EMAIL_NETWORK_IMPORTED = "email_network.imported"
EMAIL_NETWORK_SCAN_STARTED = "email_network.gmail_scan_started"
EMAIL_NETWORK_ERASED = "email_network.erased"
EMAIL_NETWORK_ADDED_TO_CAMPAIGN = "email_network.added_to_campaign"
LINKEDIN_CONNECTIONS_TO_LEADS = "linkedin_network.connections_to_leads"
# Executive hold pause (docs/features/executive-hold-pause.md).
SEND_REVIEW_VIP_PAUSED = "send_review.vip_hold_paused"
SEND_REVIEW_VIP_RESUMED = "send_review.vip_hold_resumed"
AUTH_LOGOUT = "auth.logout"
AUTH_PASSWORD_CHANGED = "auth.password_changed"
AUTH_PASSWORD_RESET_REQUESTED = "auth.password_reset_requested"
AUTH_PASSWORD_RESET = "auth.password_reset"
AUTH_PASSWORD_RESET_REFUSED = "auth.password_reset_refused"
AUTH_REFRESH_REUSE = "auth.refresh_reuse_detected"
# Claude / ChatGPT connector (docs/features/mcp-connector.md): consent given or
# refused on the consent page, a connection revoked, and each write tool call
# (action "mcp.<tool>", details: actor_channel="mcp", oauth_client_id).
OAUTH_CONSENT_GRANTED = "oauth.consent_granted"
OAUTH_CONSENT_DENIED = "oauth.consent_denied"
OAUTH_CODE_REUSE = "oauth.code_reuse_detected"
OAUTH_TOKEN_REVOKED = "oauth.token_revoked"
MCP_TOOL_PREFIX = "mcp."
ACCOUNT_EXPORTED = "account.data_exported"
ACCOUNT_EXPORT_DENIED = "account.data_export_denied"
# GDPR Art. 17: the account erased itself (app/services/account_erasure.py).
# The ACCOUNT_DELETED row carries no IP, user agent or email -- see there.
ACCOUNT_DELETED = "account.deleted"
ACCOUNT_DELETE_DENIED = "account.delete_denied"
# Custom SMTP mailboxes (docs/features/inactive-mailboxes.md): one connected,
# one removed. A removal erases the stored password; the details never carry
# a password, a username or an address.
SMTP_ACCOUNT_ADDED = "smtp_account.added"
SMTP_ACCOUNT_REMOVED = "smtp_account.removed"
# Account security view (docs/features/account-security-view.md): a sign-in
# that worked, one that did not (coalesced per account, see
# app/services/account_security.py), a sign-in the person ended from the
# Security page, and a personal API key made or revoked. The details never
# carry a password, a token, a key or its prefix.
AUTH_SIGNED_IN = "auth.signed_in"
AUTH_SIGN_IN_FAILED = "auth.sign_in_failed"
AUTH_SESSION_REVOKED = "auth.session_revoked"
AUTH_OTHER_SESSIONS_REVOKED = "auth.other_sessions_revoked"
API_KEY_CREATED = "api_key.created"
API_KEY_REVOKED = "api_key.revoked"
# 2-step verification (docs/features/two-step-verification.md). The details
# never carry a code, a secret, a recovery code or a phone number: only the
# method's name, counts, and which of our own actions a step-up was for.
AUTH_TWO_STEP_METHOD_ENABLED = "auth.two_step_method_enabled"
AUTH_TWO_STEP_METHOD_DISABLED = "auth.two_step_method_disabled"
AUTH_TWO_STEP_DISABLED = "auth.two_step_disabled"
AUTH_TWO_STEP_PASSED = "auth.two_step_passed"
AUTH_TWO_STEP_FAILED = "auth.two_step_challenge_failed"
AUTH_TWO_STEP_RECOVERY_USED = "auth.two_step_recovery_code_used"
AUTH_TWO_STEP_RECOVERY_REGENERATED = "auth.two_step_recovery_regenerated"
AUTH_TWO_STEP_ADMIN_RESET = "auth.two_step_admin_reset"
AUTH_TWO_STEP_STEP_UP_PASSED = "auth.two_step_step_up_passed"
AUTH_TWO_STEP_STEP_UP_FAILED = "auth.two_step_step_up_failed"
AUTH_TWO_STEP_OTHERS_SIGNED_OUT = "auth.two_step_others_signed_out"


def record(db: Session, *, action: str, request: Request | None = None,
           user_id: uuid.UUID | None = None, owner_user_id: uuid.UUID | None = None,
           target_type: str | None = None, target_id=None,
           details: dict | None = None) -> SecurityAuditEvent:
    ip = (client_ip(request) or "")[:64] or None if request is not None else None
    agent = (request.headers.get("user-agent") or "")[:300] or None if request is not None else None
    event = SecurityAuditEvent(
        id=uuid.uuid4(), user_id=user_id, owner_user_id=owner_user_id or user_id,
        action=action, target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        ip=ip, user_agent=agent, details_json=details or None,
    )
    db.add(event)
    # No IP in the application log: the table row holds it (and an account
    # erasure scrubs it there), but a log line cannot be erased afterwards.
    logger.info("SECURITY AUDIT action=%s user=%s owner=%s target=%s:%s",
                action, user_id, event.owner_user_id, target_type, event.target_id)
    return event


# --------------------------------------------------------------------------
# Reading the log back to the person (GET /auth/activity)
# --------------------------------------------------------------------------
#
# One sentence per action constant above. tests/test_account_security.py
# iterates the constants, so adding an action without a sentence here fails by
# name. An action that is not in the table (an older row, a typo) is shown by
# its raw name rather than hidden.

ACTION_LABELS: dict[str, str] = {
    STRATEGY_DELETED: "A strategy was deleted",
    PRODUCT_BUSINESS_TYPE_CHANGED: "A product's business type was changed",
    CUSTOMERS_IMPORTED: "A customer list was imported",
    STRATEGY_DELETE_DENIED: "Deleting a strategy was refused (wrong password)",
    STRATEGY_PASSES_OVERRIDDEN: "A strategy's verification result was overridden",
    STRATEGY_PASSES_OVERRIDE_DENIED: "Overriding a strategy's verification result was refused",
    AUTOPILOT_OPT_IN: "Autopilot was switched on for a strategy",
    AUTOPILOT_OPT_OUT: "Autopilot was switched off for a strategy",
    VOICE_CLONE_CONSENTED: "Consent was given to clone your voice",
    VOICE_CLONE_REVOKED: "Voice clone consent was withdrawn",
    VOICE_TWIN_SETTINGS_CHANGED: "Voice twin settings were changed",
    VOICE_TWIN_PAUSED: "The voice twin was paused",
    VOICE_TWIN_RESUMED: "The voice twin was resumed",
    VOICE_TWIN_TAKEOVER: "A live call was taken over from the voice twin",
    VOICE_CLONE_DELETE_PENDING: "Deleting the cloned voice at the provider is pending",
    VOICE_CLONE_PROVIDER_DELETED: "The cloned voice was deleted at the provider",
    VOICE_TWIN_NUMBER_ASSIGNED: "A phone number was assigned to the voice twin",
    LINKEDIN_NETWORK_IMPORTED: "LinkedIn connections were imported",
    LINKEDIN_NETWORK_ERASED: "Imported LinkedIn connections were erased",
    EMAIL_NETWORK_IMPORTED: "Email contacts were imported",
    EMAIL_NETWORK_SCAN_STARTED: "A Gmail contact scan was started",
    EMAIL_NETWORK_ERASED: "Imported email contacts were erased",
    EMAIL_NETWORK_ADDED_TO_CAMPAIGN: "Email contacts were added to a campaign",
    LINKEDIN_CONNECTIONS_TO_LEADS: "LinkedIn connections were turned into leads",
    SEND_REVIEW_VIP_PAUSED: "Approval of emails to executives was paused",
    SEND_REVIEW_VIP_RESUMED: "Approval of emails to executives was switched back on",
    AUTH_LOGOUT: "Signed out",
    AUTH_PASSWORD_CHANGED: "Password changed; every device was signed out",
    AUTH_PASSWORD_RESET_REQUESTED: "A password reset link was requested",
    AUTH_PASSWORD_RESET: "Password reset from an emailed link; every device was signed out",
    AUTH_PASSWORD_RESET_REFUSED: "A password reset link was refused",
    AUTH_REFRESH_REUSE: "A sign-in was ended for safety: its sign-in token was used twice",
    OAUTH_CONSENT_GRANTED: "A connected assistant was given access to your account",
    OAUTH_CONSENT_DENIED: "A connected assistant was refused access to your account",
    OAUTH_CODE_REUSE: ("A connected assistant's sign-in was ended for safety: "
                       "its code was used twice"),
    OAUTH_TOKEN_REVOKED: "A connected assistant was disconnected",
    ACCOUNT_EXPORTED: "Your account data was exported",
    ACCOUNT_EXPORT_DENIED: "A data export was refused (wrong password)",
    ACCOUNT_DELETED: "The account was deleted",
    ACCOUNT_DELETE_DENIED: "Deleting the account was refused (wrong password)",
    SMTP_ACCOUNT_ADDED: "A sending mailbox was connected",
    SMTP_ACCOUNT_REMOVED: "A sending mailbox was removed",
    AUTH_SIGNED_IN: "Signed in",
    AUTH_SIGN_IN_FAILED: "A sign-in failed (wrong password)",
    AUTH_SESSION_REVOKED: "A sign-in was ended from the Security page",
    AUTH_OTHER_SESSIONS_REVOKED: "Every other sign-in was ended from the Security page",
    API_KEY_CREATED: "An API key was created",
    API_KEY_REVOKED: "An API key was revoked",
    AUTH_TWO_STEP_METHOD_ENABLED: "A 2-step verification method was switched on",
    AUTH_TWO_STEP_METHOD_DISABLED: "A 2-step verification method was removed",
    AUTH_TWO_STEP_DISABLED: "2-step verification was turned off",
    AUTH_TWO_STEP_PASSED: "The 2-step verification code was accepted at sign-in",
    AUTH_TWO_STEP_FAILED: "A wrong 2-step verification code was entered at sign-in",
    AUTH_TWO_STEP_RECOVERY_USED: "A 2-step recovery code was used",
    AUTH_TWO_STEP_RECOVERY_REGENERATED: "New 2-step recovery codes were created",
    AUTH_TWO_STEP_ADMIN_RESET: "An administrator turned off 2-step verification",
    AUTH_TWO_STEP_STEP_UP_PASSED: "A 2-step verification code was accepted for a sensitive action",
    AUTH_TWO_STEP_STEP_UP_FAILED: "A wrong 2-step verification code was entered for a sensitive action",
    AUTH_TWO_STEP_OTHERS_SIGNED_OUT: ("Every other device and connected app was signed out "
                                      "because 2-step verification was switched on"),
    # ---- actions declared outside this module (literal keys: the constant
    # lives with the feature). tests/test_security_audit_labels.py reads every
    # security_audit.record(action=...) in app/ and fails when one of them
    # has no sentence here.
    "admin.onboarding_email": ("An administrator asked for the onboarding email to be sent "
                               "to an account"),
    "admin.verification_email": ("An administrator asked for a new verification email to "
                                 "be sent to an account"),
    "admin.encryption_key_rotated": ("An administrator re-encrypted the stored secrets "
                                     "under a new encryption key"),
    "admin.encryption_key_rotation_dry_run": ("An administrator checked what an encryption "
                                              "key rotation would change"),
    "admin.call_sheet_previewed": ("An administrator read a preview of the account's "
                                   "call sheet"),
    "admin.cold_calling_allowed": "An administrator allowed calling for this account",
    "admin.billing_hold_placed": ("An administrator stopped charging this account while it "
                                  "keeps working"),
    "admin.billing_hold_released": ("An administrator ended the billing hold on this "
                                    "account, so charging resumes"),
    "admin.billing_hold_expired": "The free window of this account's billing hold ran out",
    # Written by scripts/system_setting.py (an operator in the server shell).
    "admin.system_setting_changed": "An operator changed a system setting from the server shell",
    "admin.cold_calling_revoked": ("An administrator withdrew this account's permission "
                                   "to use calling"),
    "lead_search.stalled_cleared": "A lead search that had stopped was cleared",
    "sequence.launch_lawful_basis": "The lawful-basis statement was confirmed for a launch",
    "sequence.auto_enroll_on": "Automatic enrolment was switched on for a sequence",
    "sequence.auto_enroll_off": "Automatic enrolment was switched off for a sequence",
    "sequence.auto_enroll_run": "An automatic enrolment run finished for a sequence",
    "guardrails.exclusion_added": "An entry was added to an exclusion list",
    "guardrails.exclusion_removed": "An entry was removed from an exclusion list",
    "guardrails.exclusions_imported": "Entries were imported into an exclusion list",
    "guardrails.crm_synced": "Exclusion lists were updated from the connected CRM",
    "guardrails.library_added": "A forbidden phrase or approved claim was added",
    "guardrails.library_removed": "A forbidden phrase or approved claim was removed",
    "linkedin_task.created": "A LinkedIn task was created",
    "linkedin_task.approved": "A LinkedIn task was approved",
    "linkedin_task.opened": "A LinkedIn task was opened",
    "linkedin_task.completed": "A LinkedIn task was marked as done",
    "linkedin_task.cancelled": "A LinkedIn task was cancelled",
    "linkedin_task.expired": "A LinkedIn task's approval expired",
}

# `details` is free-form and can hold model or lead text (a tool's reason, a
# connector client id), so NOTHING in it is shown unless its key is listed
# here for that action, and then only a number, a true/false or a short string
# (safe_details). The default for any action is: no details.
SAFE_DETAIL_KEYS: dict[str, tuple[str, ...]] = {
    AUTH_PASSWORD_CHANGED: ("sessions_revoked", "api_keys_revoked"),
    AUTH_PASSWORD_RESET: ("sessions_revoked", "api_keys_revoked"),
    # One of password_reset's own outcome words (expired, used, ...).
    AUTH_PASSWORD_RESET_REFUSED: ("reason",),
    AUTH_REFRESH_REUSE: ("sessions_revoked",),
    AUTH_SIGN_IN_FAILED: ("attempts", "last_attempt_at", "more_addresses"),
    AUTH_SESSION_REVOKED: ("current", "connector"),
    AUTH_OTHER_SESSIONS_REVOKED: ("sign_ins_ended",),
    # The name the person typed for their own key.
    API_KEY_CREATED: ("name",),
    API_KEY_REVOKED: ("name",),
    # Our own words only: totp / email / sms / recovery, and counts.
    AUTH_TWO_STEP_METHOD_ENABLED: ("method",),
    AUTH_TWO_STEP_METHOD_DISABLED: ("method",),
    AUTH_TWO_STEP_DISABLED: ("methods",),
    AUTH_TWO_STEP_PASSED: ("method",),
    AUTH_TWO_STEP_FAILED: ("method", "attempts_left"),
    AUTH_TWO_STEP_RECOVERY_USED: ("remaining",),
    AUTH_TWO_STEP_ADMIN_RESET: ("methods", "sessions_revoked"),
    AUTH_TWO_STEP_STEP_UP_PASSED: ("action", "method"),
    AUTH_TWO_STEP_STEP_UP_FAILED: ("action",),
    AUTH_TWO_STEP_OTHERS_SIGNED_OUT: ("sign_ins_ended",),
}

_SAFE_STRING_MAX = 100
_TOOL_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def action_constants() -> list[str]:
    """Every action this module names (the upper-case string constants,
    without the `mcp.` prefix, which is not an action by itself)."""
    return sorted({value for name, value in globals().items()
                   if name.isupper() and isinstance(value, str)
                   and not name.endswith("_PREFIX")})


def label_for(action: str) -> str:
    """The sentence for an action; the raw name when there is none."""
    label = ACTION_LABELS.get(action)
    if label is not None:
        return label
    if action.startswith(MCP_TOOL_PREFIX):
        tool = action[len(MCP_TOOL_PREFIX):]
        # The tool name is ours (app/mcp/tools); anything else stays raw.
        if tool and set(tool) <= _TOOL_NAME_CHARS:
            return f"A connected assistant used the tool {tool}"
    return action


def safe_details(action: str, details: dict | None) -> dict:
    """The allow-listed part of an event's details (see SAFE_DETAIL_KEYS)."""
    if not isinstance(details, dict):
        return {}
    out: dict = {}
    for key in SAFE_DETAIL_KEYS.get(action, ()):
        value = details.get(key)
        if isinstance(value, bool) or (isinstance(value, int) and not isinstance(value, bool)):
            out[key] = value
        elif isinstance(value, str) and value:
            out[key] = value[:_SAFE_STRING_MAX]
    return out
