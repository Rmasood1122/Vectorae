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
(`app/services/reply_draft_score.py:541` (score)). It sends nothing, queues
nothing, approves nothing. Nothing calls it yet (see "Wiring").

## "If reply passed it send reply" is built as: passed → a person's queue

There is **no auto-send**. A passing verdict's next step is `review_queue`.
`Verdict.auto_send` is a property that always returns `False` and has no
setter (`app/services/reply_draft_score.py:111` (Verdict)). A test reads the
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
(`app/services/reply_draft_score.py:215` (is_opt_out)):

- the stored routing class is `unsubscribe_request` or `not_interested`;
- the stored intent label is `unsubscribe`;
- the wording — Reply Copilot's detector
  (`app/services/reply_copilot.py:271` (opt_out_language)) **plus** a wider
  list here (`app/services/reply_draft_score.py:168` (_MORE_OPT_OUT)).

Only the prospect's new words are read: the quoted thread and our own footer
("Unsubscribe instantly…") are removed first by
`app/services/reply_copilot.py:240` (new_text), so our own footer quoted back
at us is not an opt-out.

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

`app/services/reply_draft_score.py:230` (hand_to_unsubscribe) hands a refused
verdict's lead to the existing path,
`app/services/sequence_engine.py:775` (unsubscribe_lead): suppression on every
channel, the consent ledger, every enrollment stopped. For any other verdict
it does nothing. It is the only function in the module that changes data, and
it can only stop contact.

### 2. Deterministic checks on the draft

All run; every failure is reported; a draft with any failure is **never
scored** (`app/services/reply_draft_score.py:414` (draft_problems)).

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
time (`app/services/reply_draft_score.py:333` (unoffered_times)). This is
stricter than Reply Copilot's own check, which only looks when times were
offered and only at am/pm forms.

### 3. The naturalness score

One model call, only for an answerable mail and a clean draft. It returns an
integer 0–100 and up to five short reasons
(`app/services/reply_draft_score.py:503` (_naturalness)).

- The score can only **lower** a clean draft to a fail. It cannot promote a
  draft a rule rejected — such a draft never reaches it.
- A call that raises, or returns anything but an integer 0–100, leaves the
  draft `not_scored`: waiting for a person, not approved.
- The bar is 70 (`app/services/reply_draft_score.py:81` (PASS_SCORE)). A
  caller may raise it; nothing may set it below 60.

**70 is a starting value, not the owner's decision.** He has not said what
"passed" means; STEPS.yaml lists that as an open question.

The instruction scores writing quality only: answers what was asked, specific
to this mail, plain words, no filler, no hype. It tells the model in so many
words not to reward a draft for hiding or denying AI involvement
(`app/services/reply_draft_score.py:453` (_SYSTEM)).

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

- **Every Reply Copilot draft fails the sender check today.** Its prompt says
  "no signature" (`app/services/reply_copilot.py:587` (no signature)), and
  this module requires the sender's name in the closing paragraph. Whoever
  wires the two must decide: sign the draft before scoring, or drop this
  check for unsigned drafts. `reply_copilot.py` was not to be touched here.
- **"Answers what was asked" is a heuristic.** It catches a draft that
  ignores the question. It does not catch a wrong answer. Any honest "I'll
  find out and come back to you" passes it.
- **A sales objection is still answerable.** "Too expensive" or "we already
  have a vendor" is not an opt-out here, matching Reply Copilot's existing
  rule. "Not interested", "no thanks", "not for us" and "we'll pass" are. If
  the owner means that *no* objection of any kind is ever answered, that is
  one line to add to `OPT_OUT_ROUTING` and a decision for him.
- **A decline is handed to the unsubscribe path**, which suppresses the
  address. Today "not interested" stops the sequence without suppressing.
  This is stricter and takes effect only if `hand_to_unsubscribe` is wired.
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

`tests/test_reply_draft_score.py` — 369 tests, offline, synthetic data,
`fake_claude`. Four sabotages were each run and each turned tests red:
removing the opt-out gate (146), ignoring rule failures (20), treating a
model failure as a pass (13), not wrapping the mail (1).

## Wiring (not done here)

1. **Flag — registered 2026-12-13, still off.** `reply_draft_scoring_enabled`,
   default **False**, is in `app/services/system_settings.py` (DEFAULTS); the
   default is pinned by `tests/test_run_pipeline_v2_flags.py`. Nothing calls
   `score` yet, so switching it on changes nothing until step 2 exists.
2. **Call site.** After `reply_copilot.draft_for_reply` creates a draft
   (`app/workers/reply_tasks.py:89` (draft_for_reply)), inside the
   account-capped `reply_copilot` usage scope: call `score(...)` with
   `sender_identity.for_strategy(...)` and the draft's stored proposed times.
3. **Passed** → the draft stays `pending` for a person. Nothing is approved.
4. **Refused** → `hand_to_unsubscribe`, and discard the draft.
5. **Gate PRs.** Auto-send (P13.6) needs `reply_copilot_enabled`, pinned by a
   sealed test. Sealing `tests/test_reply_draft_score.py` as a legal guard
   (R-G5) is also a gate PR.
