# Pre-send sender authentication (GAP-DELIV-01)

**Status:** built 2026-12-12, branch `claude/sender-auth-check`. Not merged, not
deployed. The check runs by default; the resolver is reached over DoH.

## The defect this exists for

Measured through the connector on 2026-12-12, against production:

| | |
|---|---|
| Outreach emails sent, ever | 146 |
| Accepted by the receiving server | 144 |
| Bounced | 2 (1.4%) |
| Opens recorded | 2 |
| Replies / attributed outcomes | 0 |

A 1.4% bounce rate with a ~1% open rate is not mail being *rejected*. It is
mail being accepted and filed as spam. The cause was authentication:

```
calendarharvest.com   v=spf1 include:zohomail.com ~all          MX: Zoho
toplines.online       v=spf1 include:spf.protection.outlook.com
                      include:privateemail.namecheap.com ~all   MX: Outlook
```

Neither authorises Google, and neither published a Google DKIM key
(`google._domainkey.<domain>` absent / NXDOMAIN). Both publish
`_dmarc` with `p=none`, which is precisely the setting that keeps
unauthenticated mail flowing with no bounce and no alarm.

Meanwhile `app/integrations/gmail.py` (`build_mime`) sets
`mime["From"] = account.email_address` — the connected Gmail mailbox's own
address — and this account has **zero** custom SMTP mailboxes, so M-70's
priority order falls through to Gmail.

Open tracking was ruled out as the explanation before blaming delivery:
`open_tracking_enabled` defaults `True` (`app/services/system_settings.py`), and
`compliance_region.open_tracking_allowed` only fails closed for
`email_network` leads, which these are not. The pixel was being injected.

**Nothing in the product checked, so nothing warned.** That is the gap.

## What the check decides

`app/services/sender_auth.py` answers one question: could a receiving server
authenticate mail that *this channel* sends as *this domain*?

| Verdict | Means | Holds a message? |
|---|---|---|
| `aligned` | SPF authorises the channel **and** a DKIM key is published | no |
| `misaligned` | the domain's records exist and do **not** authorise it | yes, by default |
| `consumer_mailbox` | the From domain is consumer webmail | no, by default |
| `unknown` | a DNS lookup did not answer | **never** |
| `unsupported` | the channel's infrastructure is not on record | **never** |

It does **not** verify a DKIM signature — that needs a message in flight — and
it does **not** read DMARC policy: a domain with aligned SPF and DKIM passes
DMARC whatever `p=` says.

### Why `consumer_mailbox` is its own verdict

`gmail.com` authenticates perfectly; calling it an alignment failure would be
false and the remedy is different. Cold B2B outreach from a free mailbox is
filtered on reputation, so whether it should stop a send is a product decision
(R-C1) — reported always, held only if an operator asks.

### Why custom SMTP is `unsupported`

A custom SMTP mailbox may be relayed by any provider in the world and we store
no record of which, so there is no include to look for. Guessing here would
hold real mail. Only Gmail and Microsoft 365 have known infrastructure:

| Channel | SPF include | DKIM selector |
|---|---|---|
| `gmail` | `_spf.google.com`, `_spf.gmail.com` | `google` |
| `microsoft365` | `spf.protection.outlook.com` | `selector1`, `selector2` |

## Fail-open, deliberately

A failed lookup returns `unknown` and the message sends. Three reasons:

1. The send queue must not stall on a slow resolver. The worker has been
   OOM-killed for less (M-38).
2. This is a deliverability check, not a compliance one. R-L1 guards the
   compliance path and nothing here touches it — no suppression, consent,
   unsubscribe or approval check is added, removed or reordered.
3. `hold_reason` is wrapped so it **cannot raise**. A resolver that throws, a
   settings read that fails, an account shape it does not recognise — all end
   as "let it send", logged.

The module's central distinction is that a `TxtLookup` returns `None` for a
**failed** lookup and `[]` for a name that resolved and carries no record.
Conflating them would hold every message whenever DNS hiccupped; sabotaging
that one line turns three tests red, one of them end to end.

## Where it runs

In `app/workers/outreach_tasks.py`, immediately after `_account_for_strategy`
chooses the mailbox and **before** the `SCHEDULED -> SENDING` claim. That
placement is load-bearing:

- a hold leaves the row `SCHEDULED`, so it needs no rescue out of `SENDING`
  (M-85, which cost a stranded row the first time);
- nothing has been rendered yet, so a message that cannot be delivered spends
  no model budget.

