"""A human-set ICP must win over extraction, and must be reachable.

Measured live on 2026-12-11, against two of this account's own strategies:

  source_dataset_leads(a45c0562) ->
    "No leads found. Add industries, keywords, or locations to your search
     criteria. Update the ICP with update_icp and try again."
  update_icp(a45c0562) ->
    "No autopilot record for this strategy - run the pipeline first."

So the refusal named an escape hatch that was locked for the very strategy it
was refusing -- the M-76 shape. And even unlocked it would not have helped:
`source_dataset_leads` calls `extract_icp_criteria`, which makes a FRESH model
call on the strategy's phase 2/3 research every time and never reads the
cached ICP `update_icp` writes. There was no way to steer dataset sourcing at
all.

The override lives in `strategy.pattern_inputs_json["icp_override"]`, NOT in
`["icp"]`, because `ensure_pattern_key` rewrites `["icp"]` on every run and
would silently clobber a human's choice on the next sourcing call.
"""

from __future__ import annotations

import pytest

from app.services import icp_extraction

OVERRIDE = {"titles": [], "industries": ["contractor"], "locations": [],
            "company_size_ranges": [], "keywords": ["hvac", "roofing"]}


def test_an_override_is_returned_without_calling_the_model(verified_strategy, db_session,
                                                           monkeypatch):
    """The point of the override: it decides, and it costs nothing."""
    icp_extraction.set_icp_override(db_session, verified_strategy, OVERRIDE)

    def _never(*a, **k):
        raise AssertionError("the model must not be called when an override is set")

    monkeypatch.setattr(icp_extraction, "criteria_from_research", _never)
    out = icp_extraction.extract_icp_criteria(db_session, verified_strategy)

    assert out["industries"] == ["contractor"]
    assert out["keywords"] == ["hvac", "roofing"]


def test_the_override_survives_a_reload(verified_strategy, db_session):
    """A JSON column mutated in place is not persisted -- the M-74 shape, where
    SQLAlchemy accepts a write that never reaches the database."""
    icp_extraction.set_icp_override(db_session, verified_strategy, OVERRIDE)
    db_session.expire_all()

    reloaded = db_session.get(type(verified_strategy), verified_strategy.id)
    assert icp_extraction.icp_override(reloaded) == OVERRIDE


def test_without_an_override_extraction_still_runs(verified_strategy, db_session, monkeypatch):
    called: list[str] = []

    def _fake(research):
        called.append(research)
        return {k: [] for k in icp_extraction.CRITERIA_KEYS} | {"industries": ["from-model"]}

    monkeypatch.setattr(icp_extraction, "criteria_from_research", _fake)
    out = icp_extraction.extract_icp_criteria(db_session, verified_strategy)

    assert called, "extraction must still run when no override is set"
    assert out["industries"] == ["from-model"]


def test_an_all_empty_override_is_not_an_override(verified_strategy, db_session, monkeypatch):
    """Storing {} or all-empty lists must not silently disable sourcing: that
    would be can_filter() False for ever, with nothing saying why."""
    icp_extraction.set_icp_override(db_session, verified_strategy,
                                    {k: [] for k in icp_extraction.CRITERIA_KEYS})
    monkeypatch.setattr(icp_extraction, "criteria_from_research",
                        lambda research: {k: [] for k in icp_extraction.CRITERIA_KEYS}
                        | {"industries": ["from-model"]})

    assert icp_extraction.icp_override(verified_strategy) is None
    assert icp_extraction.extract_icp_criteria(
        db_session, verified_strategy)["industries"] == ["from-model"]


def test_clearing_the_override_returns_to_extraction(verified_strategy, db_session, monkeypatch):
    icp_extraction.set_icp_override(db_session, verified_strategy, OVERRIDE)
    icp_extraction.clear_icp_override(db_session, verified_strategy)
    db_session.expire_all()
    reloaded = db_session.get(type(verified_strategy), verified_strategy.id)

    monkeypatch.setattr(icp_extraction, "criteria_from_research",
                        lambda research: {k: [] for k in icp_extraction.CRITERIA_KEYS}
                        | {"industries": ["from-model"]})
    assert icp_extraction.icp_override(reloaded) is None
    assert icp_extraction.extract_icp_criteria(
        db_session, reloaded)["industries"] == ["from-model"]


def test_the_override_does_not_clobber_the_extracted_icp(verified_strategy, db_session):
    """`ensure_pattern_key` owns ["icp"]. The override is a different key, so
    one run of sourcing cannot wipe the other."""
    icp_extraction.ensure_pattern_key(db_session, verified_strategy,
                                      {k: [] for k in icp_extraction.CRITERIA_KEYS}
                                      | {"industries": ["auto"]})
    icp_extraction.set_icp_override(db_session, verified_strategy, OVERRIDE)
    db_session.expire_all()
    reloaded = db_session.get(type(verified_strategy), verified_strategy.id)

    assert icp_extraction.stored_icp(reloaded).get("industries") == ["auto"]
    assert icp_extraction.icp_override(reloaded)["industries"] == ["contractor"]


def test_setting_the_override_again_replaces_it(verified_strategy, db_session):
    icp_extraction.set_icp_override(db_session, verified_strategy, OVERRIDE)
    icp_extraction.set_icp_override(
        db_session, verified_strategy,
        {k: [] for k in icp_extraction.CRITERIA_KEYS} | {"keywords": ["plumbing"]})
    db_session.expire_all()
    reloaded = db_session.get(type(verified_strategy), verified_strategy.id)

    assert icp_extraction.icp_override(reloaded)["keywords"] == ["plumbing"]
    assert icp_extraction.icp_override(reloaded)["industries"] == []


def test_unknown_keys_are_dropped(verified_strategy, db_session):
    """Only CRITERIA_KEYS are stored, so a caller cannot smuggle a field the
    filter path never reads and then wonder why it did nothing."""
    icp_extraction.set_icp_override(db_session, verified_strategy,
                                    dict(OVERRIDE) | {"budget": ["lots"]})
    assert set(icp_extraction.icp_override(verified_strategy)) == set(
        icp_extraction.CRITERIA_KEYS)
