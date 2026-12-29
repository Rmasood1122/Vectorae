"""The reason catalogue behind GET /why: what each stored reason means.

The code writes about a hundred different texts to say why an email did not go
out, why a lead was dropped or how somebody opted out. This module turns each
into one plain-English entry, and holds the rules that match stored text to it.
The rules are data, so app/services/why_report.py can run them inside SQL and a
count can never disagree with the list behind it.

Text that no rule matches gets the code `other` and is shown as it was stored.
A new reason in the code needs an entry here: tests/test_why_report.py reads the
source for reasons and fails, naming the one that is missing.

No database access and no import of the modules that write the reasons (the
tests compare the two instead, as app/services/send_health_rca.py does).
"""

from __future__ import annotations

from dataclasses import dataclass

BOUNCED = "bounced"
UNSENT = "unsent"
DROPPED = "dropped"
UNSUBSCRIBED = "unsubscribed"
UNSUBSCRIBE_ATTEMPTS = "unsubscribe_attempts"
GROUPS = (BOUNCED, UNSENT, DROPPED, UNSUBSCRIBED, UNSUBSCRIBE_ATTEMPTS)

OTHER = "other"


@dataclass(frozen=True)
class Reason:
    code: str
    title: str
    explanation: str
    fix: str | None = None


@dataclass(frozen=True)
class Rule:
    """Matches when the text equals, starts with or contains one of these.
    `statuses` limits the rule to messages in one of those states."""

    code: str
    prefixes: tuple[str, ...] = ()
    exact: tuple[str, ...] = ()
    contains: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()

    def matches(self, text: str, status: str | None = None) -> bool:
        if self.statuses and status not in self.statuses:
            return False
        return (text in self.exact or text.startswith(self.prefixes or ("\0",))
                or any(part.lower() in text.lower() for part in self.contains))


