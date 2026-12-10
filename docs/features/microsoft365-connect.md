# Microsoft 365 connect (OAuth)

> **Superseded in part, 2026-12-10.** This mailbox IS a send channel now —
> `Mail.Send` is requested and `Microsoft365Channel.send()` posts MIME through
> Microsoft Graph. See `docs/features/microsoft365-send.md`. Everything below about
> the OAuth flow, work/school-only accounts and token storage still holds; the
> "not yet a send channel" sections are kept as the record of why it shipped in two
> steps. `fetch_replies()` is still not implemented (GAP-OUT-22).

**Routes** `GET /integrations/microsoft365/auth-url`, `GET /integrations/microsoft365/callback`,
`GET /integrations/microsoft365/status`, `GET /integrations/status` (adds a `microsoft365` key),
`POST /integrations/{provider}/test` (`provider=microsoft365`) · **Model** `Microsoft365Account`
(migration `0119_microsoft365_accounts`) · **Adapter** `app/integrations/microsoft365.py`
(`Microsoft365OAuth`, `Microsoft365Channel`) · **Settings** `MICROSOFT_CLIENT_ID`,
`MICROSOFT_CLIENT_SECRET` · **Frontend** `frontend/src/lib/api/integrations.ts`
(`microsoft365AuthUrl`), Settings page (Microsoft 365 card) · **Tests**
`tests/test_microsoft365_connect_contract.py`, `tests/test_microsoft365_oauth.py`,
`tests/test_microsoft365_callback_redirect.py` · **Rules** R-C4, R-C5, R-C6, R-C7, R-L1

## What this is, and deliberately is not

A user can connect a Microsoft 365 **work/school** mailbox to Vectorae via OAuth 2.0 against
the Microsoft identity platform (Entra ID), the same way `app/integrations/gmail.py` connects
a Gmail mailbox. The connection is proved live with a health check (`GET /me` via Microsoft
Graph) and the mailbox address and token are stored, encrypted at rest.

**It was not an outreach send channel when this shipped** (it is now — see the note at the
top). `Microsoft365Channel.send()`, `.fetch_replies()` and `.status()` all raised
`ChannelNotReady` on purpose. Sending through Microsoft 365 needed:

1. A re-consent for the `Mail.Send` scope (not requested here — see "Scope" below).
2. A decision on where it slots into the existing sender-priority chain: custom SMTP mailboxes
   are tried before Gmail (MEMORY.md M-70), and M-71/M-72 fixed two separate bugs in exactly
   that ranking logic. Adding a third provider to a chain that fragile is its own reviewed
   change, not a rider on a brand-new OAuth integration.
3. Passing every outbound message through the compliance-guarded send path (R-L1) and the
   sealed guard tests in `evals/compliance_testset.yaml` — again, its own change.

This PR is scoped to the connect step alone, matching how Gmail itself originally shipped
(`app/integrations/gmail.py`'s own docstring: "Chunk 1 ... Chunk 3 implements send()").

## Why work/school accounts only

The OAuth authority is hard-coded to `https://login.microsoftonline.com/organizations`, which
Microsoft's own login page refuses for a personal Microsoft account (outlook.com/hotmail.com)
before this app ever sees a token. This was a deliberate scope decision, not an oversight:
supporting personal accounts too would need the Entra ID app registered for personal Microsoft
accounts as well, and (by the same shape as the still-open Gmail verification gap, GAP-EXT-01)
Microsoft may require extra verification for consumer-facing consent. If personal-account
support is wanted later, it is a new decision, not a config flip — the authority segment and
the app registration's "Supported account types" both have to change together.

## Why `app.services.oauth_state`, not Gmail's own `make_state`/`parse_state`

Gmail's original state scheme (Fernet-encrypted `{user_id, nonce}`, no purpose, no expiry) is
exactly the gap `app/services/oauth_state.py`'s own docstring names: "a state minted for one
provider would be accepted by another's callback, forever." HubSpot and Salesforce
(`app/api/crm_integrations.py`) already moved to the purpose-bound, 15-minute-TTL version. This
feature uses that shared module (`oauth_state.make(user_id, "microsoft365")` /
`oauth_state.parse(state, "microsoft365")`) rather than copying Gmail's older, already-known-weaker
pattern forward into a new provider.

## Why the redirect URI has no env var of its own

`app/api/crm_integrations.py:redirect_uri("microsoft365")` derives
`{PUBLIC_BASE_URL}/integrations/microsoft365/callback` from the existing `PUBLIC_BASE_URL`
setting — the same helper HubSpot and Salesforce use. `GOOGLE_REDIRECT_URI` is a separate,
hard-coded setting on Gmail's older flow; duplicating that pattern here would be one more value
that can drift out of sync with `PUBLIC_BASE_URL`, for no benefit.

## Scope requested at connect time

`openid profile offline_access https://graph.microsoft.com/User.Read` — enough to prove the
mailbox and read its address. `Mail.Send` is deliberately **not** requested yet. Same caveat
`GmailAccount` already has for `calendar.events`/`gmail.compose`: an account connected under
this scope will not gain `Mail.Send` retroactively when sending is built — the user reconnects.

## Out-of-scope discoveries (reported, not fixed here — R-C1)

- `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`/`GOOGLE_REDIRECT_URI` are read by `app/config.py`
  and used in production, but are **not** declared in `.env.example` or `render.yaml` (only the
  separate `GOOGLE_OAUTH_CLIENT_ID`/`SECRET` pair for Google Meet is). This PR does not touch
  Gmail's files; it adds its own `MICROSOFT_CLIENT_ID`/`MICROSOFT_CLIENT_SECRET` to both files
  correctly rather than repeating the gap.

## What this does not do

- No sending, no reply polling, no compliance-path change (R-L1 untouched).
- No change to the custom-SMTP/Gmail sender-priority chain.
- No support for personal Microsoft accounts.
- No admin UI for the app registration's client id/secret (env vars only, matching Gmail).
