# WhatsApp opt-in: the link a prospect can reach

GAP-WA-01. Branch `claude/loving-edison-4jtq6p`. Not merged, not deployed.

## The defect

`app/integrations/whatsapp.py` refuses every send to a contact with no
recorded opt-in, and its own refusal text names the way out:

> "(/optin/whatsapp/{token}, e.g. from an email footer)"

The hosted page at `GET/POST /optin/whatsapp/{token}` has existed since
Milestone 4. `whatsapp_optin.make_optin_token` has existed since Milestone 4.
The append-only consent trail, the suppression interaction and the
`web_form` source have existed since Milestone 4.

**Nothing ever minted a token.** Measured on `origin/master`:

```
grep -rn "make_optin_token\|optin/whatsapp" app/ frontend/src/ scripts/
```

returns, outside the opt-in module itself, exactly two hits: the refusal
message that points at the page, and a comment on the `WEB_FORM` enum.
No email footer, no route, no connector tool, no screen.

So no prospect could opt in, no lead could pass the consent gate, and the
WhatsApp channel could not send a single message — while every component
needed to make it work was already written and tested. This is GAP-UI-01's
shape: a working gate with no control in front of it.

## What this adds

Two helpers in `app/services/whatsapp_optin.py`:

- `optin_link(lead_id)` — the hosted URL for one lead. Built on
  `settings.recipient_link_base`, like the unsubscribe URL, **not**
  `public_base_url`, which also builds every OAuth redirect URI
  (GAP-DELIV-02).
- `link_offer(session, lead)` — what to show a sender about one lead:
  `status`, `link`, `can_send_now` and a `reason`.

Two route changes in `app/api/whatsapp_optin.py`:

- `GET /leads/{lead_id}/whatsapp-optin` gains an `optin` key. The existing
  `current_status` and `history` keys are unchanged.
- `GET /strategies/{strategy_id}/whatsapp-optin-links` — new. Owner-filtered
  through `crm_service.owned_strategy` (R-C4; another tenant's id is a 404).
  Paginated with an explicit `limit`/`offset` and a `total`, because a
  caller that sums a default page is a defect (M-97). Reports
  `reachable_now` and `without_phone`.

## Decisions that are not obvious

**An opted-out lead is given no link.** The hosted page would refuse them
anyway — the phone is on the suppression list and `record_opt_in` raises —
so a link would lead to a 422. Issuing one invites the sender to chase a
contact who already said no. `link_offer` returns `link: None` and says so.
Only the contact can re-initiate, by messaging first
(`record_inbound_initiation`).

**A lead with no phone is counted, not listed.** No link can make it
reachable, so it is reported as `without_phone` rather than given a link
that can never work.

**`can_send_now` is the consent gate alone.** A send still has to pass
suppression, the 24-hour window, an approved template and daily send
approval. The docstring says so; it is not a prediction that mail will go.

## What did not change

No send-path code and no consent rule (R-L1). The link leads to the
existing page, which records consent through the existing `record_opt_in`,
with the existing `_CONSENT_TEXT`. Issuing a link records nothing.

All five sealed WhatsApp suites pass unmodified
(`test_whatsapp_optin_audit`, `test_whatsapp_guard`,
`test_whatsapp_template_optout`, `test_whatsapp_template_guards`,
`test_whatsapp_number_guards`), as does the sealed `test_compliance.py`.

## Open

- **No web UI.** The routes exist; no `.tsx` calls them yet. That is
  GAP-UI-01's own shape and is named as open rather than half-built (R-C2).
- **No connector tool.** `app/mcp/tools/` has nothing for opt-in.
- **No email footer link.** Deliberately not added: appending a WhatsApp
  solicitation to every commercial email is itself a marketing message for
  a second channel, and CASL s.6 / GDPR Art. 7 want consent that is
  specific and informed. Whether a footer link clears that bar is a legal
  question, not a product one — it sits with GAP-OPS-01 and GAP-SEC-04.
- `tests/test_whatsapp_optin_link.py` is **not sealed** (GAP-GATE-06).
- Nothing was verified against a live WhatsApp Business account (R-S2,
  R-G6). No message was sent.
