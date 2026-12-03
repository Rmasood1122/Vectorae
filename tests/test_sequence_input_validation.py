"""Input rules of the sequence create / update routes (app/api/sequences.py).

Two things:
  * `auto_enroll_days` without automatic enrolment is refused in the
    ERRORS.md section 5 shape (`detail.error` + `detail.message`), not as a
    bare string, on create and on PATCH;
  * `booking_url` must be a web address (http or https, with a host) --
    before, any string up to 500 characters was stored, and the email
    renderer keeps only links matching it, so a non-link silently left every
    email without one. The rule is the web form's (`parseBookingUrl` in
    frontend/src/components/campaigns/CreateSequenceModal.tsx), no looser.

Offline, no clock, synthetic data (R-G6, R-S5).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api.sequences import SequenceCreate
from app.db import models as m

STEPS = [{"step_no": 1, "template": "Hi", "delay_days": 0}]


def _create(client, strategy, **extra):
    return client.post(f"/strategies/{strategy.id}/sequences",
                       json={"name": "Intro", "channel": "email", "steps": STEPS, **extra})


def _sequences(db_session) -> list[m.Sequence]:
    return db_session.execute(select(m.Sequence)).scalars().all()


class TestAutoEnrollDaysNeedsAutoEnroll:
    def test_create_answers_a_coded_422_and_creates_nothing(
            self, client, db_session, verified_strategy):
        r = _create(client, verified_strategy, auto_enroll_days=7)
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "standing_duration_invalid"
        assert "auto_enroll_days needs auto_enroll: true" in detail["message"]
        assert _sequences(db_session) == []

    def test_patch_on_a_sequence_that_is_off_answers_a_coded_422_and_changes_nothing(
            self, client, db_session, email_sequence):
        r = client.patch(f"/sequences/{email_sequence.id}", json={"auto_enroll_days": 60})
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert detail["error"] == "standing_duration_invalid"
        assert "auto_enroll_days needs auto_enroll: true" in detail["message"]
        db_session.refresh(email_sequence)
        assert email_sequence.auto_enroll is False
        assert email_sequence.auto_enroll_ends_at is None

    def test_another_accounts_sequence_is_still_a_404_not_a_422(
            self, client, db_session, email_sequence):
        """R-C4: ownership is answered before the input rule."""
        from tests.conftest import auth_headers

        other = m.User(email="other@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        r = client.patch(f"/sequences/{email_sequence.id}", json={"auto_enroll_days": 60},
                         headers=auth_headers(other))
        assert r.status_code == 404, r.text


#: Accepted by the server. Every one is also accepted by the web form's
#: parseBookingUrl (checked against Node's URL parser when this was written).
ACCEPTED = [
    "https://calendly.com/founder/intro",
    "http://cal.com/team/demo?month=2027-01",
    "HTTPS://Calendly.com/Founder/Intro",
    "https://book.example.co.uk:8443/intro#times",
    "https://savvycal.com/founder/chat?d=30&from=email",
    "https://xn--bcher-kva.example/intro",   # an internationalised host, ASCII form
]

REFUSED = [
    "calendly.com/founder/intro",            # no scheme
    "www.calendly.com/founder",              # no scheme
    "book a call with me",                   # not a link
    "mailto:founder@example.com",            # not a web address
    "ftp://example.com/intro",
    "javascript:alert(1)",
    "https://",                              # no host
    "https:///calendly.com/founder",         # no host
    "https://localhost/intro",               # host without a dot (the form's rule)
    "https://calendly.com/founder intro",    # whitespace inside
    "https://calendly.com:notaport/intro",
    "https://calendly.com:99999/intro",
    "https://exa%mple.com/intro",            # not a host name
    "https://1.2.3.999/intro",               # the form's URL parser refuses it
    "https://xn--a.com/intro",               # "xn--" that is not punycode: likewise
]


class TestBookingUrl:
    @pytest.mark.parametrize("value", REFUSED)
    def test_a_value_that_is_not_a_web_address_is_refused(
            self, client, db_session, verified_strategy, value):
        r = _create(client, verified_strategy, booking_url=value)
        assert r.status_code == 422, r.text
        # The standard validation error (ERRORS.md section 1, "Request validation").
        (error,) = r.json()["detail"]
        assert error["loc"] == ["body", "booking_url"]
        assert "http" in error["msg"]
        assert _sequences(db_session) == []

    @pytest.mark.parametrize("value", ACCEPTED)
    def test_a_normal_booking_link_is_accepted_and_stored_as_given(
            self, client, db_session, verified_strategy, value):
        r = _create(client, verified_strategy, booking_url=value)
        assert r.status_code == 201, r.text
        assert r.json()["booking_url"] == value
        (sequence,) = _sequences(db_session)
        assert sequence.booking_url == value

    def test_none_and_an_omitted_link_are_still_allowed(
            self, client, db_session, verified_strategy):
        assert _create(client, verified_strategy).status_code == 201
        r = _create(client, verified_strategy, booking_url=None)
        assert r.status_code == 201, r.text
        assert r.json()["booking_url"] is None
        assert [s.booking_url for s in _sequences(db_session)] == [None, None]

    def test_surrounding_whitespace_is_trimmed_and_a_blank_is_no_link(self):
        """The form trims before it checks; the API does the same."""
        assert SequenceCreate(
            name="Intro", steps=STEPS,
            booking_url="  https://calendly.com/founder/intro \n").booking_url == (
                "https://calendly.com/founder/intro")
        assert SequenceCreate(name="Intro", steps=STEPS, booking_url="   ").booking_url is None

    def test_the_length_limit_is_unchanged(self, client, verified_strategy):
        long = "https://calendly.com/" + "a" * 480
        assert len(long) == 501
        assert _create(client, verified_strategy, booking_url=long).status_code == 422
        assert _create(client, verified_strategy, booking_url=long[:-1]).status_code == 201
