"""The auditor's finding record: who may write which field, and the severity table.

A check may not promote its own finding. The fields that decide whether a
person ever sees anything -- severity, status, fingerprint, the timestamps --
belong to the sweep, not to the check that produced the observation. This
mirrors what app/services/doctor.py already half-does: it accepts a severity
argument and then recomputes it from a frozen set (CRITICAL_REASONS). Keeping
the recomputation and dropping the argument is the whole idea.
"""
from __future__ import annotations

import pytest

from auditor import record as r


class TestWhoMayWriteWhat:
    def test_a_check_cannot_set_its_own_severity(self):
        with pytest.raises(TypeError):
            r.Observation(
                check_id="x", domain="sending", subject=r.Subject("account", "a", "k"),
                statement="s", severity="critical")  # type: ignore[call-arg]

    def test_an_observation_carries_no_decided_field(self):
        obs = r.Observation(check_id="x", domain="sending",
                            subject=r.Subject("account", "a", "k"), statement="s")
        for decided in ("severity", "status", "fingerprint", "first_seen", "last_seen"):
            assert not hasattr(obs, decided), decided

    def test_an_unknown_domain_is_refused(self):
        with pytest.raises(ValueError):
            r.Observation(check_id="x", domain="vibes",
                          subject=r.Subject("account", "a", "k"), statement="s")


class TestSeverityIsATableAndNothingElse:
    @pytest.mark.parametrize("legal,recipients,money,want", [
        ("can_spam_postal", r.ALL_FUTURE, None, "critical"),
        ("can_spam_postal", 5, 0, "critical"),
        ("can_spam_postal", 0, 999_00, "major"),
        ("none", r.ALL_FUTURE, None, "major"),
        ("none", 3, 50_00, "major"),
        ("none", 3, 49_99, "minor"),
        ("none", 3, None, "minor"),
        ("none", 0, 50_00, "major"),
        ("none", 0, None, "record_only"),
    ])
    def test_the_published_table(self, legal, recipients, money, want):
        assert r.severity(money, recipients, legal) == want

    def test_unmeasurable_money_never_raises_the_label(self):
        """null is not zero, and it may only ever leave the label to the
        other two inputs -- never lift it."""
        for legal in r.LEGAL_EXPOSURES:
            for rec in (0, 1, 7, r.ALL_FUTURE):
                none = r.RANK[r.severity(None, rec, legal)]
                for amount in (0, 1, 10_000_00):
                    assert r.RANK[r.severity(amount, rec, legal)] >= none

    def test_an_undeclared_legal_exposure_is_refused(self):
        with pytest.raises(ValueError):
            r.severity(0, 0, "probably_fine")

    def test_no_model_call_is_reachable_from_the_table(self):
        """Read as CODE, not as text: a comment naming a vendor must not
        fail this, and the first version of a check like it did exactly
        that (M-86's research guard)."""
        import io
        import tokenize

        src = open(r.__file__, "rb").read()
        names = {
            tok.string.lower()
            for tok in tokenize.tokenize(io.BytesIO(src).readline)
            if tok.type == tokenize.NAME
        }
        for banned in ("anthropic", "openai", "requests", "httpx", "urllib"):
            assert banned not in names, banned


class TestAFixIsNeverExecutable:
    def test_a_suggestion_is_text(self):
        obs = r.Observation(check_id="x", domain="sending",
                            subject=r.Subject("account", "a", "k"), statement="s",
                            suggested_fix="Set a display name on each mailbox.")
        assert isinstance(obs.suggested_fix, str)

    def test_an_escalation_needs_a_question_two_options_and_effects(self):
        with pytest.raises(ValueError):
            r.Escalation(question="", options=[])
        with pytest.raises(ValueError):
            r.Escalation(question="Who?", options=[r.Option("a", "A", "owner", "x", "y")])
        ok = r.Escalation(question="Who?", options=[
            r.Option("set", "Set a name", "owner", "/settings", "Signed mail."),
            r.Option("nothing", "Change nothing", "-", "-", "Mail stays unsigned."),
        ])
        assert ok.needs_human is True

    def test_every_option_set_offers_changing_nothing(self):
        with pytest.raises(ValueError):
            r.Escalation(question="Who?", options=[
                r.Option("a", "Do A", "owner", "/x", "A happens."),
                r.Option("b", "Do B", "owner", "/y", "B happens."),
            ])