_CATALOGUE: tuple[Reason, ...] = (
    Reason(OTHER, "Another reason",
           "We have no plain explanation for this one yet. What was recorded is shown with "
           "each item."),

    # ---- bounced -------------------------------------------------------------
    Reason("bounce_sender_refused", "The other side refused your mailbox",
           "The receiving server turned the email away because of the mailbox or domain it "
           "came from. The person's address may be fine.",
           "Check that your sending domain is set up (SPF, DKIM, DMARC), send less for a "
           "while, and add a delivery notice so these are explained in one place."),
    Reason("bounce_bad_address", "The address does not exist",
           "The receiving server says there is no such mailbox."),
    Reason("bounce_mailbox_full", "Their mailbox is full",
           "The address exists but has no room for new mail."),
    Reason("bounce_mailbox_disabled", "Their mailbox is switched off",
           "The address exists but is not accepting mail, often because the person left."),
    Reason("bounce_whatsapp", "WhatsApp could not deliver it",
           "WhatsApp reported that the message could not be delivered to this number."),
    Reason("bounce_unspecified", "The email came back",
           "The receiving server returned the email and gave no detail we can read."),

    # ---- unsent: a decision about the person ----------------------------------
    Reason("lead_unsubscribed", "They unsubscribed first",
           "The person opted out before this message was due, so it was cancelled."),
    Reason("lead_replied", "They replied first",
           "The person answered, so the rest of the sequence was cancelled."),
    Reason("lead_bounced", "An earlier email came back",
           "An earlier email to this person bounced, so the rest was cancelled."),
    Reason("meeting_booked", "They booked a meeting",
           "A meeting was booked or logged, so the rest of the sequence was cancelled."),
    Reason("lead_closed", "The lead was closed",
           "The lead was already won, lost or disqualified, here or in your CRM."),
    Reason("lead_removed", "You removed the lead",
           "The lead was removed, so its messages were cancelled."),
    Reason("do_not_call", "Marked do not call",
           "The person asked not to be called, so the calls to them were cancelled."),
    Reason("suppressed", "On the do-not-contact list",
           "This person's address, phone number or profile is on the do-not-contact list."),
    Reason("excluded", "On your exclusion list",
           "Your own exclusion rules say this person or company must not be contacted.",
           "If that is wrong, change the exclusion list."),
    Reason("left_company", "They left the company",
           "The person no longer works where this message says they do."),
    Reason("departure_hold", "Their job needs a new check",
           "The person's job details are old or in doubt, so the message is held until they "
           "are checked again."),
    Reason("duplicate_first_touch", "Someone already wrote to them first",
           "Another sequence had already sent this person a first message. Nobody gets two."),
    Reason("duplicate_of_held", "A second copy was cancelled",
           "The same step had been queued twice, so the extra copy was cancelled."),
    Reason("call_finished", "A call settled it",
           "A phone call with this person ended the sequence."),
    Reason("engagement_stopped", "They showed no interest",
           "Nothing suggested this person would answer, so the sequence was stopped."),
    Reason("winback_blocked", "No permission for a win-back message",
           "A win-back message needs the customer's recorded consent and this one had none "
           "that is valid.",
           "Record their consent before adding them to a win-back campaign."),
    Reason("reengagement_cancelled", "The return message was no longer right",
           "A later follow-up was planned, but by the time it was due something had changed "
           "or the feature was off."),
    Reason("reply_draft_cancelled", "The answer was out of date",
           "A drafted reply was not sent because the conversation had moved on, the draft was "
           "gone, or Reply Copilot was switched off.",
           "Open the conversation in the inbox and answer it there."),
    Reason("review_rejected", "Rejected in review",
           "Someone on your team rejected this message, or the message before it."),
    Reason("tool_unenrolled", "Taken out of the sequence",
           "This person was taken out of the sequence through the connector."),
    Reason("sequence_all_skipped", "Every step was skipped",
           "No step of the sequence could be sent to this person, so it ended.",
           "Check that they have the contact details and permissions the steps need."),
    Reason("data_erased", "The person's data was erased",
           "The lead or the account was deleted on request, so nothing more is sent."),

    # ---- unsent: something missing ----------------------------------------------
    Reason("no_address", "No address for this channel",
           "The lead has no email address, phone number or profile for this step.",
           "Add the missing detail to the lead."),
    Reason("no_linkedin_profile", "No LinkedIn profile link",
           "The step needs a LinkedIn profile and the lead has none.",
           "Add the profile link to the lead."),
    Reason("bad_phone_number", "The phone number cannot be dialled",
           "The number is missing its country code or is not a real number.",
           "Correct the number on the lead."),
    Reason("no_whatsapp_opt_in", "No WhatsApp permission",
           "WhatsApp only allows a message to people who agreed to receive one.",
           "Send them your WhatsApp opt-in link first."),
    Reason("consent_required", "Consent is required where they live",
           "The rules for this person's country need their consent before a message, and none "
           "is recorded."),
    Reason("casl_window", "Canadian consent has run out",
           "Canadian law gives a limited time to write to someone without fresh consent, and "
           "that time has passed or never started."),
    Reason("no_call_consent", "No permission to call",
           "An AI call needs the person's recorded consent and there is none."),
    Reason("linkedin_not_connected", "LinkedIn is not connected",
           "The step needs LinkedIn, which is not set up or not possible for this person.",
           "Set up LinkedIn, or use a sequence without LinkedIn steps."),
    Reason("ai_calls_off", "AI calling is off",
           "AI calling is switched off, paused or has no voice provider.",
           "Check Settings > Voice, or ask your administrator to switch calling on."),
    Reason("whatsapp_window_closed", "The WhatsApp reply window closed",
           "A free-form WhatsApp message is only allowed for 24 hours after the person last "
           "wrote to you.",
           "Use an approved template for this step, or wait for them to write again."),
    Reason("whatsapp_template_missing", "The WhatsApp template is not approved",
           "The template this step uses is missing, was rejected, or lacks the opt-out line.",
           "Fix the template, submit it again, and choose the approved version."),
    Reason("needs_template", "It needs a WhatsApp template",
           "WhatsApp would not accept this message as it is.",
           "Choose an approved template for this step."),
    Reason("compliance_refused", "Stopped by a compliance rule",
           "Sending this message would have broken a rule that protects the person or your "
           "account. The detail is shown with each item."),

    # ---- unsent: the text --------------------------------------------------------
    Reason("copy_attachment", "The text promised an attachment",
           "The email said a file was attached, and these emails cannot carry one.",
           "Edit the step's brief so it offers the file when they reply."),
    Reason("copy_research", "The text claimed work not done",
           "The email said we had already checked or prepared something for this person, and "
           "nothing did.",
           "Edit the step's brief so it offers the work instead of claiming it."),
    Reason("copy_signoff", "The signature was a placeholder",
           "The email was signed with something like [Your name].",
           "Add a display name to the sending mailbox or to your profile."),
    Reason("copy_placeholder", "The text had an unfilled blank",
           "The email still contained a placeholder such as [company].",
           "Edit the step's brief and say what to write there."),
    Reason("copy_sender_mismatch", "Signed as someone else",
           "The email was signed with a different name from the mailbox it leaves from.",
           "Set the mailbox's display name to the person who signs its mail."),
    Reason("copy_not_an_email", "The written text was not an email",
           "The writer returned a note or a refusal instead of an email, so it was stopped.",
           "Edit the step's brief to be clearer."),
    Reason("copy_forbidden_phrase", "It used a phrase you banned",
           "The email contained a phrase on your forbidden list.",
           "Edit the step's brief, or change the forbidden list."),
    Reason("unsubscribe_check_failed", "The unsubscribe link failed its check",
           "Every email must have a working unsubscribe link. This one did not pass the check, "
           "so it was held.",
           "Ask your administrator to check that the unsubscribe page can be reached."),

    # ---- unsent: the mailbox or the plan ----------------------------------------------
    Reason("receiver_refused_sender", "The other side refused your mailbox",
           "The email left your mailbox, but the receiving side refused the mailbox or domain "
           "it came from. The person's address may be fine, and they were not dropped.",
           "Resend it from another mailbox, and check your sending domain (SPF, DKIM, DMARC)."),
    Reason("no_mailbox", "No mailbox to send from",
           "No sending mailbox is connected.",
           "Add or switch on a mailbox in Settings > Integrations."),
    Reason("mailbox_limit", "Today's sending limit is used up",
           "The mailbox reached its limit for the day. The message goes out in a later "
           "sending window."),
    Reason("mailbox_pool_unavailable", "No free mailbox right now",
           "Every mailbox that may send this is full for today, is new and rests on Sunday, "
           "or belongs to another client. The message waits.",
           "Add a mailbox, or connect one to this client."),
    Reason("mailbox_wrong_client", "The mailbox belongs to another client",
           "The only mailbox available is not one of this client's sending domains.",
           "Connect a mailbox on one of this client's domains."),
    Reason("mailbox_not_authenticated", "Your domain is not set up for this mailbox",
           "Receiving servers could not confirm that this mailbox may send for your domain.",
           "Add the SPF or DKIM record for the mailbox's provider to your domain."),
    Reason("mailbox_paused", "The mailbox is paused",
           "Too many problems with this mailbox, so sending from it is paused to protect it.",
           "Check the mailbox's health on the deliverability page."),
    Reason("send_retry", "The last attempt failed and will be tried again",
           "The mail service or the writing service did not accept the last attempt.",
           "Nothing to do unless it repeats. If it does, test the mailbox."),
    Reason("send_gave_up", "Sending failed every time",
           "The message was tried several times over a day and did not go out. It is on hold.",
           "Test the mailbox, then send the message again."),
    Reason("send_unconfirmed", "We do not know if it arrived",
           "The mail service stopped answering during the send. It is not sent again, so "
           "nobody gets it twice.",
           "Look in the mailbox's Sent folder."),
    Reason("send_interrupted", "Sending was interrupted",
           "The message was being sent when the work stopped. It is not sent again by itself, "
           "so nobody gets it twice.",
           "Look in the mailbox's Sent folder."),
    Reason("recipient_refused", "The mail service refused the address",
           "Your mail service would not accept this recipient."),
    Reason("bounced_before", "This address bounced before",
           "An earlier email from your account to this address came back for good, so nothing "
           "more is sent to it, from any strategy."),
    Reason("provider_refused", "The mail service refused to send it",
           "The service that sends for you turned this message down for good. What it said is "
           "shown with each item."),
    Reason("spend_cap", "The spending limit was reached",
           "Writing this message would have passed your spending limit.",
           "Raise the limit, or wait for it to start again."),
    Reason("plan_limit", "Over your plan's limit",
           "Your plan does not cover this message, so it is held.",
           "Upgrade the plan, or remove leads you no longer need."),
    Reason("address_risky", "The address looks risky",
           "Bounce Shield thinks this address would bounce, so the message is held.",
           "Check the address, then release the message."),

    # ---- unsent: waiting for you ----------------------------------------------------
    Reason("awaiting_review", "Waiting for your review",
           "The message is written and waits in the review queue.",
           "Open the review queue and approve or reject it."),
    Reason("daily_approval", "Waiting for today's approval",
           "You approve automatic sending each day, and today is not approved for this "
           "channel.",
           "Approve today's sending."),
    Reason("autopilot_hold", "Autopilot is waiting",
           "Autopilot may only send what the daily approval covers.",
           "Approve today's sending for this channel."),
    Reason("campaign_paused_manual", "You paused the campaign",
           "Nothing is sent while the campaign is paused.",
           "Resume the campaign."),
    Reason("campaign_paused_bounces", "Paused: too many emails came back",
           "The campaign stopped itself to protect your mailbox.",
           "Check the bounces, then resume the campaign."),
    Reason("campaign_paused_blocklist", "Paused: your domain is on a blocklist",
           "The campaign stopped because the sending domain is listed.",
           "Ask the list to remove your domain, then resume the campaign."),
    Reason("campaign_paused_audit", "Paused by the strategy audit",
           "The audit found a serious problem and paused the campaign.",
           "Read the audit's findings, then resume the campaign."),
    Reason("campaign_paused_admin", "Paused by an administrator",
           "An administrator paused this account's campaigns.",
           "Contact support."),
    Reason("campaign_paused_other", "The campaign is paused",
           "Nothing is sent while the campaign is paused.",
           "Open the campaign to see why, then resume it."),
    Reason("campaign_stopped", "The campaign was stopped for good",
           "A stopped campaign never sends again."),
    Reason("sequence_paused", "The sequence is paused",
           "Nothing is sent while the sequence is paused.",
           "Resume the sequence."),
    Reason("sequence_completed", "The sequence has ended",
           "The sequence reached its end date, so what was left is not sent."),
    Reason("lead_paused", "Paused for this person",
           "They are out of office or have a meeting coming up. It starts again by itself."),
    Reason("check_unavailable", "A safety check could not run",
           "A check that must pass before sending could not be done, so the message was moved "
           "to later. It is tried again by itself."),
    Reason("send_window", "Outside the sending hours",
           "It came due outside the hours it may be sent in where this person is. It goes out "
           "in the next sending hours."),
    Reason("contact_gap", "Another sequence wrote to this person",
           "A person is left alone for a few days before another sequence writes to them. The "
           "message goes out after that."),
    Reason("other_country", "The address is in another country",
           "The email or website of this contact belongs to another country than the contact or "
           "the strategy, so it is probably another company.",
           "Remove the lead, or add the country to the strategy's locations if you want it."),
    Reason("lead_no_company", "The contact has no company",
           "A first email needs a company to write about. It waits until the contact has one.",
           "Remove the lead if there is no person to write to. An administrator can switch "
           "this check off in the admin settings."),
    Reason("lead_shared_inbox", "The address is a shared inbox",
           "An address such as info@ or press@ belongs to a team. The first email waits until "
           "the contact has a person's address.",
           "Remove the lead if there is no person to write to. An administrator can switch "
           "this check off in the admin settings."),
    Reason("lead_company_address", "The address is only the company's name",
           "The address names the company and not a person. The first email waits until the "
           "contact has a person's address.",
           "Remove the lead if there is no person to write to. An administrator can switch "
           "this check off in the admin settings."),
    Reason("no_send_window", "No allowed time to send",
           "Your sending rules leave no time of day when this message may go out.",
           "Widen the sending hours in the compliance rules."),
    Reason("overdue", "Late, waiting its turn",
           "The time for this message has passed and it has not gone out yet. No problem is "
           "recorded.",
           "If this keeps growing, check the status page."),

    # ---- dropped leads --------------------------------------------------------------------
    Reason("dropped_no_domain", "No website found",
           "We could not find the company's website, so there was nowhere to look for an "
           "address.",
           "Run lead recovery to try again."),
    Reason("dropped_domain_lookup_failed", "The website search failed",
           "The service that finds company websites did not answer properly.",
           "Run lead recovery to try again."),
    Reason("dropped_domain_rejected", "The website was another company's",
           "The website we found did not match the company's name.",
           "Run lead recovery to try again."),
    Reason("dropped_country_unknown", "We could not tell which country they are in",
           "Without a country we could not be sure the website was theirs.",
           "Add locations to your ideal customer profile, then run lead recovery."),
    Reason("dropped_wrong_country", "The website is in another country",
           "The website we found belongs to a different country from the lead.",
           "Check your locations, then run lead recovery."),
    Reason("dropped_no_name", "No person's name",
           "The record had no usable name, so we could not look for a person's address.",
           "Run lead recovery to try again."),
    Reason("dropped_no_email", "No email address found",
           "We searched and found no address for this person.",
           "Run lead recovery to try again later."),
    Reason("dropped_lookup_refused", "The address search refused this record",
           "The service that finds addresses would not accept this record.",
           "Run lead recovery to try again."),
    Reason("dropped_undeliverable", "The address does not work",
           "We found an address and the check said mail to it would come back."),
    Reason("dropped_bounced", "An email to them came back",
           "A bounce drops the lead, so nothing more is sent to an address that fails."),
    Reason("dropped_suppressed", "On the do-not-contact list",
           "This person opted out before, so they were dropped at once."),
    Reason("dropped_excluded", "On your exclusion list",
           "Your own exclusion rules match this person or company.",
           "If that is wrong, change the exclusion list."),
    Reason("dropped_opted_out_at_source", "They opted out at the data provider",
           "The person told the data provider not to share their details."),
    Reason("dropped_duplicate", "Already in this strategy",
           "Another lead here has the same address."),
    Reason("dropped_low_score", "Not a close enough fit",
           "The lead scored below the level you accept.",
           "If good leads are lost, widen your ideal customer profile."),
    Reason("dropped_scoring_gate", "Failed the scoring check",
           "The scoring check decided this lead is not worth contacting."),
    Reason("dropped_do_not_call", "Asked not to be called",
           "The person asked not to be called, and the lead was removed."),
    Reason("dropped_by_you", "You removed it",
           "Someone on your team removed this lead."),
    Reason("dropped_erased", "The person's data was erased",
           "The lead was erased on request. Only this empty record is left."),

    # ---- unsubscribed ----------------------------------------------------------------------
    Reason("human", "They unsubscribed themselves",
           "The person confirmed it on the unsubscribe page."),
    Reason("click_confirm", "They unsubscribed with the ordinary button",
           "The person confirmed it on the unsubscribe page with the button for people who "
           "cannot press and hold, such as those using a screen reader or voice control."),
    Reason("no_script", "Unsubscribed without JavaScript, not confirmed",
           "The plain form on the unsubscribe page was used, which is shown when JavaScript is "
           "switched off. It cannot tell us whether a person or a program pressed it. The "
           "opt-out still stands."),
    Reason("mail_app", "They used their mail app's unsubscribe button",
           "The request came from the button Gmail, Outlook and others show next to an email."),
    Reason("automation_suspected", "Unsubscribed, but it may have been a program",
           "The request was honoured, but it had signs of an automatic program. Nobody is "
           "ever subscribed again automatically."),
    Reason("reply", "They asked in a reply",
           "The person wrote back asking not to be contacted."),
    Reason("call", "They asked on a call",
           "The person asked on the phone not to be contacted."),
    Reason("manual", "You unsubscribed them",
           "Someone on your team unsubscribed this person."),
    Reason("unverified_scanner", "Probably a mail scanner",
           "The link was opened within two minutes of the email being sent. That is probably "
           "a security scanner checking links and not the person, but we cannot be sure. The "
           "opt-out still stands."),
    Reason("unverified", "The link was opened, not confirmed",
           "The unsubscribe link was opened before we asked people to confirm. It may have "
           "been the person or a program. The opt-out still stands."),

    # ---- blocked attempts ----------------------------------------------------------------------
    Reason("automation_blocked", "A program tried to unsubscribe them",
           "Something automatic used the unsubscribe link, so it was not counted as the "
           "person's choice. They are still subscribed.",
           "If you think the person meant it, unsubscribe them here."),
)

