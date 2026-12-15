# Recipient-facing links on your own domain (`LINK_BASE_URL`)

Status: built 2026-12-15, not deployed. Off until an operator sets the variable.
Register row: GAP-DELIV-02. Rule IDs: R-L2, R-S2, R-C1.

## What was reported, and what was measured

**Reported 2026-12-15:** every unsubscribe link in delivered email pointed at
the service's shared `*.onrender.com` hostname.

**Measured after this change was built, and it does not reproduce.** Read
through the connector:

- message `fe933eaa`, **sent 2026-12-15T09:34:21Z**, footer reads
  `Unsubscribe instantly: https://api.calendarharvest.com/unsubscribe/...`
- a body rendered for a message scheduled tomorrow carries the same host
- `GET /unsubscribe/<bogus>` answers HTTP 400 on **both** hosts, so the
  Render-assigned hostname still serves the route -- which is what keeps links
  in already-delivered mail working

Production's `PUBLIC_BASE_URL` is therefore already the custom domain. Where
the `onrender.com` link was seen is unestablished; the likeliest explanation is
mail sent before the domain was pointed. **The original severity claim was
wrong, and this change fixes nothing that is currently broken.** It is recorded
as preventive, and `LINK_BASE_URL` does not need to be set on this deployment:
the fallback already yields the right host.

What it does buy is the ability to move recipient links *at all*, which was not
previously possible without breaking OAuth -- and a guard against the value
being set to something unusable.

## Why moving them was not an env-var change

Two separate costs:

1. **Deliverability.** The link host matches no sending domain. Receivers weigh
   alignment between the From domain and the domains a message links to, and a
   shared multi-tenant platform hostname carries whatever reputation every
   other tenant on it has earned.
2. **Brand.** The hostname still carried the pre-rename product name, so the
   one link a recipient is most likely to inspect advertised a product that no
   longer exists (R-C8 covers user-visible text; a hostname is not caught by
   `scripts/gate/brand_lint.py`).

The obvious move is to repoint `PUBLIC_BASE_URL`. That breaks production.

`settings.public_base_url` has **14 readers**, and they are not all the same
kind of thing. Among them:

| Reader | What it builds |
|---|---|
| `app/services/sequence_engine.py` (build_compliant_email) | unsubscribe link + RFC 8058 header |
| `app/services/open_tracking.py` (pixel_url) | open pixel |
| `app/services/open_tracking.py` (click_url) | click redirect |
| `app/api/crm_integrations.py` (_redirect_uri) | **OAuth redirect URI** (HubSpot, Salesforce) |
| `app/integrations/microsoft365.py` (_redirect_uri) | **OAuth redirect URI** (Microsoft 365) |
| `app/api/auth.py`, `app/api/workspaces.py` | media and logo URLs |
| `app/services/email_verification.py`, `app/services/owner_alerts.py` | account mail to the operator |

An OAuth redirect URI is registered byte-for-byte with the provider. Changing
the origin it is derived from makes Microsoft answer `AADSTS50011` and Google
and the CRMs answer `redirect_uri_mismatch` — so repointing `PUBLIC_BASE_URL`
to a nicer domain would break every "Connect" button, including the Microsoft
365 reconnect this deployment currently depends on to send at all. The
`render.yaml` comment on `MICROSOFT_CLIENT_ID` says as much: there is no
redirect-URI variable, it is `PUBLIC_BASE_URL` + the callback path.

So recipient-facing links need their own origin, and the two must not share a
setting. `tests/test_recipient_link_domain.py` pins both directions: the
recipient builders no longer read `public_base_url`, and the redirect-URI
builders do not read `recipient_link_base`. Both assertions read the modules'
**code** via `tokenize`, because each one names the setting it does and does
not use in its own comments and a text search matches the prose.

## What changed

`app/config.py` (link_base_url), empty by default, plus two resolvers:

- `recipient_link_base` — `link_base_url` when set, else `public_base_url`,
  trailing slash stripped.
