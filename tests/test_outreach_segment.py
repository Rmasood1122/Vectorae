"""Small, tight segments: a cap on recipients per sweep and per employer.

WHY THIS FILE EXISTS. `autopilot.advance` handed `assign()` the whole verified
pool, so a strategy that sourced a thousand leads launched a thousand-
recipient campaign in one sweep -- and mailed every contact a directory
happened to hold at the same employer. Two things are asserted here above all
others:

  * NOTHING IS DROPPED. A held-back lead stays enrolled-eligible, so the next
    sweep sends it. If this ever silently discarded leads it would be a worse
    bug than the one it fixes.
  * THE DEFAULTS ARE THE CONTRACT (system_settings' own words), so they are
    pinned: 50 recipients, 3 per company.
"""

from __future__ import annotations

import uuid

import pytest

from app.db.models import Lead
from app.services import outreach_segment, system_settings


def _lead(company: str | None = "Acme Fire Ltd", *, fpta: int | None = None,
          likelihood: int | None = None) -> Lead:
    """An in-memory lead. select_for touches no table, only settings."""
    return Lead(id=uuid.uuid4(), company=company, fpta_overall=fpta,
                ai_booking_likelihood=likelihood)


class TestDefaults:
    def test_the_shipped_caps_are_fifty_and_three(self, db_session):
        assert system_settings.DEFAULTS["outreach_segment_max_recipients"][0] == 50
        assert system_settings.DEFAULTS["outreach_max_contacts_per_company"][0] == 3
        assert system_settings.get(db_session, "outreach_segment_max_recipients") == 50
        assert system_settings.get(db_session, "outreach_max_contacts_per_company") == 3

    def test_a_pool_inside_both_caps_is_untouched_and_keeps_its_order(self, db_session):
        leads = [_lead(f"Company {i}") for i in range(10)]
        assert outreach_segment.select_for(db_session, leads) == leads

    def test_an_empty_pool_is_an_empty_segment(self, db_session):
        assert outreach_segment.select_for(db_session, []) == []


class TestTheRecipientCap:
    def test_a_large_pool_is_cut_to_the_cap(self, db_session):
        leads = [_lead(f"Company {i}") for i in range(500)]
        assert len(outreach_segment.select_for(db_session, leads)) == 50

    def test_nothing_is_dropped_only_held_for_the_next_sweep(self, db_session):
        leads = [_lead(f"Company {i}") for i in range(120)]
        first = outreach_segment.select_for(db_session, leads)
        # The next sweep sees the leads this one did not enrol (autopilot.pool
        # excludes the enrolled), and they are all still there.
        remaining = [lead for lead in leads if lead not in first]
        assert len(remaining) == 70
        second = outreach_segment.select_for(db_session, remaining)
        assert len(second) == 50
        assert not {id(x) for x in first} & {id(x) for x in second}

    def test_every_lead_is_reached_within_a_predictable_number_of_sweeps(self, db_session):
        waiting = [_lead(f"Company {i}") for i in range(120)]
        reached, sweeps = [], 0
        while waiting and sweeps < 10:
            batch = outreach_segment.select_for(db_session, waiting)
            assert batch, "a sweep that selects nobody would stall the campaign"
            reached += batch
            waiting = [lead for lead in waiting if lead not in batch]
            sweeps += 1
        assert waiting == [] and len(reached) == 120 and sweeps == 3

    def test_the_cap_can_be_raised(self, db_session):
        system_settings.set(db_session, "outreach_segment_max_recipients", 200)
        leads = [_lead(f"Company {i}") for i in range(500)]
        assert len(outreach_segment.select_for(db_session, leads)) == 200

    def test_zero_means_no_cap(self, db_session):
        system_settings.set(db_session, "outreach_segment_max_recipients",
                            outreach_segment.UNCAPPED)
        system_settings.set(db_session, "outreach_max_contacts_per_company",
                            outreach_segment.UNCAPPED)
        leads = [_lead("One Company") for _ in range(300)]
        assert len(outreach_segment.select_for(db_session, leads)) == 300

    def test_the_sentinel_is_a_value_the_settings_table_accepts(self, db_session):
        """-1 would have been unreachable: system_settings._coerce refuses a
        negative integer, so an operator could never have switched the cap
        off through /admin/settings or the API."""
        assert outreach_segment.UNCAPPED == 0
        with pytest.raises(system_settings.SettingTypeError):
            system_settings.set(db_session, "outreach_segment_max_recipients", -1)


