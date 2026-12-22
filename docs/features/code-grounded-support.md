# Code-grounded support agents

Status: implemented on the working tree, not committed, not wired to any channel.

## What it does

A support agent answers a question about Vectorae's software only from documents
generated from the source code. It never reads the source itself, and the model
never sees the source. When an answer shows that the code is wrong, the agent
opens a report for the team with one of three priorities.

## Pipeline

1. **Read (read-only).** `reader.py` lists `app/**/*.py` and reads files as bytes.
   It refuses symlinks, paths outside the repository, secret-named files (`.env*`,
   keys, `*secret*`), and files over 400 KB. It has no write method.
2. **Extract (AST only).** `extract.py` keeps names, signatures with type
   annotations, whether a parameter has a default (never its value), the first prose
   paragraph of a docstring, HTTP routes, `settings.*` reads, and numeric or boolean
   constants. It drops function bodies, string literals, default values, and
   docstring code examples.
3. **Render and redact.** `documents.py` builds one document per file with a source
   fingerprint and a `path:line` citation per symbol. `redact.py` withholds a document
   that contains fenced code or key material, and masks secret-shaped values.
4. **Retrieve.** `retrieve.py` is BM25 with identifier splitting (`daily_send_cap`
   matches "daily send cap"). The module path is weighted twice. Standard library only.
5. **Answer.** `answer.py` sends the top documents and the question (wrapped as
   untrusted text via `prompt_safety.block`) to `complete_json`. Then it applies
   guards in code, not in the prompt.

## Guards, in order

| Guard | Refuses when |
|---|---|
| retrieval | no document scores above `MIN_SCORE` (no model call) |
| grounding | any cited document id is not one the model was given |
| confidence | self-rated confidence is below 0.6 |
| output | the answer contains code fences, secret-shaped text, an address, or a link |
| problems | a reported defect cites any location that is not a real citation from a document seen |
| failure | the model raises, or the payload is malformed |

A refusal never names the guard that fired.

## Escalation

| Model severity | Team label | Meaning |
|---|---|---|
| urgent | Fix needed: urgent | data loss, security, full outage |
| high | Fix needed: as fast as possible | broken feature, no workaround |
| normal | Fix needed: when scheduled | everything else |

A separate "when fixed" notice (`resolved_notice`) is written for the customer once
the team marks a report fixed. Customer messages make no delivery promise. Team
messages carry no raw contact details, only an unkeyed SHA-256 prefix. That is
pseudonymous, not anonymous: a phone number has so little entropy that anyone holding
the team log can recompute the reference for every candidate number. A keyed HMAC
with a server-side secret is the fix, and is not yet written.

## Channels

`channels.py` shapes one answer for each channel. Voice is limited to 70 words with
markup stripped. WhatsApp is limited to 900 characters, email to 2,000, and web to
1,200. `service.py` is the single entry point (`CodeSupportService.handle`). A channel
adapter converts its inbound message to text, calls `handle`, and delivers `reply`.

## Decisions taken

- **Signatures are included.** Names, parameter names and type annotations are
  documentation, not implementation. Dropping them to bare names would make answers
  less precise. This is a judgement call the founders can tighten.
- **Deterministic extraction, not LLM summaries of code.** An LLM summary of code can
  reproduce the code it summarised; the AST extraction cannot.
- **Unverifiable problems are not escalated.** A reported defect whose evidence the
  agent cannot tie to a real citation is answered as unverified and not sent to the team.
- **No new dependency** (R-C3). Standard library plus existing `app.services` modules.

## Not done (needs a decision or an external account)

- **Channels are not wired.** No route, webhook or beat job calls `CodeSupportService`.
  Voice has Vapi and ElevenLabs in `app/integrations/voice_providers.py`, but the custom-LLM
  hook that would call this service is not written. WhatsApp and Gmail or SMTP adapters
  also need wiring. Each route is a separate PR (R-C2).
- **No sink for the team.** `JsonlSink` writes an append-only log. Email or chat delivery
  needs a recipient decision from the founders (R-C1).
- **Answer quality is not measured.** Tests use a fake model. An offline golden set
  and a live baseline need the GAP-EVAL-01 decision and spend approval.
- **Index is rebuilt in memory** on start. A cache keyed on the fingerprints would
  be the next step if build time matters.
- **Lawyer review.** Customer-facing wording about reports and fixes has not been
  reviewed.

## Tests

`tests/test_code_support.py` (57 tests, offline): reader refusals and symlink escape,
extraction (bodies, literals and defaults never kept), built documents containing no
source markers, redaction, retrieval ranking, every answer guard, channel limits,
escalation mapping and redaction, and the service end to end. The real repository
builds with no withheld documents, and the support module's prompt text does not
appear in its document.
