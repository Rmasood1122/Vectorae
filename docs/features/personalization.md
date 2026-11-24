# Feature Group 2 — Hyper-personalization

## LinkedIn posts in the first line
Right before an email is written (the send path, not sourcing — step 3 goes
out a week after step 1), `personalization_context.ensure_fresh` fetches the
lead's three most recent LinkedIn posts (cached 7 days) via **Unipile**, or the
**RapidAPI** scraper as a fallback, and stores them on the lead
(`linkedin_posts_json`). The prompt requires the email's first line to
reference one specific detail from them, accurately. `linkedin_url` is captured
from Apollo at sourcing and can be edited on the lead page.

Unipile needs a LinkedIn account to read through: the user's connected account
(Feature Group 5) or the admin's optional `reader_account_id`.

## Company news in the hook
**NewsAPI**, cached 3 days: the company name as an exact phrase, last 30 days,
and an article is kept only if the name appears in its title or description
(whole word). The prompt references it in the opening hook only if it plausibly
concerns this company.

### Precision (GAP-LV-05, fixed 2026-11-24)
A lead whose company read `GGES` was served **"gges 0.0.12 — Geography and
Environmental Science"** — a PyPI release page — as that prospect's news. The
name matched whole-word, the date was inside the window, and nothing else was
checked. That text feeds the outreach hook and Timing scoring, so a cold email
could open by congratulating a contractor on a Python package.

It was never a prompt-injection breach — `prompt_safety.block` wraps it (R-L5)
— so this is precision only. Precision here has a direction: a hook that is
wrong is worse than no hook, so every rule below fails **closed**. Four rules
now stand between a name match and a hook (`app/integrations/newsapi.py`,
`tests/test_news_precision.py`):

* **Source.** Package registries and code hosts (`pypi.org`, `npmjs.com`,
  `github.com`, `crates.io`, `readthedocs.io`, … — `NON_NEWS_HOSTS`) publish
  one page per release, titled with a bare project name. They are excluded at
  the query via NewsAPI's `excludeDomains` **and** again locally by host,
  because that parameter is advisory and aggregators re-publish those pages
  under their own host. Subdomains are covered; `notgithub.com` is not.
* **Shape.** A title that is a name followed by a version (`gges 0.0.12`,
  `acme-sdk v2.1.0-rc1`) or that carries release vocabulary (changelog, release
  notes, release candidate, "lands on PyPI") is a software artifact's
  publication, not company news. `Acme Fire 2026 outlook` is not a version.
* **Name.** A company whose name collapses to fewer than `MIN_CORE_CHARS` (4)
  characters once legal suffixes are dropped is too ambiguous to match on at
  all — `Arc`, `Arc, LLC` — and the provider is **not called** for one, so no
  credit is spent returning junk. This reuses `signal_radar.normalise_company`
  rather than copying it: that module decides whether a stored headline may be
  **cited**, this decides whether it is stored at all, and two copies would
  drift until the layers disagreed about whether a headline is about a lead.
* **Mention site.** A single-word company name must appear in the **title**. A
  one-word name is cheap to say in passing, and "…unlike Acme…" in a
  description is not Acme's news. A multi-word name may be in either.

The query also now sets `searchIn=title,description`, so a body-only match —
how a passing mention came to look like news — is not returned in the first
place.

Signal Radar (`signal_radar_enabled`) stays **off**: it is the A/B arm, and it
is the consumer of this data, so its own precision rested on this fix.

## Voice-matched messaging
Settings › Voice: paste up to five samples; Claude extracts a style profile
(tone, formality 1–5, vocabulary, sentence length, humour, habits). It is
appended to the **system prompt** of email rendering, WhatsApp variable filling
and the post-meeting follow-up (and LinkedIn/call scripts in later groups).
The samples are stored so they can be edited, but never reach an outreach
prompt — only the profile does.

## Personal Loom video for high-likelihood leads
Loom has no API to record on someone's behalf, so the honest version:
1. leads scoring above `loom_score_threshold` (75) after a sourcing batch get a
   personalised recording script, and the owner one `loom_requested` notification;
2. the user records in Loom and pastes the share link on the lead page;
3. sequence step 2 then carries a CTA to `/v?t=<token>` — a public page with the
   lead's first name and company that embeds the video.

No CTA is added until a real video exists. The page token is Fernet-encrypted;
the public endpoint is IP-rate-limited and returns only first name, company,
title and the embed URL.

## Audit
Each sent email records what it was written from in
`messages.personalization_json` (`linkedin_post_url`, `news_url`,
`style_profile`, `loom_cta`, and — with F02 Signal Radar on — `signal_radar`:
the signal offered and the one the claim engine tied the copy to; see
`f02-signal-radar.md`).

## Never blocks a send
An unconfigured provider is skipped; a failing one is logged and the email is
written without that input.