class TestTheCompanyCap:
    def test_only_three_people_per_employer(self, db_session):
        leads = [_lead("Acme Fire Ltd") for _ in range(11)]
        assert len(outreach_segment.select_for(db_session, leads)) == 3

    def test_the_legal_form_does_not_make_a_second_company(self, db_session):
        leads = [_lead("Acme Fire Ltd"), _lead("ACME FIRE"), _lead("Acme Fire, Ltd."),
                 _lead("Acme Fire Limited")]
        assert len(outreach_segment.select_for(db_session, leads)) == 3

    def test_different_employers_are_not_pooled(self, db_session):
        leads = ([_lead("Acme Fire") for _ in range(5)]
                 + [_lead("Borough Safety") for _ in range(5)])
        chosen = outreach_segment.select_for(db_session, leads)
        assert len(chosen) == 6
        assert len({outreach_segment.company_key(lead) for lead in chosen}) == 2

    def test_leads_with_no_company_are_not_capped_together(self, db_session):
        """GAP-LV-03's neighbourhood: dataset leads can arrive with no company
        name. Treating every blank as ONE employer would cap them at three and
        starve the segment of exactly the leads that need sending."""
        leads = [_lead(None) for _ in range(20)]
        assert len(outreach_segment.select_for(db_session, leads)) == 20

    def test_a_blank_string_company_is_also_its_own_group(self, db_session):
        leads = [_lead("") for _ in range(8)] + [_lead("  ") for _ in range(4)]
        assert len(outreach_segment.select_for(db_session, leads)) == 12

    def test_the_company_cap_can_be_raised(self, db_session):
        system_settings.set(db_session, "outreach_max_contacts_per_company", 5)
        leads = [_lead("Acme Fire") for _ in range(11)]
        assert len(outreach_segment.select_for(db_session, leads)) == 5


class TestRanking:
    def test_the_best_evidenced_contacts_at_a_company_are_the_ones_kept(self, db_session):
        best = _lead("Acme Fire", fpta=90)
        good = _lead("Acme Fire", fpta=70)
        fair = _lead("Acme Fire", fpta=60)
        worst = _lead("Acme Fire", fpta=10)
        chosen = outreach_segment.select_for(db_session, [worst, best, fair, good])
        assert set(chosen) == {best, good, fair}

    def test_an_unscored_lead_sorts_last_not_as_zero(self, db_session):
        """The columns' own documented rule (app/db/models.py): NULL means
        never scored, and reading it as 0 would bury every lead sourced
        before scoring existed."""
        unscored = _lead("Acme Fire")
        low = _lead("Acme Fire", fpta=1)
        system_settings.set(db_session, "outreach_max_contacts_per_company", 1)
        assert outreach_segment.select_for(db_session, [unscored, low]) == [low]

    def test_booking_likelihood_breaks_a_tie_when_fpta_is_absent(self, db_session):
        a = _lead("Acme Fire", likelihood=20)
        b = _lead("Acme Fire", likelihood=80)
        system_settings.set(db_session, "outreach_max_contacts_per_company", 1)
        assert outreach_segment.select_for(db_session, [a, b]) == [b]

    def test_fpta_outranks_booking_likelihood(self, db_session):
        fpta_only = _lead("Acme Fire", fpta=40)
        likelihood_only = _lead("Acme Fire", likelihood=99)
        system_settings.set(db_session, "outreach_max_contacts_per_company", 1)
        assert outreach_segment.select_for(
            db_session, [likelihood_only, fpta_only]) == [fpta_only]

    def test_equal_scores_keep_arrival_order_so_nobody_is_starved(self, db_session):
        first, second = _lead("Acme Fire", fpta=50), _lead("Acme Fire", fpta=50)
        system_settings.set(db_session, "outreach_max_contacts_per_company", 1)
        assert outreach_segment.select_for(db_session, [first, second]) == [first]

    def test_the_segment_is_emitted_in_arrival_order_not_score_order(self, db_session):
        """Ranking decides WHO is in the segment; the caller's order (which
        autopilot.pool sets to created_at, id) decides who is reached first.
        Sorting the output by score would let one company monopolise the
        front of every segment."""
        leads = [_lead("A Co", fpta=10), _lead("B Co", fpta=99), _lead("C Co", fpta=50)]
        system_settings.set(db_session, "outreach_segment_max_recipients", 3)
        assert outreach_segment.select_for(db_session, leads) == leads


