"""Run Pipeline v2: every switch is registered, and every one is OFF.

The owner's instruction for this work was "Build it But turn off in
Production". Fifteen modules were built as libraries; the wiring change
registers their switches in `system_settings.DEFAULTS` so an operator can turn
one on in /admin/settings with no deploy. This file is the pin: a v2 key that
is missing, that is not a real bool, or whose default is anything but False
turns it red. Flipping a default here is therefore a reviewed change, never a
side effect (M-81).

Where a module names its own key (FLAG / SETTING / ENABLED_SETTING), the key
below is read FROM the module, so the two cannot drift apart.
"""
from __future__ import annotations

import pytest

from app.db import models as m
from app.services import (
    gate_verifier,
    job_posts,
    lead_domain_search,
    lead_send_slot,
    lead_target_multiplier,
    pain_freshness,
    reply_draft_score,
    scoring_gate,
    system_settings,
    website_problems,
)

#: key -> the module constant that names it (None: the module takes the
#: switch as an argument and names no key, so the name is chosen here).
V2_FLAGS: dict[str, str | None] = {
    "run_notice_enabled": None,
    "run_weekly_digest_enabled": None,
    "send_health_enabled": None,
    "send_health_rca_model_enabled": None,
    "audit_panel_enabled": None,
    "audit_panel_model_enabled": None,
    "job_posts_enabled": job_posts.FLAG,
    "lead_send_slot_model_enabled": lead_send_slot.FLAG,
    "reply_draft_scoring_enabled": reply_draft_score.SETTING,
    "scoring_gate_enabled": scoring_gate.FLAG,
    "gate_verifier_enabled": gate_verifier.FLAG,
    "pain_freshness_enabled": pain_freshness.FLAG,
    "website_problems_enabled": website_problems.ENABLED_SETTING,
    "domain_search_enabled": lead_domain_search.FLAG,
    "lead_target_multiplier_enabled": lead_target_multiplier.FLAG,
}


@pytest.mark.parametrize("key", sorted(V2_FLAGS))
def test_the_key_is_registered_as_a_bool_and_defaults_to_off(key):
    assert key in system_settings.DEFAULTS, f"{key} is not registered"
    default, description = system_settings.DEFAULTS[key]
    assert default is False, f"{key} must default to OFF"
    assert isinstance(description, str) and description.strip()


@pytest.mark.parametrize("key,named", sorted(
    (k, v) for k, v in V2_FLAGS.items() if v is not None))
def test_the_key_is_the_one_its_module_names(key, named):
    assert key == named


@pytest.mark.parametrize("key", sorted(V2_FLAGS))
def test_a_fresh_database_reads_off(db_session, key):
    assert system_settings.get(db_session, key) is False


@pytest.mark.parametrize("key", sorted(V2_FLAGS))
@pytest.mark.parametrize("junk", [1, "true", "yes", None, 0])
def test_only_a_real_bool_can_be_stored(db_session, key, junk):
    """`_coerce` refuses anything but a bool for a bool key, so "1" or 1
    cannot switch a v2 stage on through the admin screen or the API."""
    with pytest.raises(system_settings.SettingTypeError):
        system_settings._coerce(key, junk)


def test_every_module_reads_its_switch_as_off(db_session):
    assert scoring_gate.enabled(db_session) is False
    assert gate_verifier.enabled(db_session) is False
    assert pain_freshness.enabled(db_session) is False
    assert website_problems.enabled(db_session) is False
    assert lead_domain_search.enabled(db_session) is False
    assert reply_draft_score.enabled(db_session) is False
    assert lead_send_slot.model_enabled(db_session) is False
    assert lead_target_multiplier.enabled(db_session) is False
    assert lead_target_multiplier.enabled() is False


@pytest.mark.parametrize("stored", [1, "true", None, [True], {"v": True}])
def test_a_junk_row_never_switches_the_lead_target_multiplier_on(db_session, stored):
    """M-82: a hand-edited row of the wrong type reads as the default, off."""
    db_session.add(m.SystemSetting(key=lead_target_multiplier.FLAG,
                                   value_json={"v": stored}))
    db_session.commit()
    assert lead_target_multiplier.enabled(db_session) is False


def test_the_lead_target_multiplier_reads_a_stored_true(db_session):
    system_settings.set(db_session, lead_target_multiplier.FLAG, True)
    db_session.commit()
    assert lead_target_multiplier.enabled(db_session) is True
    # The module constant alone still answers off without a session.
    assert lead_target_multiplier.enabled() is False
