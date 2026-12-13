# Scoring a drafted reply

Phase P13 of `docs/program/run-pipeline-v2/STEPS.yaml`, step **P13.5**. Step
P13.6 (letting a passing reply send itself) is **not** built and is not
approached by this change.

The owner's words: *"Then Draft reply looks Human written with no AI an AI
check that score if reply passed it send reply"*.

His clarification: he wants replies that read naturally, the way one person
talks to another. He is **not** asking to hide that AI is involved. Nothing
here tries to hide it, and a draft that denies AI involvement or says a human
wrote it **fails** a rule.

## What was built

One module, `app/services/reply_draft_score.py`. It takes one inbound mail and
one drafted answer and returns a verdict
(`app/services/reply_draft_score.py:695` (score)). It sends nothing, queues
nothing, approves nothing. Since 2026-12-13 the reply task calls it, behind a
switch that is off (see "Wiring").

## "If reply passed it send reply" is built as: passed → a person's queue

There is **no auto-send**. A passing verdict's next step is `review_queue`.
`Verdict.auto_send` is a property that always returns `False` and has no
setter (`app/services/reply_draft_score.py:133` (Verdict)). A test reads the
module's source and fails if it gains a way to transmit.

Reply Copilot's own switch, `reply_copilot_enabled`, still defaults to False
(`app/services/system_settings.py:391` (reply_copilot_enabled)) and that
default is pinned by the sealed `tests/test_reply_copilot.py`. Neither was
edited.

## The order

### 1. An opt-out is never answered

If the mail asks us to stop, unsubscribe or remove them, declines, or objects
in any wording, the verdict is `refused_opt_out` and the next step is
`unsubscribe_path`. The draft is not read. No model is called. No draft, score
or threshold changes this.

Three independent signals; any one is enough
(`app/services/reply_draft_score.py:334` (is_opt_out)):

- the stored routing class is `unsubscribe_request` or `not_interested`;
- the stored intent label is `unsubscribe`;
- the wording — Reply Copilot's detector
  (`app/services/reply_copilot.py:271` (opt_out_language)) **plus** a wider
  list here (`app/services/reply_draft_score.py:192` (_MORE_OPT_OUT)).

The prospect's words are read wherever they stand. Above the quote: the
quoted thread and our own footer ("Unsubscribe instantly…") are removed first
by `app/services/reply_copilot.py:240` (new_text), so our own footer quoted
back at us is not an opt-out. Below or between quoted lines: see the next
section.

### 1b. The gate fails safe (fixed 2026-12-13)

`new_text` keeps only what stands **above** the first quote header. A reply
typed below the quote —

    On Tue, Aug 11, 2026 at 9:00 AM Dana wrote:
    > Would Thursday suit?

    Please stop emailing me.

— therefore read as empty: no opt-out signal, and the draft went on to be
scored. `reply_copilot.py` was not to be edited, so the repair is here
(`app/services/reply_draft_score.py:276` (read_inbound)). Everything from the
first quote header down is cut into parts at each further header:

- header lines and `>` lines are nobody's new words;
- in a part whose quote is marked with `>`, a line without the mark is the
  prospect's own (a bottom-posted or interleaved reply). It is checked for
  opt-out wording and, if found, the verdict is `refused_opt_out` exactly as
  above;
- in a part with **no** `>` marks (Outlook's "Original Message", or HTML
  turned to text) our quoted mail and words typed under it look alike.
  Opt-out wording there is neither ours nor theirs on a machine's reading —
  our own copy may say "not interested? just say so" — so the mail is
  **held for a person**: not passed, and not unsubscribed on a guess.

A mail with no new text above the quote at all (empty, only a quote, or
answered below it) is also held: what was asked is not established
(`app/services/reply_draft_score.py:318` (cannot_be_read)). The verdict is
`not_scored`, next step `hold_for_person`, problem
`inbound_could_not_be_read`, and `hold_reason` carries a fixed sentence saying
the reply could not be read with confidence. No model is called.

Our own footer and region notice are removed from both kinds of part, quoted
with `>` or not, so a quoted copy of our unsubscribe line alone triggers
nothing.

The wider list exists because the existing detector, measured on 2026-12-13,
returns False for "pls stop", "quit emailing me", "this is spam", "I object to
this", "I do not wish to be contacted", "cease all communication", "lose my
email", "not interested" and "no thanks".

It is broad on purpose. A false positive costs one answer a person can still
write by hand. A false negative answers someone who told us to stop.