class TestBadConfiguration:
    """The settings table refuses these values, so only a hand-edited row or a
    future migration could produce one. A junk row must never WIDEN a send."""

    @staticmethod
    def _force(db_session, key, value):
        from app.db.models import SystemSetting

        db_session.add(SystemSetting(key=key, value_json={"v": value}))
        db_session.commit()

    @pytest.mark.parametrize("junk", [True, False])
    def test_a_boolean_row_falls_back_to_the_default(self, db_session, junk):
        """bool is a subclass of int, so True would otherwise read as a cap of
        1 and False as a cap of 0 -- which now means NO cap."""
        self._force(db_session, "outreach_segment_max_recipients", junk)
        leads = [_lead(f"Company {i}") for i in range(80)]
        assert len(outreach_segment.select_for(db_session, leads)) == 50

    def test_a_negative_row_falls_back_to_the_default(self, db_session):
        self._force(db_session, "outreach_max_contacts_per_company", -3)
        assert len(outreach_segment.select_for(
            db_session, [_lead("Acme Fire") for _ in range(9)])) == 3

    def test_a_string_row_falls_back_to_the_default(self, db_session):
        self._force(db_session, "outreach_segment_max_recipients", "200")
        leads = [_lead(f"Company {i}") for i in range(80)]
        assert len(outreach_segment.select_for(db_session, leads)) == 50


class TestExplain:
    def test_it_reports_what_was_held_back_and_writes_nothing(self, db_session):
        leads = ([_lead("Acme Fire") for _ in range(10)]
                 + [_lead(f"Company {i}") for i in range(100)])
        out = outreach_segment.explain(db_session, leads)
        assert out["eligible"] == 110
        assert out["segment"] == 50
        assert out["held_for_next_sweep"] == 60
        assert out["max_recipients"] == 50 and out["max_per_company"] == 3
        assert out["companies"] == len(
            {outreach_segment.company_key(x)
             for x in outreach_segment.select_for(db_session, leads)})
        assert out["segment"] + out["held_for_next_sweep"] == out["eligible"]


class TestUnsavedLeads:
    """A caller that has not flushed yet must not see every lead merged.

    Membership is tracked by object identity for this reason: `lead.id` is
    None before a flush, and keying on it would make all unsaved leads one
    row and all company-less unsaved leads one employer.
    """

    @staticmethod
    def _unsaved(company=None):
        return Lead(company=company)

    def test_unsaved_leads_with_no_company_are_not_merged(self, db_session):
        leads = [self._unsaved() for _ in range(12)]
        assert len(outreach_segment.select_for(db_session, leads)) == 12

    def test_unsaved_leads_at_one_employer_are_still_capped(self, db_session):
        leads = [self._unsaved("Acme Fire") for _ in range(9)]
        assert len(outreach_segment.select_for(db_session, leads)) == 3