REASONS: dict[str, Reason] = {r.code: r for r in _CATALOGUE}


# --------------------------------------------------------------------------
# Why an enrollment stopped (sequence_enrollments.stop_reason). First match wins.
# --------------------------------------------------------------------------

STOP_RULES: tuple[Rule, ...] = (
    Rule("lead_unsubscribed", prefixes=("replied_unsubscribe_request", "unsubscribed",
                                        "whatsapp_optout", "opted_out")),
    Rule("lead_bounced", prefixes=("replied_bounce", "bounced")),
    Rule("lead_replied", prefixes=("replied",)),
    Rule("meeting_booked", prefixes=("meeting_booked", "meeting_outcome_")),
    Rule("excluded", prefixes=("suppressed_excluded",)),
    Rule("left_company", prefixes=("suppressed_left_company",)),
    Rule("duplicate_first_touch", prefixes=("suppressed_duplicate_first_touch",)),
    Rule("winback_blocked", prefixes=("suppressed_winback",)),
    Rule("do_not_call", prefixes=("suppressed_do_not_call", "lead_removed_do_not_call")),
    Rule("suppressed", prefixes=("suppressed",)),
    Rule("lead_closed", prefixes=("crm_",)),
    Rule("call_finished", prefixes=("call_",)),
    Rule("engagement_stopped", prefixes=("kill_signal",)),
    Rule("lead_removed", prefixes=("lead_removed",)),
    Rule("no_address", prefixes=("no_address",)),
    Rule("review_rejected", prefixes=("review_rejected",)),
    Rule("sequence_all_skipped", prefixes=("completed_all_skipped",)),
    Rule("data_erased", prefixes=("account deleted",)),
    Rule("tool_unenrolled", exact=("mcp_unenroll",)),
)