A held message is deferred to tomorrow's send window with the reason on the
row, prefixed `send_holds.SENDER_AUTH_PREFIX` — kept, never dropped, never
failed, and the existing `_SENDER_DEFERRALS` reset clears the reason once it no
longer applies. The audit decision is `deferred_sender_auth`: **20 characters**,
because `compliance_audit_log.decision` is `String(30)` and SQLite does not
enforce it, so the obvious `deferred_sender_unauthenticated` (31) would have
passed the entire offline suite and failed on PostgreSQL at the first insert
(M-100).

## Settings

Operator-settable in `/admin/settings`, no deploy:

| Key | Default | Effect |
|---|---|---|
| `sender_auth_check_enabled` | `True` | run the check at all |
| `sender_auth_hold_misaligned` | `True` | hold on a definite negative |
| `sender_auth_hold_consumer_mailbox` | `False` | hold mail from consumer webmail |

In `app/config.py` (deployment-level): `doh_resolver_url`
(default `https://dns.google/resolve`), `sender_auth_dns_timeout_seconds`
(4.0), `sender_auth_cache_seconds` (3600).

## Why DoH and not a DNS library

`dnspython` reaches this container only as a transitive dependency of
`email-validator` and is declared in **neither** `requirements.txt` nor
`pyproject.toml`. Importing it directly would make it an undeclared *direct*
dependency — M-20's trap, where the image and CI install different sets and
production fails at import — and declaring it needs approval (R-C3). `httpx` is
declared for both. DoH also works where egress blocks UDP 53.

The verdict is cached process-locally with a TTL, so it empties on every worker
restart (M-23). That is the right trade: the result is a DNS fact that changes
rarely, a stale allow lasts at most one TTL, and the alternative is a migration
for a cache. A failed lookup is cached for 60 s only — caching `unknown` for an
hour would turn one slow resolver into an hour of unchecked sending.

## Offline suite

`tests/conftest.py` gains an autouse `no_sender_auth_dns` fixture that refuses
the resolver, on the same pattern as `no_market_intel_fetch`, which
`no_external_network`'s own failure message names as the precedent. Without it
every send-path test would reach `dns.google` and fail at teardown (M-26).
Refusing is safe because `hold_reason` cannot raise, so what those tests
exercise is the production fail-open path. Tests of the feature pass an explicit
`txt=` and never reach it.

## Evidence

- `tests/test_sender_auth.py` — **48 passed**: the verdict (including both live
  records byte for byte), SPF, DKIM, fail-open, the consumer verdict, the
  cache, the query-name guard, and **8 end-to-end tests through the real send
  path**.
- Sabotage 1, send-path hook disabled → **3 red**, including two end to end.
- Sabotage 2, `None` conflated with `[]` → **3 red**, including one end to end.
- Send-path and compliance regression set (`test_no_sender_deferral`,
  `test_sender_account_priority`, `test_compliance`, `test_compliance_rules`,
  `test_deliverability_autopilot`, `test_outreach_segment`, `test_send_stagger`,
  `test_send_stagger_per_account`, `test_sender_auth`) → **287 passed**.
- One existing test updated, not weakened:
  `test_no_sender_deferral.py::test_the_send_path_clears_every_sender_deferral`
  pinned the deferral-prefix set at two members and now pins three. The
  requirement that changed is named in the test (M-62); its subset assertion,
  which does the real work, is untouched.

## Open / not done

- **No UI and no route.** A held message's reason is on the row and in the
  worker log; it does not appear in `/admin/settings` or the pipeline health
  report. Surfacing it as a health-report finding is the obvious next step and
  is deliberately not in this change (R-C1).
- **Nothing warms up a sender.** This refuses mail that cannot authenticate; it
  says nothing about volume, and 96 messages in three hours from a cold
  identity is its own problem.
- **The test file is not sealed** (R-G5 / GAP-GATE-06): sealing means editing
  the sealed `evals/compliance_testset.yaml`, which a feature task may not do.
  It is a deliverability guard rather than a legal one, so the question is
  whether it belongs in that list at all — founders decide.
- **SPF `include:` chains are not expanded.** A domain that authorises Google
  only through a nested include one level down reads as `misaligned`. No such
  configuration was seen in the two live records; expanding the chain means
  several more lookups per check and is not done.
- **Not verified against a live resolver** from this container: its DNS answers
  only A/AAAA, so every verdict here was driven through an injected table. The
  two live records were read over DoH and are reproduced in the tests verbatim.
