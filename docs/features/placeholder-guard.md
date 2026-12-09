# Unrendered-placeholder guard

A model-written email that carries a template token nothing substitutes is
**held**, not sent. Fifth check in `app/services/generated_copy_guard.py`
(`check_placeholder`), beside `check`, `check_attachment`, `check_research`
and `check_signoff`.

## The defect

A live step brief on a production account carried the literal
`[prospect_company]` and `[prospect_company_type]`:

> "You run [prospect_company]. I'll keep this short: ... We've done this for
> 20 years for companies like [prospect_company_type]."

**Square brackets are not this product's merge syntax.** The only substitution
anywhere is numeric `{{n}}` on the WhatsApp approved-template path
(`app/services/message_personalization.py` (preview_whatsapp_body), fed by the
five `lead.*` sources in `_LEAD_FIELDS`). The **email** body is returned whole
by the model — `render_message` returns `data["body"]` unchanged — nothing
rewrites a token in it, and `industry` is in **neither** field map. So a bracket
token in a brief is text the model is asked to work around: sometimes it
rewrites it, sometimes it passes it through, and "You run [prospect_company]"
reaching a paying client's prospect is a credibility event.

### Why the four earlier checks miss it

`check` asks "is this an email", and an email with a leaked token is an email.
`check_attachment` and `check_research` each look for one specific lie.
`check_signoff` is the near miss, and the way it misses matters: whether it
fires at all depends on how long the email happens to be, because
`_PLACEHOLDER_TOKEN` needs a field name from `_FIELD` right after the bracket
(`prospect` is not in it) and `_SIGNOFF_BRACKETED` reads the **last five lines
only**. Measured on the real copy, the shorter render tripped on
`[prospect_company_type]` by accident of line position and never saw
`[prospect_company]`; on a realistic-length body all four return clean, pinned
by `test_the_live_brief_text_passed_every_earlier_guard`, so the exposure is a
fact in the suite rather than a claim here.

## What it does

`unrendered_placeholders(subject, body)` returns every token found, lower case,
in order; `check_placeholder` raises `GeneratedCopyHasPlaceholder` when that
list is non-empty. Run on the **final** rendered subject and body, inside
`send_message_impl`'s `if model_written_email:` block.

That scope is load-bearing. `model_written_email` is set on the
`_render_email_outbound` branch alone, so the check never sees a **WhatsApp**
approved template — which legitimately holds `{{1}}` until
`preview_whatsapp_body` substitutes it — nor LinkedIn, phone, a Reply Copilot
draft, the local-business win-back (which substitutes `{first_name}` itself at
`app/services/local_business.py` (CUSTOMER_WA_FIELDS)) or a saved opener, which
is the owner's own words. Running it on any of those would hold real traffic;
`test_the_send_path_checks_signoff_before_placeholder` pins it.

Called **after** `check_signoff` on purpose: `[Your Name]` keeps that check's
more specific hold and its remedy ("add a display name to the mailbox"), while
`[prospect_company]` gets this one's ("the brief carries a token nothing
fills"). The overlap is deliberate, and the seam was measured across both
checks: `check_signoff` alone owns `[title]`, `[job_title]` and `[Your Name]`
(its `_FIELD` applies **anywhere**, not only in the sign-off); this one alone
owns `[prospect_company]`, `[industry]`, `[city]`, `[location]`, `[domain]`,
`{{lead.company}}`, `{{1}}` and the author notes; both catch `[company]`,
`[first_name]`, `[sender_name]` and `[website]`. Nothing in that vocabulary
falls through, which is why `title` is deliberately **not** duplicated into
`_MERGE_WORD`.

## Precision is the whole job

This product sells to HVAC, plumbing, electrical and fire-protection
contractors, and **a false positive here silently stops a legitimate email**.
Same trap `check_attachment` had to avoid — it could not match the word
"attached" because an attached garage is ordinary copy (M-85) — and wider here,
because prose uses brackets constantly.

A rule matching "a bracketed thing" would hold real mail for `NFPA 25 [2023
edition]`, `[sic]`, `the checklist [PDF]`, `100 Example Street [Suite 4]`, `a
panel rated [200 A]`, `jobs under <2 hours`, `<dana@example.com>`,
`<https://calendly.com/dana/intro>` and `three of your vans [the newer ones]`.

So the target is an **unrendered template placeholder**, not a bracket. Five
shapes, each bounded so prose cannot reach it (`_PLACEHOLDER_SHAPES`):

