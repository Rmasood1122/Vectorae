# Answering a positive reply with two real times inside 48 hours

**Service** `app/services/reply_copilot.py` (`proposed_times`,
`_active_booking_page`, `clock_times_in`, `draft_problems`) · **Reads**
`app/services/calendar_service.py` (`available_slots`),
`app/services/lead_timezone.py` · **Tests**
`tests/test_reply_proposed_times.py` · **Flag** `reply_copilot_enabled` (still
off — see below) · **Rules** R-C1, R-G1, R-G2

## What the draft used to offer

Reply Copilot's prompt carried a `BOOKING LINK` and nothing else. The intent
guide for a positive reply said: "offer the booking link (if given) or suggest
finding a time."

Two problems with that as the answer to "yes, I'm interested":

* a link asks the prospect to do the work of choosing;
* and nothing stopped the model naming a time of its own. The guards checked
  banned words, forbidden phrases, placeholders, foreign links and unapproved
  claims about us — a sentence like "does 2pm Thursday work?" passed all of
  them, and may well have been a slot that was already booked.

## What the draft offers now

`proposed_times` returns up to **two** real free slots inside the next **48
hours**, and the prompt carries them as the only times the model may name.

The window is short on purpose: a meeting set more than a week out is missed at
roughly twice the rate of one set inside two days, so the *soonest* real slots
are worth more than the most convenient ones. Anything further out is what the
booking link is for — this never replaces it.

### The slots are real

They come from `calendar_service.available_slots`, so they already respect the
host's availability rules, existing bookings, `max_bookings_per_day` and
`calendar_min_notice_minutes`. Nothing new reads the calendar and nothing new
writes to it.

`available_slots` is asked for `PROPOSAL_WINDOW_HOURS // 24 + 1` days rather
than exactly 2, because it counts whole **local** days and asking for two can
stop short of the 48th hour in some zones. The horizon, not the day count,
bounds the answer.

`proposed_times` takes the first two slots inside the horizon and `break`s.
That is only correct while `available_slots` returns ascending starts, so that
contract is asserted directly
(`test_the_slot_list_is_sorted_so_taking_the_first_two_is_the_soonest_two`)
rather than assumed.

### Rendered in the lead's zone, with the zone named

`Mon 23 Nov, 9:00 AM (America/Chicago)`, via `lead_timezone.resolve`. "9:00" in
the host's zone is the one detail a prospect cannot check and will get wrong.
An unknown zone falls back to UTC rather than losing the slot.

### None available means none named

No booking page, no active page, no availability rule, no free slot in the
window, or a calendar that raises — all return `[]`, and the prompt then says
so in words: *name no time at all; offer the booking link or ask what suits
them*. A calendar error never blocks a draft, in line with the module's
existing "never blocks a send" posture.

## A time we did not offer is a false statement about our own calendar

This is the half that needed a guard rather than a prompt. If the model names a
time we did not offer, nothing downstream catches it: the prospect accepts, and
the slot is already gone.

`draft_problems` gains `offered_times`. When times **were** offered, any
specific clock time in the body that is not among them is a problem — "it names
a time we did not offer" — and the existing single repair attempt applies, so
the model gets one chance to rewrite before the draft is dropped.

`clock_times_in` compares hour, minute **and** half of the day, so 9:45 AM and
9:00 PM are both caught against an offered 9:00 AM. Any spelling of an offered
time is accepted (`9am`, `9 a.m.`, `9:00 AM`).

`_CLOCK_TIME` deliberately requires am/pm. A bare "does Tuesday at 10 suit?" is
**not** matched, and durations ("it takes 15 minutes") are not mistaken for
times.

### The guard engages only when times were offered

`offered_times` defaults to `None`, and with nothing on the table the check
does not run. That is not a loophole left open for convenience — it is required
behaviour: the **sealed**
`tests/test_reply_copilot_strictness_guards.py::test_a_plain_answer_is_fine_without_a_library`
asserts `draft_problems("Happy to. Does Tuesday at 10 suit?", …) == []`. With
no slots offered, a soft question about a day is an ordinary question, not a
claim about our calendar.

Residual exposure, stated: with no booking page configured, a draft that names
a specific time is still not refused. Closing that means deciding that a reply
draft may never name a time the calendar did not produce, which changes sealed
behaviour and belongs in a gate PR (R-G1).

## The flag is still off

`reply_copilot_enabled` defaults to `False`, and this change does **not** flip
it. It cannot: the sealed `tests/test_reply_copilot.py` asserts
`system_settings.DEFAULTS["reply_copilot_enabled"][0] is False` at line 155,
and changing that default means editing a sealed file (R-G1) — its own gate PR
with a written justification.

So what shipped here is the *behaviour the feature has* once an operator turns
it on in `/admin/settings`, which needs no deploy. `reply_copilot_auto_send_allowed`
also stays off: a person still approves every answer before it is sent.

## What this does not do

* It does not **hold** a slot. Between the draft being written and the prospect
  replying, an offered slot can be taken — the same race
  `calendar_service` already documents for meetings created by hand from a
  proposed time.
* It does not send reminders. Those are `meeting_reminder_24h_enabled` and
  `meeting_reminder_1h_enabled`, both already on by default.
* It does not change which replies get a draft, the intent classifier, or the
  approve / edit / discard flow.