#: What precedes a stop reason when it is copied onto the cancelled message.
STOPPED_TEXT = "enrollment stopped"            # alone: the reason is on the enrollment
STOP_PREFIXES = (f"{STOPPED_TEXT}: ", "lead status: ")


# --------------------------------------------------------------------------
# messages.error. First match wins.
# --------------------------------------------------------------------------

_SCHEDULED = ("scheduled",)
_FAILED = ("failed",)

MESSAGE_RULES: tuple[Rule, ...] = (
    *(Rule(rule.code,
           prefixes=tuple(lead + p for lead in STOP_PREFIXES for p in rule.prefixes),
           exact=tuple(lead + p for lead in STOP_PREFIXES for p in rule.exact))
      for rule in STOP_RULES),
    # the person
    Rule("lead_removed", prefixes=("lead removed (status dropped)",)),
    Rule("lead_closed", prefixes=("lead closed (status ",)),
    Rule("suppressed", prefixes=("suppressed at send time",)),
    Rule("no_address", exact=("no address for channel",)),
    Rule("excluded", prefixes=("excluded by guardrails: ",)),
    Rule("duplicate_first_touch", prefixes=("duplicate first touch: ",)),
    Rule("duplicate_of_held", exact=("duplicate of a held step - cancelled on release",)),
    Rule("winback_blocked", prefixes=("win-back: ",)),
    Rule("data_erased", exact=("account deleted", "lead erased on request (GDPR)",
                               "champion_tracker: lead erased (GDPR) - not sent")),
    Rule("left_company", prefixes=("champion_tracker: ",), statuses=("cancelled",)),
    Rule("departure_hold", prefixes=("champion_tracker: ",)),
    Rule("reengagement_cancelled",
         prefixes=("re-engagement: ",), contains=("; re-engagement no longer applies",),
         exact=("re-engagement was turned off before this message sent",)),
    Rule("reply_draft_cancelled",
         prefixes=("the lead is now '",
                   "ComplianceError: the approved Reply Copilot draft"),
         exact=("Reply Copilot was switched off", "the approved draft no longer exists",
                "the lead was archived by the conversion gate",
                "the prospect declined or opted out in a later reply",
                "the prospect wrote again; this answer is to an older message")),
    Rule("review_rejected", prefixes=("rejected in review: ",)),
    # permission and contact details
    Rule("no_whatsapp_opt_in", exact=("skipped_no_optin",),
         prefixes=("ComplianceError: no recorded WhatsApp opt-in",
                   "ComplianceError: message has no lead")),
    Rule("consent_required", exact=("skipped_consent_required",)),
    Rule("casl_window", exact=("skipped_casl_window",)),
    Rule("no_call_consent", exact=("skipped_no_call_consent",)),
    Rule("linkedin_not_connected", exact=("skipped_linkedin_not_connected",)),
    Rule("no_linkedin_profile", exact=("the lead has no LinkedIn profile link",)),
    Rule("bad_phone_number", exact=("the lead's phone number cannot be dialled",)),
    Rule("ai_calls_off", prefixes=("AI calling is disabled", "AI calls paused",
                                   "no AI voice provider configured",
                                   "no voice provider configured")),
    Rule("suppressed", prefixes=("ComplianceError: lead is suppressed",),
         contains=("is on the suppression list",)),
    Rule("bad_phone_number", contains=("is not in international format",)),
    Rule("whatsapp_window_closed",
         prefixes=("24h customer-service window closed",
                   "ComplianceError: free-form WhatsApp text")),
    Rule("whatsapp_template_missing",
         prefixes=("referenced template is missing", "approved marketing template ",
                   "ComplianceError: template ")),
    Rule("compliance_refused", prefixes=("ComplianceError: ",)),
    # the text
    Rule("copy_attachment", prefixes=("copy_claims_attachment: ",)),
    Rule("copy_research", prefixes=("copy_claims_research: ",)),
    Rule("copy_signoff", prefixes=("copy_signoff_placeholder: ",)),
    Rule("copy_placeholder", prefixes=("copy_unrendered_placeholder: ",)),
    Rule("copy_sender_mismatch", prefixes=("copy_sender_mismatch: ",)),
    Rule("copy_not_an_email", prefixes=("generated copy is not an email",)),
    Rule("copy_forbidden_phrase", prefixes=("forbidden phrase: ",)),
    Rule("unsubscribe_check_failed", prefixes=("unsubscribe_check_failed:",)),
    # the mailbox and the plan
    Rule("address_risky", prefixes=("bounce_shield: ",)),
    Rule("plan_limit", prefixes=("plan_limit: ",)),
    Rule("send_gave_up", prefixes=("send_retries: ",)),
    Rule("no_mailbox", prefixes=("no sending account: ",)),
    Rule("mailbox_limit", prefixes=("daily sending limit: ",)),
    Rule("mailbox_pool_unavailable", prefixes=("sending deferred: ",)),
    Rule("mailbox_wrong_client", prefixes=("sending domain not in the client's pool: ",)),
    Rule("mailbox_not_authenticated", prefixes=("sender not authenticated: ",)),
    Rule("mailbox_paused", prefixes=("mailbox paused: ",)),
    # waiting for a person or a check
    Rule("daily_approval", prefixes=("daily_send_approval: ",)),
    Rule("autopilot_hold", prefixes=("autopilot: ",)),
    Rule("no_send_window", prefixes=("no permitted send window",)),
    Rule("send_window", prefixes=("send window: ",)),
    Rule("contact_gap", prefixes=("contact gap: ",)),
    Rule("lead_paused", prefixes=("paused for this person: ",)),
    Rule("other_country", prefixes=("other country: ",)),
    Rule("lead_no_company", prefixes=("lead has no company: ",)),
    Rule("lead_shared_inbox", prefixes=("lead has a shared inbox: ",)),
    Rule("lead_company_address", prefixes=("lead has a company address: ",)),
    Rule("bounced_before", prefixes=("address bounced before: ",)),
    Rule("check_unavailable", contains=("-- deferred (fails closed)",)),
    Rule("spend_cap", prefixes=("AccountBudgetExceededError: ", "BudgetExceededError: ",
                                "MonthlySpendCapReached: ")),
    # what the mail service said
    Rule("send_unconfirmed", contains=("did not confirm this send",)),
    Rule("recipient_refused", prefixes=("recipient refused",)),
    Rule("send_retry", statuses=_SCHEDULED,
         prefixes=("smtp send failed: ", "[", "RateLimitExceeded: ", "OutcomeUnknown: "),
         contains=("Error: ", "it is tried again later")),
    Rule("provider_refused", statuses=_FAILED, prefixes=("[",)),
    Rule("provider_refused", exact=("whatsapp delivery failed",)),
    Rule("needs_template", contains=("",), statuses=("needs_template",)),
)