Tested: 136 phrasings refused, each before any model call, and 22 near-misses
that must stay answerable ("can you stop by Thursday", "a non-stop line",
"we opted for the bigger unit", "it went to my spam folder", "I'll pass this
along to Sara", "I was not interested last year, but things changed").

`app/services/reply_draft_score.py:353` (hand_to_unsubscribe) hands a refused
verdict's lead to the existing path,
`app/services/sequence_engine.py:775` (unsubscribe_lead): suppression on every
channel, the consent ledger, every enrollment stopped. For any other verdict
it does nothing. It is the only function in the module that changes data, and
it can only stop contact.

### 2. Deterministic checks on the draft

All run; every failure is reported; a draft with any failure is **never
scored** (`app/services/reply_draft_score.py:564` (draft_problems)).

| Code | Fails when |
|---|---|
| `draft_empty` | there is no text |
| `draft_is_not_an_email` | it is a refusal or a note to the operator stored as a body — `generated_copy_guard.found_markers` |
| `does_not_answer_what_was_asked` | the mail asks something and the draft neither takes it up nor says it will find out |
| `names_a_time_we_did_not_offer` | it names a time of day that is not one of the offered free slots; with none offered, any named time fails |
| `claims_an_attachment` | `generated_copy_guard.attachment_claims` |
| `claims_research_we_did_not_do` | `generated_copy_guard.research_claims` |
| `has_a_placeholder` | `generated_copy_guard.unrendered_placeholders` or `signoff_placeholders` |
| `not_signed_by_the_sender_on_record` | the closing paragraph is not signed with the sender's name on record |
| `no_sender_on_record` | no sender name is on record at all (next step: a person, not a rewrite) |
| `denies_ai_or_claims_human_authorship` | "I'm a real person, not an AI", "written by a human" |
| `uses_banned_words` | `reply_intelligence.find_banned_words` |

The attachment, research, placeholder and not-an-email checks are
`generated_copy_guard`'s own functions, **called, not copied** (a test spies
on all five). The send path and this verdict therefore cannot disagree about
what those words are.

Times read as times: "3pm", "2:30 PM", "14:30", "noon", and a bare hour after
"at" in a sentence naming a day ("Thursday at 10"). "At 10 sites" is not a
time (`app/services/reply_draft_score.py:456` (unoffered_times)). This is
stricter than Reply Copilot's own check, which only looks when times were
offered and only at am/pm forms.

### 3. The naturalness score

One model call, only for an answerable mail and a clean draft. It returns an
integer 0–100 and up to five short reasons
(`app/services/reply_draft_score.py:656` (_naturalness)).

- The score can only **lower** a clean draft to a fail. It cannot promote a
  draft a rule rejected — such a draft never reaches it.
- A call that raises, or returns anything but an integer 0–100, leaves the
  draft `not_scored`: waiting for a person, not approved.
- **The call is metered (fixed 2026-12-13).** It used to run outside any
  usage scope, so the account's daily AI cap never counted it. `score` now
  takes `session` and `owner_user_id` (both optional, keyword-only) and makes
  the call inside `usage_meter.user_scope` under Reply Copilot's existing
  purpose `reply_copilot`, which is in `app/services/usage_meter.py:69` (ACCOUNT_CAPPED_PURPOSES). A call the cap refuses leaves the draft
  `not_scored`. Without **both** parameters no model is called: the opt-out
  gate and the rules still decide, and a clean draft comes back `not_scored`
  with a `hold_reason` saying nobody was named to count the call against.
  The scope writes: a recorded call adds `api_usage` rows and **commits the
  caller's session** on the way out.
- The bar is 70 (`app/services/reply_draft_score.py:88` (PASS_SCORE)). A
  caller may raise it; nothing may set it below 60.

**70 is a starting value, not the owner's decision.** He has not said what
"passed" means; STEPS.yaml lists that as an open question.

The instruction scores writing quality only: answers what was asked, specific
to this mail, plain words, no filler, no hype. It tells the model in so many
words not to reward a draft for hiding or denying AI involvement
(`app/services/reply_draft_score.py:603` (_SYSTEM)).

## Owner decisions (2026-12-13)

Both were typed by the owner in the working session on 2026-12-13. They
replace the two open questions this spec used to carry.

1. **A "not interested" style reply is suppressed permanently.** A decline
   ("not interested", "no thanks", "not for us", "we'll pass") is treated as
   an opt-out: the verdict is `refused_opt_out` and
   `app/services/reply_draft_score.py:353` (hand_to_unsubscribe) hands the
   lead to the existing unsubscribe path, which suppresses the address on
   every channel. Before this decision a decline stopped the sequence without
   suppressing. It takes effect when `hand_to_unsubscribe` is wired.
2. **A reply draft is signed with the sender on record before it is scored.**
   Reply Copilot's prompt says "no signature"
   (`app/services/reply_copilot.py:587` (no signature)), so every one of its
   drafts failed `not_signed_by_the_sender_on_record`. The caller now passes
   the draft through `app/services/reply_draft_score.py:537` (with_signature)
   first, scores the **signed** text, and stores that signed text as what a
   person reviews. `with_signature` is pure and idempotent, puts the name on
   a line of its own (above a `--` footer if there is one), and never invents
   a name: with no sender on record it returns the draft unchanged and the
   existing `no_sender_on_record` failure stands (next step: a person).

