"""The two shell commands the founder runs in the worker shell
(docs/features/auto-dialler.md, "Shell commands").

`scripts/auto_dialler.py`   a dry run by default; `--run-once --apply` is one
                            sweep through the code the beat task runs.
`scripts/system_setting.py` reads a setting; `set` is a dry run without
                            `--apply`, validates through `system_settings.set`
                            and audits an applied change.

Offline, SQLite, a fake voice provider; `now` is pinned.
"""

from __future__ import annotations

import pytest

from app.db import models as m
from app.services import auto_dialler, system_settings
from scripts import auto_dialler as dialler_cli
from scripts import system_setting as setting_cli

from .conftest import NOW
from .test_auto_dialler import make_lead, owner, ready, voice  # noqa: F401 -- fixtures


@pytest.fixture()
def cli(db_session, monkeypatch):
    """Run a command against the test session; returns (exit code, output)."""
    monkeypatch.setattr(db_session, "close", lambda: None)

    def _run(module, *argv, **kwargs):
        lines = []
        code = module.main(list(argv), session_factory=lambda: db_session,
                           out=lines.append, **kwargs)
        return code, "\n".join(lines)

    return _run


# ---------------------------------------------------------------------------
# scripts/auto_dialler.py
# ---------------------------------------------------------------------------


def test_the_default_is_a_dry_run_that_dials_nothing(cli, db_session, ready, voice,  # noqa: F811
                                                     verified_strategy):
    make_lead(db_session, verified_strategy, 1)
    make_lead(db_session, verified_strategy, 2, phone_consent_at=None)
    code, text = cli(dialler_cli, now=NOW)
    assert code == 0
    assert voice.calls == [] and db_session.query(m.Call).count() == 0
    assert db_session.query(m.AutoDialClaim).count() == 0
    assert "DRY RUN" in text and "Nothing was dialled" in text
    assert str(ready.id) in text and str(verified_strategy.id) in text
    assert "leads with a dialable number: 2" in text
    assert "eligible now: 1" in text
    assert "no_consent: 1" in text
    assert "month-to-date estimated spend: $0.00" in text
    assert "monthly budget: $100000.00" in text
    assert "settled (calls the provider ended): $0.00" in text
    assert ("held at the provider's limit for calls not ended: $0.00 "
            "(0 in flight, 0 never reported ended)") in text
    assert "calls today: 0" in text
    assert "calls today's share of the budget allows:" in text
    assert "provider refusals in a row: 0 of 5 (a call that connects resets it)" in text


def test_the_dry_run_says_why_nothing_would_be_dialled(cli, db_session, owner, voice,  # noqa: F811
                                                       fake_claude, verified_strategy):
    make_lead(db_session, verified_strategy, 1)
    code, text = cli(dialler_cli, now=NOW)
    assert code == 0
    assert "auto_dialler_enabled: off" in text and "phone_calling_enabled: off" in text
    assert "phone_require_consent: on" in text
    assert "blocked: dialler_off" in text
    assert "no_budget" in text and "calling_off" in text


def test_the_output_has_no_name_address_or_number(cli, db_session, ready, voice,  # noqa: F811
                                                  verified_strategy):
    make_lead(db_session, verified_strategy, 1)
    _, text = cli(dialler_cli, now=NOW)
    for secret in ("Test Person", "person1@example.com", "5125550101", "512 555",
                   "Example Co", ready.email):
        assert secret not in text


def test_run_once_without_apply_is_still_a_dry_run(cli, db_session, ready, voice,  # noqa: F811
                                                   verified_strategy):
    make_lead(db_session, verified_strategy, 1)
    code, text = cli(dialler_cli, "--run-once", now=NOW)
    assert code == 0 and voice.calls == [] and "DRY RUN" in text


def test_apply_without_run_once_is_refused(cli, db_session, ready, voice,  # noqa: F811
                                           verified_strategy):
    make_lead(db_session, verified_strategy, 1)
    code, text = cli(dialler_cli, "--apply", now=NOW)
    assert code == 2 and voice.calls == []
    assert "--run-once" in text


def test_run_once_apply_is_one_sweep_through_the_tasks_code(cli, db_session, ready,  # noqa: F811
                                                            voice, verified_strategy,  # noqa: F811
                                                            monkeypatch):
    make_lead(db_session, verified_strategy, 1)
    seen = []
    real = auto_dialler.sweep

    def sweep(db, now=None, **kwargs):
        seen.append(now)
        return real(db, now=now, **kwargs)

    monkeypatch.setattr(auto_dialler, "sweep", sweep)
    code, text = cli(dialler_cli, "--run-once", "--apply", now=NOW)
    assert code == 0 and seen == [NOW]
    assert len(voice.calls) == 1
    assert "dialled: 1" in text
    assert "5125550101" not in text and "Test Person" not in text


def test_run_once_apply_while_off_dials_nothing_and_says_so(cli, db_session, owner,  # noqa: F811
                                                            voice, fake_claude,  # noqa: F811
                                                            verified_strategy):
    make_lead(db_session, verified_strategy, 1)
    code, text = cli(dialler_cli, "--run-once", "--apply", now=NOW)
    assert code == 0 and voice.calls == []
    assert "auto_dialler_enabled is off" in text


# ---------------------------------------------------------------------------
# scripts/system_setting.py
# ---------------------------------------------------------------------------


def test_get_prints_the_value_and_the_description(cli, db_session):
    code, text = cli(setting_cli, "get", "phone_daily_call_limit")
    assert code == 0
    assert "phone_daily_call_limit = 273" in text and "(default)" in text
    assert system_settings.DEFAULTS["phone_daily_call_limit"][1] in text