#: `sequences.status` / `strategies.campaign_state` of mail that is waiting.
#: Any campaign state that is not `active` and not here is `campaign_paused_other`.
CAMPAIGN_ACTIVE = "active"
CAMPAIGN_STATES: dict[str, str] = {
    "stopped": "campaign_stopped",
    "paused_manual": "campaign_paused_manual",
    "paused_bounce_rate": "campaign_paused_bounces",
    "paused_blacklist": "campaign_paused_blocklist",
    "paused_admin": "campaign_paused_admin",
}
#: `campaign_pause_reason` the strategy audit writes over a manual pause.
AUDIT_PAUSE_REASON = "paused by the strategy audit"
SEQUENCE_STATES: dict[str, str] = {"paused": "sequence_paused",
                                   "completed": "sequence_completed"}


# --------------------------------------------------------------------------
# Dropped leads (enrichment_json["dropped_reason"]) and bounces
# --------------------------------------------------------------------------

DROP_REASONS: dict[str, str] = {
    "no_domain": "dropped_no_domain",
    "domain_lookup_error": "dropped_domain_lookup_failed",
    "domain_rejected": "dropped_domain_rejected",
    "geography_unknown": "dropped_country_unknown",
    "geography_mismatch": "dropped_wrong_country",
    "no_person_name": "dropped_no_name",
    "no_email_found": "dropped_no_email",
    "email_provider_rejected": "dropped_lookup_refused",
    "suppressed": "dropped_suppressed",
    "excluded": "dropped_excluded",
    "opted_out_at_data_provider": "dropped_opted_out_at_source",
    "duplicate_email": "dropped_duplicate",
    "below_qualification_score": "dropped_low_score",
    "failed_scoring_gate": "dropped_scoring_gate",
}