- `recipient_link_host` — that origin's hostname, lowercased.

Three call sites now read `recipient_link_base`: the unsubscribe URL (and so
its `List-Unsubscribe` header, which is the same string), the open pixel and
the click redirect.

One more site reads `recipient_link_host`:
`app/services/message_personalization.py` (_own_domains) allowlists the hosts
generated copy may link to. Without the moved host on that list, a body that
mentioned the unsubscribe domain would have had the link stripped.

`app/core/production_guard.py` (_check_link_base_url) validates the variable
**only when it is set**: `https://` required, no `localhost`, a bare origin and
not a path. Setting it wrongly is an operator action and failing loudly is
right; unset cannot fire.

## Not covered, on purpose

**A shared platform hostname on `PUBLIC_BASE_URL` with `LINK_BASE_URL` unset is
not flagged.** That is the defect itself, and a guard for it is tempting — but
every problem `validate_production_config` collects is **fatal** (the caller
raises `ProductionConfigError`, and `app/main.py` calls it on boot). A
deployment already in that state would crash-loop on its next auto-deploy
(M-35: Render deploys `master` on commit) instead of merely sending
poorly-branded links. A live deployment is not taken down to report a
deliverability smell. Pinned by
`test_a_shared_platform_host_on_public_base_url_is_NOT_fatal`.

**Links in mail already delivered keep pointing at the old host.** They have to
keep working or R-L2 is broken for every recipient already written to, so the
old hostname must stay served. Do not remove the Render-assigned domain after
setting this.

**Per-customer link domains are not this.** `white_label_base_domain` /
`white_label_cname_target` and `Workspace.custom_domain` already exist for
branded share links, and aligning a link domain with each *customer's* sending
domain is what that system is for. It needs DNS and a certificate per domain
and is not operational (GAP-UI-05's operator half is open), so this change is
one deployment-wide origin, not per workspace.

**Media, logo, account-mail and MCP URLs are unchanged.** They are not
recipient-facing outreach links, and moving them was not asked for (R-C1).

## Operator steps

**None are needed on this deployment.** `PUBLIC_BASE_URL` is already
`https://api.calendarharvest.com`, the founder's chosen origin, and the
fallback resolves to it. Setting `LINK_BASE_URL` to the same value would be a
no-op.

These apply only if the link origin should ever differ from the API origin --
for example a subdomain of the sending domain, which aligns better but needs
its own DNS record and certificate:

1. Point a hostname you own at this service and let the platform issue a
   certificate for it.
2. Set `LINK_BASE_URL` to that origin on **both** `leadpilot-api` and
   `leadpilot-worker`. The worker mints the unsubscribe token for a send
   (`app/workers/outreach_tasks.py`), so a value set on the api alone puts the
   two processes on different hosts — M-20's shape.
3. Redeploy. The guard refuses to start on a malformed value.
4. Send one test email and click the unsubscribe link end to end (the release
   checklist already asks for this).

An agent cannot do any of step 1–3: R-S2 forbids a Render env-var change.

## Tests

`python3 -m pytest tests/test_recipient_link_domain.py -q` — 25 tests.

The compatibility contract is `TestNothingMovesUntilItIsSet`. Every live
deployment has the variable unset, and the **sealed**
`tests/test_compliance.py` and `tests/test_unsubscribe_headers_raw.py` assert
unsubscribe URLs built from `public_base_url`; the fallback is what keeps them
passing unchanged (R-G1, R-G2 — neither sealed file was touched).

## Open

- Not verified against a live deployment: no value is set anywhere, so the
  moved link has never been clicked by a recipient (R-S2).
- The link domain is deployment-wide. On a deployment serving several accounts
  (sign-up is open by default, M-1) every account's mail links to the same
  host, which can align with at most one sending domain.
- Nothing warns when the resolved link host and the sending domain differ,
  which is the condition that actually costs deliverability.
- `tests/test_recipient_link_domain.py` is not sealed (GAP-GATE-06).