| Shape | Catches | The bound, and why |
|---|---|---|
| dotted | `{{lead.company}}`, `[prospect.company]` | the first segment must be a **record name this product uses**, not "contains a dot" — `<calendly.com>` is a host and `[v1.2]` is a version |
| snake | `[prospect_company]`, `{first_name}`, `<company_name>` | one run of word characters joined by **underscores**, no spaces. The underscore does the work: bracketed prose is several words (`[the newer ones]`), one plain word (`[sic]`, `[ductless]`) or hyphenated (`[walk-through]`, `[AB-1042]`, `[2021-2024]`) |
| word | `[industry]`, `[company]`, `[insert industry]` | a **closed vocabulary** of merge-field words, optionally behind `insert/add/enter/your/my/our/the` and before `name/type/here`. Needed because these carry no underscore; closed so `[sic]` and `[PDF]` stay sendable |
| numeric | `{{7}}` | **double braces only** — the product's one real substitution shape. `{3}` in prose is left alone |
| author note | `TODO`, `FIXME`, `XXX`, `lorem ipsum` | `XXX` is upper case only, so `XXXL` is a filter size. **`TBD` is deliberately excluded**: "price TBD" is ordinary business English and holding it would cost real mail for no credibility gain |

`tests/test_placeholder_guard.py` carries 19 negative controls of real-sounding
trade copy with brackets, each with the reason it is ordinary, and asserts every
one still sends. Add a shape only with a negative control beside it.

### Known bounds, stated so nobody rediscovers them

- `_OPEN` and `_CLOSE` do not pair, so `[x}` matches — a mismatched pair is
  itself a leak, not prose. Same behaviour as `check_signoff`, which shares
  those two constants. A bracketed file name with an underscore
  (`[invoice_2024.pdf]`) is held: rare in cold outbound, and an email from here
  cannot carry a file anyway.
- A placeholder written as prose with no brackets ("your company name here")
  is **not** caught: nothing tells it from a sentence, and `check_signoff`'s
  whole-line deny-list covers the sign-off case. Nor is a **wrong but
  well-formed** company name, for the reason `check_signoff` cannot tell a
  wrong name from a right one.

## Disposition: held, not failed

Per M-85, and identical to the three holds above it:

- `message.status` goes back to **`SCHEDULED`**. Not optional:
  `send_message_impl` sets `SENDING` before rendering, so a hold that moved
  only `scheduled_at` would strand the row in `SENDING` and it would never be
  dispatched again — worse than failing it. Pinned by
  `test_the_held_row_returns_to_scheduled_with_a_later_time`.
- `message.scheduled_at` moves out by `PLACEHOLDER_RETRY` (24 h): the same
  brief over the same data renders the same token, so an earlier retry only
  spends model budget before anyone can edit the brief. `message.error` starts
  `copy_unrendered_placeholder: ` and names what matched and what to do; one
  `compliance_audit_log` row, decision `held_copy_placeholder` — 21 characters,
  because that column is `String(30)` and SQLite does not enforce it (M-100).
- `pending_items.COPY_GUARD_REASONS` carries the prefix, so the hold is listed
  under **Needs approval → copy_guard_hold** with a reason rather than silently.

The remedy is a brief edit (`PATCH /sequences/{id}/steps/{step_no}`): the
message is written again at its next attempt and sends if clean
(`test_a_held_row_sends_once_the_next_render_is_clean`).

**No new API error code, no route change.** The hold writes a `messages.error`
**prefix**, not an HTTP error body, so nothing is registered in `ERRORS.md` §4
and `api_inventory.py` has nothing to regenerate (R-C7); the prefix is listed
in the §6 triage runbook beside the other three. M-54:
`check_agent_config.py` reads any `{"error": "<snake_case>"}` dict literal in
`app/` as an API error code, and this guard introduces none.

## Open: R-G5 sealing

`tests/test_placeholder_guard.py` pins a send-time hold, so R-G5 wants it in
the sealed list in `evals/compliance_testset.yaml` in the commit that
introduces it — which makes that commit a gate change (R-G1), not something a
feature branch may do. It is **not** sealed here. Same unresolved tension
already recorded as **GAP-GATE-06** for `tests/test_signoff_guard.py` and
`tests/test_generated_copy_guard.py`; this file joins that row and needs the
same founder decision and gate PR.