#: Read in the text of the bounce notice, in this order. X.7.x is about the
#: SENDER (RFC 3463), so it is looked for before any address code.
_AROUND = (" ", "#", "-", "(", "\n", ":")


def _codes(*codes: str) -> tuple[str, ...]:
    return tuple(f"{before}{code}" for code in codes for before in _AROUND)


BOUNCE_RULES: tuple[Rule, ...] = (
    Rule("bounce_sender_refused", contains=_codes("5.7.")),
    Rule("bounce_bad_address", contains=(*_codes("5.1.1", "5.1.10", "5.1.2", "5.1.3", "5.4.1"),
                                         "user unknown", "no such user", "does not exist",
                                         "address couldn't be found",
                                         "address could not be found", "wasn't found at",
                                         "recipient not found")),
    Rule("bounce_mailbox_full", contains=(*_codes("5.2.2", "4.2.2"), "mailbox full",
                                          "mailbox is full", "over quota")),
    Rule("bounce_mailbox_disabled", contains=(*_codes("5.2.1"), "mailbox disabled",
                                              "account is disabled")),
)

#: outcomes.meta_json["source"] of an opt-out made through the link.
LINK_SOURCE = "link"
MANUAL_SOURCE = "manual"
MANUAL_SOURCES = (MANUAL_SOURCE, "api", "manual_import")
CALL_SOURCES = ("call_stop_request",)
REPLY_SOURCES = ("reply", "whatsapp_reply", "whatsapp_stop", "linkedin_reply",
                 "inbound_message")

NOTICE_CAUSES: dict[str, str] = {
    "sender_blocked": "The other side blocked our mailbox",
    "wrong_address": "The addresses were wrong",
    "provider_limit": "The mail service's limit was reached",
    "content_blocked": "The content was blocked",
    "other": "Another reason",
}


def message_reason(text: str | None, status: str | None = None) -> str:
    """The code for one `messages.error` (the Python twin of the SQL rules)."""
    for rule in MESSAGE_RULES:
        if rule.matches(text or "", status):
            return rule.code
    return OTHER


def stop_reason(text: str | None) -> str:
    """The code for one `sequence_enrollments.stop_reason`."""
    for rule in STOP_RULES:
        if rule.matches(text or ""):
            return rule.code
    return OTHER