def test_an_unknown_key_is_refused(cli, db_session):
    for argv in (("get", "no_such_setting"), ("set", "no_such_setting", "1", "--apply")):
        code, text = cli(setting_cli, *argv)
        assert code == 2 and "unknown system setting" in text
    assert db_session.query(m.SystemSetting).count() == 0


def test_set_is_a_dry_run_without_apply(cli, db_session):
    code, text = cli(setting_cli, "set", "auto_dialler_enabled", "true")
    assert code == 0
    assert "DRY RUN" in text and "current: False" in text and "new: True" in text
    assert system_settings.DEFAULTS["auto_dialler_enabled"][1] in text
    assert system_settings.get(db_session, "auto_dialler_enabled") is False
    assert db_session.query(m.SecurityAuditEvent).count() == 0


def test_set_apply_stores_the_value_and_writes_one_audit_row(cli, db_session):
    code, text = cli(setting_cli, "set", "auto_dialler_monthly_budget_usd", "50", "--apply")
    assert code == 0 and "APPLIED" in text
    assert system_settings.get(db_session, "auto_dialler_monthly_budget_usd") == 50.0
    event = db_session.query(m.SecurityAuditEvent).one()
    assert event.action == setting_cli.AUDIT_ACTION
    assert event.target_type == "system_setting"
    assert event.target_id == "auto_dialler_monthly_budget_usd"
    assert event.details_json == {"key": "auto_dialler_monthly_budget_usd", "old": 0.0,
                                  "new": 50.0, "via": "shell"}


def test_the_audit_action_has_a_sentence():
    from app.services import security_audit

    assert setting_cli.AUDIT_ACTION in security_audit.ACTION_LABELS


@pytest.mark.parametrize(("key", "value", "stored"), [
    ("phone_calling_enabled", "on", True),
    ("phone_calling_enabled", "false", False),
    ("phone_daily_call_limit", "100", 100),
    ("voice_cost_per_minute", "0.2", 0.2),
])
def test_values_are_parsed_by_the_settings_own_type(cli, db_session, key, value, stored):
    code, _ = cli(setting_cli, "set", key, value, "--apply")
    assert code == 0 and system_settings.get(db_session, key) == stored


@pytest.mark.parametrize(("key", "value"), [
    ("phone_daily_call_limit", "-1"),          # _coerce refuses a negative int (M-82)
    ("phone_daily_call_limit", "many"),
    ("phone_calling_enabled", "maybe"),
    ("voice_cost_per_minute", "cheap"),
    ("daily_send_approval_channels", "   "),   # _coerce refuses an empty string
])
def test_a_value_the_setting_refuses_is_not_stored(cli, db_session, key, value):
    before = system_settings.get(db_session, key)
    for extra in ((), ("--apply",)):
        code, text = cli(setting_cli, "set", key, value, *extra)
        assert code == 2 and "refused" in text
    assert system_settings.get(db_session, key) == before
    assert db_session.query(m.SecurityAuditEvent).count() == 0


def test_a_text_settings_value_is_not_copied_into_the_audit_row(cli, db_session):
    """A text setting can hold an address (sales_account_email)."""
    code, _ = cli(setting_cli, "set", "daily_send_approval_channels", "email,phone", "--apply")
    assert code == 0
    event = db_session.query(m.SecurityAuditEvent).one()
    assert event.details_json == {"key": "daily_send_approval_channels", "via": "shell"}


@pytest.mark.parametrize("value", ["nan", "inf", "-5", "-0.01", "NaN", "Infinity"])
def test_a_number_that_is_not_a_usable_amount_is_refused(cli, db_session, value):
    """Review, 2026-12-14: `_coerce` accepts all of these for a float
    setting. Refused here, before the database is opened. ("-inf" never gets
    this far: the argument parser reads it as an unknown option and exits 2.)"""
    opened = []

    def factory():
        opened.append(1)
        return db_session

    lines = []
    code = setting_cli.main(["set", auto_dialler.BUDGET_SETTING, value, "--apply"],
                            session_factory=factory, out=lines.append)
    assert code == 2 and "refused" in "\n".join(lines)
    assert opened == []
    assert system_settings.get(db_session, auto_dialler.BUDGET_SETTING) == 0.0
    assert db_session.query(m.SecurityAuditEvent).count() == 0


def test_a_negative_whole_number_is_refused_before_the_database(cli, db_session):
    opened = []
    code = setting_cli.main(["set", "phone_daily_call_limit", "-1", "--apply"],
                            session_factory=lambda: opened.append(1) or db_session,
                            out=lambda line: None)
    assert code == 2 and opened == []


TEXT_KEY = next(key for key, (default, _) in sorted(system_settings.DEFAULTS.items())
                if isinstance(default, str))


def test_a_text_settings_value_is_never_printed(cli, db_session):
    """One text setting holds an email address: `get` and `set` print the
    type and the length, never the value."""
    system_settings.set(db_session, TEXT_KEY, "someone@example.com")
    db_session.commit()
    code, text = cli(setting_cli, "get", TEXT_KEY)
    assert code == 0 and "someone@example.com" not in text
    assert "text, 19 characters" in text
    code, text = cli(setting_cli, "set", TEXT_KEY, "other.person@example.com")
    assert code == 0 and "example.com" not in text and "24 characters" in text
    code, text = cli(setting_cli, "set", TEXT_KEY, "other.person@example.com", "--apply")
    assert code == 0 and "example.com" not in text
    assert system_settings.get(db_session, TEXT_KEY) == "other.person@example.com"

