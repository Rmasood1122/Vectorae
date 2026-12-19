"""Authorizations: per finding, single use, and they expire.

The shape matters more than the storage. A grant that says "this fix type
is allowed" is a standing permission, and this product already shipped one
of those by accident -- `set_auto_run_schedule` silently creates a 30-day
send pre-authorization as an undocumented side effect, so one call turns a
quiet account into a month of unattended mail. A Fixer with a blanket
per-fix grant is the same mistake in miniature: authorize pausing ONE
overlapping cadence and you have authorized pausing every cadence the
Doctor ever reports.

So a grant names the fix AND the exact finding, is spent when it is used,
and dies on its own.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from auditor import persist
from fixer import authorize as az


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://")
    persist.METADATA.create_all(eng)
    return eng


FP = "a" * 64
OTHER = "b" * 64


class TestTheShape:
    def test_a_grant_names_the_fix_AND_the_finding(self, engine):
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        store.grant("pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        assert store.allows("pause_overlapping_sequence", FP)
        assert not store.allows("pause_overlapping_sequence", OTHER)

    def test_it_does_not_authorize_a_different_fix(self, engine):
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        store.grant("pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        assert not store.allows("pause_draft_that_sends", FP)

    def test_silence_authorizes_nothing(self, engine):
        assert not az.SqlAuthorizations(engine, now=lambda: 100).allows("x", FP)


class TestItIsSpentWhenUsed:
    def test_a_grant_works_once(self, engine):
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        store.grant("pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        assert store.consume("pause_overlapping_sequence", FP)
        assert not store.allows("pause_overlapping_sequence", FP)

    def test_consuming_a_grant_that_is_not_there_returns_false(self, engine):
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        assert not store.consume("pause_overlapping_sequence", FP)

    def test_a_second_consume_does_not_act_twice(self, engine):
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        store.grant("pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        assert store.consume("pause_overlapping_sequence", FP)
        assert not store.consume("pause_overlapping_sequence", FP)


class TestItExpires:
    def test_a_grant_past_its_window_does_not_allow(self, engine):
        clock = {"t": 100}
        store = az.SqlAuthorizations(engine, now=lambda: clock["t"])
        store.grant("pause_overlapping_sequence", FP, valid_for=60, by="owner")
        clock["t"] = 100 + 61
        assert not store.allows("pause_overlapping_sequence", FP)

    def test_a_window_longer_than_the_ceiling_is_refused(self, engine):
        """A grant cannot be made to last a month by asking nicely."""
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        with pytest.raises(ValueError):
            store.grant("pause_overlapping_sequence", FP,
                        valid_for=az.MAX_GRANT_SECONDS + 1, by="owner")

    def test_the_ceiling_is_hours_not_days(self, engine):
        assert az.MAX_GRANT_SECONDS <= 24 * 3600


class TestItSurvivesARestart:
    def test_a_grant_is_still_there(self, engine):
        az.SqlAuthorizations(engine, now=lambda: 100).grant(
            "pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        again = az.SqlAuthorizations(engine, now=lambda: 200)
        assert again.allows("pause_overlapping_sequence", FP)

    def test_a_spent_grant_stays_spent(self, engine):
        az.SqlAuthorizations(engine, now=lambda: 100).grant(
            "pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        az.SqlAuthorizations(engine, now=lambda: 100).consume(
            "pause_overlapping_sequence", FP)
        again = az.SqlAuthorizations(engine, now=lambda: 200)
        assert not again.allows("pause_overlapping_sequence", FP)


class TestItRecordsWho:
    def test_the_granting_party_is_kept(self, engine):
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        store.grant("pause_overlapping_sequence", FP, valid_for=3600, by="owner")
        assert store.granted_by("pause_overlapping_sequence", FP) == "owner"

    def test_a_grant_with_no_party_is_refused(self, engine):
        """An authorization nobody is named on is not an authorization."""
        store = az.SqlAuthorizations(engine, now=lambda: 100)
        with pytest.raises(ValueError):
            store.grant("pause_overlapping_sequence", FP, valid_for=3600, by="")
