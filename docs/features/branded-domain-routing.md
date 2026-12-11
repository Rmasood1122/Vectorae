# Branded links: ownership and routing are two different facts

**Status:** built, not merged. The code half is done and tested. The
**operator half is not done**, and until it is, no branded link can work on
any deployment — see "Turning it on".

## The defect, as a customer met it

A customer pointed `outreach.<their-domain>` at Vectorae, added the TXT
record we gave them, saw **Verified** in the product — and the link did not
load. They chased support twice.

Nothing was wrong with their DNS. `verify_domain` checked two unrelated
things and **OR-ed them**:

```python
ok = token in _txt_records(f"_leadpilot-verify.{domain}")
if not ok and target:
    ok = _cname(domain) == target
```

The TXT record proves the customer **controls** the domain. It routes no
traffic at all. So ownership alone set `domain_verified_at`, the UI printed
`verified`, and — worse — the UI hid the DNS instructions behind
`!data.domain_verified`, so the second record they still needed was
**removed from the screen** at the exact moment they stopped looking.

A third thing made it unfixable by the customer: `WHITE_LABEL_CNAME_TARGET`
was empty on this deployment (absent from `render.yaml` and `.env.example`,
default `""`). With no target, the CNAME branch was silently skipped and the
UI's one line about a CNAME was behind `data.cname_target &&`, so it never
rendered. **There was no address to point a domain at, and nothing said so.**

## What changed

**Two columns, not one** (migration `0130_workspace_domain_routing`):

| Column | Means | Proven by |
|---|---|---|
| `domain_verified_at` | ownership — the customer controls this domain | `TXT _leadpilot-verify.<domain>` carries their token |
| `domain_routing_verified_at` | routing — the hostname resolves to us | `CNAME <domain>` → the deployment's target |

`domain_verified_at` keeps its meaning and its data: ownership is all the
TXT ever proved. Every existing row simply reads as "not routed yet", which
is the truth for any domain verified by TXT alone.

**A status, not a boolean.** `domain_status(ws)` returns one of
`no_domain`, `not_configured`, `pending`, `ownership_only`, `routing_only`,
`live`. Only `live` loads. Each non-live status carries a sentence naming
what is missing, in `domain_problem`.

**Both records, always.** `domain_records(ws)` returns the TXT and the
CNAME whatever the status, each with its own `ok` flag and a `why`
explaining what it does. The UI shows the table until the domain is
**live**, not until ownership passes — that single `!domain_verified`
condition is what cost the customer a week.

**Only a live domain is served.** `branding_for_host` now requires both
columns. A domain we never saw route is not answered for.

**An unconfigured deployment says so.** With no `WHITE_LABEL_CNAME_TARGET`,
the status is `not_configured`, the routing record is **not offered**, and
the problem text names the variable. Asking a customer to CNAME a domain at
nothing is worse than saying the feature is not set up here.

**Nothing proven is ever un-proven by a failed check.** DNS belongs to the
customer and a timeout is not evidence a record was withdrawn. Only
changing the domain clears both columns (`update_branding`).

### Routing detection, and what it cannot see

`_routing_ok` prefers the CNAME, which is what we ask for. Where a provider
flattens it — an ALIAS/ANAME at an apex, or a proxy — there is no CNAME to
read, so the host's A records are compared with the target's.

A host behind a proxy that answers with the **proxy's** addresses (for
example Cloudflare's orange cloud) cannot be proven this way and reads as
**not routed**. That is deliberate: traffic may well reach us, but we cannot
see that it does, so we do not claim it. Such a customer turns the proxy off
to verify, or an operator confirms it by hand.

## Turning it on — the operator half, NOT done

This is required and is **not** something the code can do for itself.

1. **Set `WHITE_LABEL_CNAME_TARGET`** on the API service. On this
   deployment the web app is on Vercel (`www.calendarharvest.com` resolves
   to Vercel addresses, measured 2026-12-11), so the value is Vercel's CNAME
   host for custom domains. A self-hosted deployment (P0-D) has a different
   one, which is why there is no default.
2. **Add each customer's branded domain to the Vercel project.** Vercel
   issues no certificate for a hostname it does not know, so **HTTPS fails
   even with perfect DNS** until this is done. There is no code in this
   repository that does it; today it is manual, per domain. Automating it
   through Vercel's API is possible and is a separate decision — it means
   storing a Vercel token and letting a customer's input create a domain on
   our account.
3. **Then** the customer adds both records and presses Verify.

Until step 1 is done the product reports `not_configured`, which is honest
and is the whole point of that status.

## What this does NOT do

* **It does not issue certificates.** Step 2 above is manual.
* **It does not re-check periodically.** Verification is on demand; a domain
  whose DNS is later removed keeps its stored facts until someone re-points
  it. Nothing polls.
* **It does not fix a proxied host.** See above.
* **It does not migrate existing rows.** A domain verified by TXT alone
  keeps that proof and now reads `ownership_only` — correct, since it was
  never serving.
* **Its test file is not sealed** (GAP-GATE-06).

## Evidence

`tests/test_branded_domain_routing.py` — 16 tests. Four sabotages each turn
the right ones red: OR the two facts back together (6 red), hide the records
once ownership passes (2 red), serve on ownership alone (2 red), skip the
unconfigured check (1 red).

`tests/test_workspaces.py::test_white_label` asserted the defect — TXT
alone, `verified is True`, branded page served. It is **inverted, not
deleted**, with the requirement that changed named inline (M-62).