## Untrusted text (R-L5)

The inbound mail is a stranger's text; the draft was written by a model that
read it. Both go into the prompt between `prompt_safety` markers, under its
notice (`app/services/prompt_safety.py:52` (block)). Tested with a mail that
tries to close the block and raise its own score. The model is reached only
through `anthropic_client.get_client()`.

## Logs

One event per verdict: outcome, problem codes, score. No subject, body, name
or address (M-108; the test reads both `caplog` and structlog).

## Limits

- **"Answers what was asked" is a heuristic.** It catches a draft that
  ignores the question. It does not catch a wrong answer. Any honest "I'll
  find out and come back to you" passes it.
- **A sales objection is still answerable.** "Too expensive" or "we already
  have a vendor" is not an opt-out here, matching Reply Copilot's existing
  rule. "Not interested", "no thanks", "not for us" and "we'll pass" are. If
  the owner means that *no* objection of any kind is ever answered, that is
  one line to add to `OPT_OUT_ROUTING` and a decision for him.
- **A draft signed with a different name** is signed again with the name on
  record, so it carries two names. A person sees it in the review queue.
- **A reply answered only below the quote is held, not scored**, even when it
  is an ordinary question. A person reads it.
- **A top-posted reply that ALSO writes between the quoted lines** is scored
  against its top part only; the lines in between are checked for opt-out
  wording and nothing else.
- **A quote whose `>` mark was lost on a wrapped line** reads as the
  prospect's own line. If that fragment holds opt-out wording the mail is
  refused as an opt-out. Rare, and it errs toward stopping contact.
- **A bare "No." is not treated as an opt-out.** It may be answering a
  question we asked. The routing class is expected to carry that case.
- **A wrong but well-formed sender name** in the body (not the sign-off) is
  not caught. Neither is a wrong fact that is not an attachment, research or
  time claim.
- **The score is unmeasured.** No live model has scored anything; the offline
  suite scripts the answer. Whether 70 separates good from bad is unknown
  until a live evaluation, which GAP-EVAL-01 blocks.
- The verdict is returned, not stored. There is no column for it.
- Non-English opt-outs: a handful of German, French and Spanish forms only.

## Tests

`tests/test_reply_draft_score.py` — offline, synthetic data, `fake_claude`.
Sabotages were each run and each turned tests red: removing the opt-out gate
(146), ignoring rule failures (20), treating a model failure as a pass (13),
not wrapping the mail (1), and reading only the text above the quote (11).

## Wiring (done 2026-12-13, off by default)

Call site: `app/workers/reply_tasks.py` (score_new_draft), called right after
`reply_copilot.draft_for_reply`
(`app/workers/reply_tasks.py:89` (draft_for_reply)). Tests:
`tests/test_run_pipeline_v2_reply_scoring.py`.

1. **Flag.** `reply_draft_scoring_enabled`, default **False**. It is read only
   when Reply Copilot (`reply_copilot_enabled`, also off by default) has just
   created a draft. Off = no scoring code runs, the draft is stored as Reply
   Copilot wrote it and the task's result has no `copilot_score` key.
2. **Sign, then score.** A draft still `pending` is signed with
   `with_signature(draft_body, sender_identity.for_strategy(...))`, the signed
   text is stored by a conditional update, and `score(...)` is called on it
   with the same sender, the draft's stored proposed times, the task's
   `session` and the draft's owning account as `owner_user_id`.
3. **Passed, failed or not scored** → the draft stays `pending` in the Reply
   Copilot queue for a person. Nothing is approved, queued or sent; the
   function contains no call that could.
4. **Refused (opt-out)** → `hand_to_unsubscribe` (the existing
   `sequence_engine.unsubscribe_lead`), and the pending draft is discarded.
5. **Never fails the reply task.** Any error is `{"status": "failed"}` in the
   result and the reply is classified as before.

Limits of the wiring:

- **The verdict is not stored.** It is returned in the task's result and
  logged as codes; a person looking at the queue does not see the score or
  the problems. Storing it needs a column on `reply_drafts`.
- **Reply Copilot's own auto-send runs first.** `draft_for_reply` decides
  auto-send inside itself, before this step. A draft it already approved is
  not signed and not put to the model; only the opt-out gate is applied to it,
  which can stop contact but cannot recall a message already queued. Auto-send
  needs its own switch and the account's opt-in, both off by default.
- **A redelivered reply is not scored again** (Reply Copilot reports the draft
  as existing), so a scoring call that failed is not retried.
- **Gate PRs.** Auto-send (P13.6) needs `reply_copilot_enabled`, pinned by a
  sealed test. Sealing `tests/test_reply_draft_score.py` as a legal guard
  (R-G5) is also a gate PR.
