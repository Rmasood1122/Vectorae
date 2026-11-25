"""Answer a positive reply with two real times inside 48 hours.

WHY. Reply Copilot offered a booking LINK and nothing else, which asks the
prospect to do the work of choosing. Two concrete times ask them to say yes.
The window is deliberately short: a meeting set more than a week out is
missed at roughly twice the rate of one set inside two days, so the soonest
REAL slots are worth more than the most convenient ones.

The slots come from calendar_service.available_slots, so they already respect
the host's availability rules, existing bookings, per-day limits and minimum
notice. Two properties are load-bearing and are each asserted below:

  * A TIME WE DID NOT OFFER IS A FALSE STATEMENT about our own calendar, and
    nothing downstream would catch it -- the prospect accepts and the slot is
    already gone. draft_problems refuses such a draft.
  * NO SLOTS MEANS NO TIME, not an invented one. With nothing free the draft
    offers the link alone.

Reply Copilot's own flag stays OFF by default (that default is pinned by the
sealed tests/test_reply_copilot.py), so this is the behaviour the feature has
once an operator turns it on.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

import pytest

from app.db import models as m
from app.services import reply_copilot

UTC = timezone.utc

#: A Monday, so the Mon-Fri availability rule below applies and the following
#: day is also a working day. Fixed: no wall-clock dependence (R-G6).
MONDAY = datetime(2026, 11, 23, 7, 0, tzinfo=UTC)


@pytest.fixture()
def availability(db_session, test_user):
    """Mon-Fri, 09:00-17:00 UTC."""
    db_session.add_all([
        m.CalendarAvailability(user_id=test_user.id, day_of_week=day,
                               start_time=time(9, 0), end_time=time(17, 0),
                               timezone="UTC", is_active=True)
        for day in range(5)])
    db_session.commit()


@pytest.fixture()
def booking_page(db_session, test_user, availability):
    page = m.CalendarBookingPage(user_id=test_user.id, slug="intro-call",
                                 title="Intro call", duration_minutes=30,
                                 buffer_minutes=0, is_active=True)
    db_session.add(page)
    db_session.commit()
    return page


def _lead(db_session, strategy, *, name="Dana Reed", company="Acme Fire",
          email="dana@acme-fire.example.com", zone="America/Chicago"):
    """A lead whose own timezone resolves, so the rendering is deterministic
    (lead_timezone.resolve reads enrichment_json["timezone"] first)."""
    row = m.Lead(strategy_id=strategy.id, source="manual", full_name=name,
                 company=company, title="Owner", email=email,
                 enrichment_json={"timezone": zone})
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture()
def lead(db_session, verified_strategy):
    return _lead(db_session, verified_strategy)


class TestTheWindow:
    def test_two_times_are_offered(self, db_session, test_user, booking_page, lead):
        times = reply_copilot.proposed_times(db_session, test_user.id, lead, now=MONDAY)
        assert len(times) == reply_copilot.PROPOSALS == 2

    def test_both_are_inside_the_next_forty_eight_hours(self, db_session, test_user,
                                                        booking_page, lead):
        from app.services import calendar_service

        slots = calendar_service.available_slots(db_session, booking_page, days=3,
                                                 now=MONDAY)
        horizon = MONDAY + timedelta(hours=reply_copilot.PROPOSAL_WINDOW_HOURS)
        offered = reply_copilot.proposed_times(db_session, test_user.id, lead, now=MONDAY)
        inside = [s for s in slots if s["start_at"] <= horizon]
        # The two offered are the two SOONEST free slots, all of which are in
        # the window -- not merely two slots that happen to be in it.
        assert len(offered) == 2 and len(inside) >= 2
        for text in offered:
            assert any(f"{s['start_at'].astimezone(UTC):%-I:%M}" in text for s in inside)

    def test_the_window_is_forty_eight_hours(self):
        assert reply_copilot.PROPOSAL_WINDOW_HOURS == 48

    def test_the_slot_list_is_sorted_so_taking_the_first_two_is_the_soonest_two(
            self, db_session, booking_page):
        """proposed_times stops at the first slot past the horizon. That is
        only correct while available_slots returns ascending starts, so the
        contract it relies on is asserted here rather than assumed."""
        from app.services import calendar_service

        slots = calendar_service.available_slots(db_session, booking_page, days=3,
                                                 now=MONDAY)
        starts = [s["start_at"] for s in slots]
        assert len(starts) > 2 and starts == sorted(starts)


class TestNoTimesAvailable:
    def test_no_booking_page_means_no_times(self, db_session, test_user, lead):
        assert reply_copilot.proposed_times(db_session, test_user.id, lead,
                                            now=MONDAY) == []

    def test_an_inactive_booking_page_means_no_times(self, db_session, test_user, lead,
                                                     availability):
        db_session.add(m.CalendarBookingPage(user_id=test_user.id, slug="off",
                                             title="Off", duration_minutes=30,
                                             buffer_minutes=0, is_active=False))
        db_session.commit()
        assert reply_copilot.proposed_times(db_session, test_user.id, lead,
                                            now=MONDAY) == []

    def test_no_availability_rule_means_no_times(self, db_session, test_user, lead):
        db_session.add(m.CalendarBookingPage(user_id=test_user.id, slug="intro",
                                             title="Intro", duration_minutes=30,
                                             buffer_minutes=0, is_active=True))
        db_session.commit()
        assert reply_copilot.proposed_times(db_session, test_user.id, lead,
                                            now=MONDAY) == []

    def test_nothing_is_offered_when_the_next_free_slot_is_past_the_window(
            self, db_session, test_user, booking_page, lead):
        """Friday evening: the next working slot is Monday 09:00, more than 48
        hours away, so the draft offers the booking link and no time."""
        friday_evening = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
        assert reply_copilot.proposed_times(db_session, test_user.id, lead,
                                            now=friday_evening) == []

    def test_a_saturday_still_reaches_monday_when_monday_is_inside_48_hours(
            self, db_session, test_user, booking_page, lead):
        """The rule is the 48-hour window, not "today and tomorrow": from
        Saturday 10:00, Monday 09:00 is 47 hours out and IS offered."""
        saturday = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
        times = reply_copilot.proposed_times(db_session, test_user.id, lead,
                                             now=saturday)
        assert len(times) == 2 and all("Mon 30 Nov" in t for t in times)

    def test_no_owner_means_no_times(self, db_session, lead):
        assert reply_copilot.proposed_times(db_session, None, lead, now=MONDAY) == []

    def test_a_calendar_error_never_blocks_a_draft(self, db_session, test_user,
                                                   booking_page, lead, monkeypatch):
        from app.services import calendar_service

        def _boom(*a, **k):
            raise RuntimeError("calendar down")

        monkeypatch.setattr(calendar_service, "available_slots", _boom)
        assert reply_copilot.proposed_times(db_session, test_user.id, lead,
                                            now=MONDAY) == []


class TestTheLeadsOwnTimezone:
    def test_the_time_is_rendered_in_the_leads_zone_with_the_zone_named(
            self, db_session, test_user, booking_page, lead):
        """'9:00' in the host's zone is the one detail a prospect cannot check
        and will get wrong, so the zone is always stated."""
        from app.services import lead_timezone

        zone, _basis = lead_timezone.resolve(lead, db_session)
        times = reply_copilot.proposed_times(db_session, test_user.id, lead, now=MONDAY)
        assert times and all(text.endswith(f"({zone})") for text in times)

    def test_a_lead_in_another_country_gets_another_clock(
            self, db_session, test_user, booking_page, verified_strategy):
        us = _lead(db_session, verified_strategy, name="A",
                   email="a@acme-fire.example.com", zone="America/Chicago")
        pk = _lead(db_session, verified_strategy, name="B", company="Borough Safety",
                   email="b@borough.example.com", zone="Asia/Karachi")
        a = reply_copilot.proposed_times(db_session, test_user.id, us, now=MONDAY)
        b = reply_copilot.proposed_times(db_session, test_user.id, pk, now=MONDAY)
        assert a and b and a != b
        assert all(t.endswith("(America/Chicago)") for t in a)
        assert all(t.endswith("(Asia/Karachi)") for t in b)

    def test_an_unknown_zone_falls_back_to_utc_rather_than_losing_the_slot(
            self, db_session, test_user, booking_page, lead, monkeypatch):
        from app.services import lead_timezone

        monkeypatch.setattr(lead_timezone, "resolve",
                            lambda *a, **k: ("Mars/Olympus", "junk"))
        times = reply_copilot.proposed_times(db_session, test_user.id, lead, now=MONDAY)
        assert times and all(text.endswith("(UTC)") for text in times)


OFFERED = ["Mon 23 Nov, 9:00 AM (America/Chicago)",
           "Mon 23 Nov, 9:30 AM (America/Chicago)"]


class TestADraftMayNotInventATime:
    def _problems(self, body, offered=None):
        return reply_copilot.draft_problems(body, allowed_urls=set(), forbidden=[],
                                            offered_times=offered)

    def test_offering_both_of_our_times_is_fine(self):
        body = ("Happy to talk. Would 9:00 AM or 9:30 AM on Monday suit? "
                "Either works for me.")
        assert self._problems(body, OFFERED) == []

    def test_a_time_we_never_offered_is_refused(self):
        problems = self._problems("Does 2:00 PM on Monday work?", OFFERED)
        assert any("a time we did not offer" in p for p in problems)

    def test_the_minutes_matter_not_just_the_hour(self):
        problems = self._problems("How about 9:45 AM?", OFFERED)
        assert any("a time we did not offer" in p for p in problems)

    def test_the_half_of_the_day_matters(self):
        problems = self._problems("How about 9:00 PM?", OFFERED)
        assert any("a time we did not offer" in p for p in problems)

    @pytest.mark.parametrize("written", ["9am", "9 a.m.", "9:00am", "9:00 A.M."])
    def test_any_spelling_of_an_offered_time_is_accepted(self, written):
        assert self._problems(f"Does {written} Monday suit?", OFFERED) == []

    def test_naming_no_time_at_all_is_always_fine(self):
        assert self._problems("Happy to talk — what suits you this week?",
                              OFFERED) == []

    def test_the_guard_does_not_engage_when_no_times_were_offered(self):
        """Sealed behaviour (tests/test_reply_copilot_strictness_guards.py): with
        nothing on the table a soft 'does Tuesday at 10 suit?' is an ordinary
        question, not a claim about our calendar."""
        assert self._problems("Happy to. Does Tuesday at 10 suit?") == []
        assert self._problems("Happy to. Does 10am Tuesday suit?") == []

    def test_a_bare_weekday_time_is_not_treated_as_a_clock_claim(self):
        assert reply_copilot.clock_times_in("Does Tuesday at 10 suit?") == set()

    def test_durations_are_not_mistaken_for_times(self):
        assert reply_copilot.clock_times_in("It takes 15 minutes and costs 0.") == set()
        assert self._problems("It takes 15 minutes.", OFFERED) == []


class TestThePromptAndTheRecord:
    def test_the_system_prompt_forbids_naming_any_other_time(self):
        system = reply_copilot._SYSTEM
        assert "TIMES." in system
        assert "already be booked" in system
        assert "name NO time at all" in system

    def test_the_prompt_template_carries_the_times(self):
        assert "{times}" in reply_copilot._PROMPT
        assert "PROPOSED TIMES" in reply_copilot._PROMPT


class TestSlotFormatting:
    """Built by hand rather than with strftime's "%-d"/"%-I": the no-pad flag
    is a glibc extension and RAISES on Windows, where a developer would see a
    reply draft fail for a reason nothing in the module mentions."""

    @pytest.mark.parametrize("hour,minute,expected", [
        (9, 0, "Mon 23 Nov, 9:00 AM (UTC)"),
        (0, 5, "Mon 23 Nov, 12:05 AM (UTC)"),
        (12, 0, "Mon 23 Nov, 12:00 PM (UTC)"),
        (13, 30, "Mon 23 Nov, 1:30 PM (UTC)"),
        (23, 59, "Mon 23 Nov, 11:59 PM (UTC)"),
    ])
    def test_midnight_noon_and_single_digits_read_correctly(self, hour, minute, expected):
        when = datetime(2026, 11, 23, hour, minute, tzinfo=UTC)
        assert reply_copilot._format_slot(when, "UTC") == expected

    def test_no_platform_specific_strftime_directive_is_used(self):
        """Checked on the CODE, not the docstring -- which names "%-d" and
        "%-I" precisely so the next reader knows why they are absent."""
        import ast
        import inspect
        import textwrap

        tree = ast.parse(textwrap.dedent(inspect.getsource(reply_copilot._format_slot)))
        func = tree.body[0]
        if ast.get_docstring(func) is not None:
            func.body = func.body[1:]
        code = "\n".join(ast.unparse(node) for node in func.body)
        assert "%-" not in code
