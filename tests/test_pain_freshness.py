"""`pain_freshness`: is the Pain a run found live now, or old and already
fixed (docs/features/run-pipeline-v2-pain-freshness.md).

P7 of docs/program/run-pipeline-v2/STEPS.yaml. The owner: "many time AI find
Pain in leads but those are 3 -5 years old and already fixed ... Vectorae move
forward with those leads who have Pain not solved yet and have fresh leads",
and on the window, "< 90 days is correct".

What is pinned here:
  * the boundary -- 89 days is fresh, 90 days is not;
  * a problem seen to be fixed is never a reason to move forward, however new;
  * an observation with no usable date is never fresh;
  * a vendor's first-seen date is LABELLED as one, never shown as the day the
    employer posted;
  * the module reads no clock, writes no row, moves no lead status, and is
    neither imported by nor importing the send path (R-L1).

Offline: SQLite, no network, no model. EVERY timestamp is pinned -- `now` is
handed in and `recorded_at` is passed explicitly, so the database supplies no
time at all (M-69). Synthetic names and `example.com` only (R-S5).
"""

from __future__ import annotations

import ast
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from app.db import models as m
from app.db.base import Base
from app.services import job_posts as jp
from app.services import lead_evidence as le
from app.services import pain_freshness as pf

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "app/services/pain_freshness.py"
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)

#: Modules on or beside the dispatch path. None may mention this module, and
#: this module may import none of them.
SEND_PATH = (
    "app.workers", "app.integrations", "app.services.sequence_engine",
    "app.services.send_review", "app.services.send_holds", "app.services.email_sender",
    "app.services.custom_smtp_service", "app.services.smtp_channel",
    "app.services.daily_send_approval", "app.services.first_touch_guard",
    "app.services.campaign_control", "app.services.recipient_guards",
    "app.services.send_time", "app.services.run_recipients",
    "app.services.generated_copy_guard", "app.services.lead_send_slot",
    "app.services.outreach_segment", "app.services.standing_enrollment",
)


def _ago(days: float, **extra) -> datetime:
    return NOW - timedelta(days=days, **extra)


def _row(*, observed_at=None, days=None, fixed_at=None, kind="pain",
         source="company_website", detail=None):
    """A bare evidence row: `classify` reads attributes, never the session."""
    if observed_at is None and days is not None:
        observed_at = _ago(days)
    return SimpleNamespace(id=uuid.uuid4(), lead_id=uuid.uuid4(), kind=kind, source=source,
                           observed_at=observed_at, fixed_at=fixed_at, detail_json=detail)


# --------------------------------------------------------------------------
# The owner's window
# --------------------------------------------------------------------------

def test_the_window_is_the_owners_ninety_days():
    assert pf.FRESH_WINDOW_DAYS == 90
    # The same number the job-post stage already uses for the same question.
    assert pf.FRESH_WINDOW_DAYS == jp.WINDOW_DAYS


def test_eighty_nine_days_is_fresh():
    got = pf.classify(_row(days=89), now=NOW)
    assert got.verdict == pf.FRESH_UNSOLVED
    assert got.age_days == 89


def test_ninety_days_is_stale_the_boundary_is_strict():
    assert pf.classify(_row(days=90), now=NOW).verdict == pf.STALE
    # One second short of ninety days is still under it.
    just_under = _row(observed_at=NOW - timedelta(days=90) + timedelta(seconds=1))
    assert pf.classify(just_under, now=NOW).verdict == pf.FRESH_UNSOLVED
    assert pf.classify(_row(days=4 * 365), now=NOW).verdict == pf.STALE


def test_solved_beats_fresh():
    """Seen yesterday and seen fixed this morning: not a live pain."""
    got = pf.classify(_row(days=1, fixed_at=_ago(0, hours=2)), now=NOW)
    assert got.verdict == pf.SOLVED
    assert got.solved_by == pf.SOLVED_FIXED_AT


def test_a_post_the_source_reports_closed_is_solved():
    closed = _row(days=3, kind="hiring_signal", source="careers_page_jsonld",
                  detail={"date_basis": jp.BASIS_EMPLOYER, "still_open": False})
    got = pf.classify(closed, now=NOW)
    assert got.verdict == pf.SOLVED
    assert got.solved_by == pf.SOLVED_SOURCE_CLOSED
    # None = nobody says either way: that is NOT closed.
    unknown = _row(days=3, kind="hiring_signal",
                   detail={"date_basis": jp.BASIS_EMPLOYER, "still_open": None})
    assert pf.classify(unknown, now=NOW).verdict == pf.FRESH_UNSOLVED


def test_undated_is_never_fresh():
    assert pf.classify(_row(observed_at=None), now=NOW).verdict == pf.UNDATED
    # A row that carries a timestamp but SAYS its date has no basis is undated:
    # the timestamp is not a date anybody stands behind.
    no_basis = _row(days=1, detail={"date_basis": jp.BASIS_NONE})
    got = pf.classify(no_basis, now=NOW)
    assert got.verdict == pf.UNDATED
    assert got.basis == pf.BASIS_NONE
    assert got.age_days is None
    # A date that is not a datetime is not a date.
    assert pf.classify(_row(observed_at="2026-12-01"), now=NOW).verdict == pf.UNDATED


def test_a_future_date_is_never_fresh():
    got = pf.classify(_row(observed_at=NOW + timedelta(days=30)), now=NOW)
    assert got.verdict == pf.FUTURE_DATED
    assert got.age_days is None
    # A date-only stamp is midnight in the SOURCE's zone, up to a day ahead of
    # UTC: inside that skew it is today, not the future (same as job_posts).
    assert pf.FUTURE_SKEW == jp._FUTURE_SKEW
    near = _row(observed_at=NOW + timedelta(hours=20))
    assert pf.classify(near, now=NOW).verdict == pf.FRESH_UNSOLVED
    assert pf.classify(near, now=NOW).age_days == 0


def test_a_vendor_first_seen_date_is_labelled_as_one():
    vendor = _row(days=10, kind="hiring_signal", source="predictleads",
                  detail={"date_basis": jp.BASIS_VENDOR, "still_open": None})
    got = pf.classify(vendor, now=NOW)
    assert got.verdict == pf.FRESH_UNSOLVED
    assert got.basis == pf.BASIS_VENDOR == "vendor_first_seen"
    # Never presented as the day the employer posted, and never as an onset.
    assert got.basis != pf.BASIS_EMPLOYER
    assert got.source_dated is False
    assert got.as_dict()["basis"] == "vendor_first_seen"

    employer = _row(days=10, kind="hiring_signal", source="careers_page_jsonld",
                    detail={"date_basis": jp.BASIS_EMPLOYER})
    mine = pf.classify(employer, now=NOW)
    assert mine.basis == pf.BASIS_EMPLOYER
    assert mine.source_dated is True


def test_a_row_with_no_stated_basis_is_our_own_sighting_not_an_onset():
    """`observed_at` is when WE saw it. It says nothing about when it began."""
    got = pf.classify(_row(days=2), now=NOW)
    assert got.basis == pf.BASIS_OBSERVED == "observed_at"
    assert got.source_dated is False
    # An unknown basis string is not trusted to mean anything better.
    odd = pf.classify(_row(days=2, detail={"date_basis": "invented"}), now=NOW)
    assert odd.basis == pf.BASIS_OBSERVED
    # detail_json that is not a dict is read as absent, not crashed on.
    assert pf.classify(_row(days=2, detail=["x"]), now=NOW).basis == pf.BASIS_OBSERVED


def test_the_basis_words_are_job_posts_own():
    assert (pf.BASIS_EMPLOYER, pf.BASIS_VENDOR, pf.BASIS_NONE) == jp.BASES
    assert pf.PAIN_KINDS == (le.PAIN, le.WEBSITE_PROBLEM, le.HIRING_SIGNAL)
    assert set(pf.PAIN_KINDS) < set(le.KINDS)


def test_now_must_be_handed_in_and_aware():
    with pytest.raises(TypeError):
        pf.classify(_row(days=1))  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        pf.classify(_row(days=1), now=datetime(2026, 12, 13))
    with pytest.raises(ValueError):
        pf.classify(_row(days=1), now=None)  # type: ignore[arg-type]


def test_a_naive_stored_timestamp_is_read_as_utc():
    """SQLite's DATETIME keeps no offset; the same instant comes back naive."""
    naive = _row(observed_at=_ago(89).replace(tzinfo=None))
    assert pf.classify(naive, now=NOW).verdict == pf.FRESH_UNSOLVED
    naive_old = _row(observed_at=_ago(90).replace(tzinfo=None))
    assert pf.classify(naive_old, now=NOW).verdict == pf.STALE


def test_the_module_never_reads_a_clock():
    text = MODULE.read_text(encoding="utf-8")
    for call in ("datetime.now(", "utcnow", ".today(", "time.time(", "monotonic(",
                 "func.now(", "import time"):
        assert call not in text, call


# --------------------------------------------------------------------------
# Leads
# --------------------------------------------------------------------------

def _account(db, label):
    user = m.User(email=f"{label}@example.com", email_verified=True)
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.commit()
    return user, strategy


def _lead(db, strategy, name="Sample Prospect"):
    lead = m.Lead(strategy_id=strategy.id, source="dataset", external_id=uuid.uuid4().hex,
                  full_name=name, title="Owner", company="Sample Contracting",
                  status=m.LeadStatus.ENRICHED)
    db.add(lead)
    db.commit()
    return lead


def _evidence(db, lead, *, days, kind=le.PAIN, source=le.SOURCE_WEBSITE, detail=None,
              fixed_days=None):
    row = le.record(db, lead, kind=kind, source=source, observed_at=_ago(days),
                    detail=detail, now=NOW)
    if fixed_days is not None:
        le.mark_fixed(db, row, now=_ago(fixed_days))
    return row


@pytest.fixture()
def world(db_session):
    owner, strategy = _account(db_session, "owner")
    other, other_strategy = _account(db_session, "other")
    return SimpleNamespace(db=db_session, owner=owner, strategy=strategy,
                           other=other, other_strategy=other_strategy)


def test_a_lead_with_a_fresh_unsolved_pain_moves_forward(world):
    lead = _lead(world.db, world.strategy)
    _evidence(world.db, lead, days=400)
    _evidence(world.db, lead, days=12, kind=le.WEBSITE_PROBLEM)
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id)
    assert got.decision == pf.ADVANCE
    assert got.reason == pf.REASON_FRESH
    assert got.counts == {pf.FRESH_UNSOLVED: 1, pf.STALE: 1, pf.SOLVED: 0,
                          pf.UNDATED: 0, pf.FUTURE_DATED: 0}
    assert len(got.items) == 2


def test_a_lead_with_no_evidence_moves_forward_by_default(world):
    """REQUIREMENT CHANGED (M-62): the owner decided on 2026-12-13 that a lead
    with NO recorded pain moves forward. This test used to pin the opposite
    default (`hold_back`, the literal reading of his first sentence), which
    held back nearly every lead because most have nothing on record. The
    reason still says `no_evidence`, so it is never read as a fresh pain."""
    lead = _lead(world.db, world.strategy)
    assert pf.NO_EVIDENCE_POLICY == pf.POLICY_ADVANCE
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id)
    assert got.decision == pf.ADVANCE
    assert got.reason == pf.REASON_NO_EVIDENCE
    assert got.items == ()
    assert got.no_evidence_policy == pf.POLICY_ADVANCE


def test_a_lead_with_no_evidence_is_held_back_under_the_other_policy(world):
    """The policy is still a parameter: the literal reading can be asked for."""
    lead = _lead(world.db, world.strategy)
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id,
                          no_evidence_policy=pf.POLICY_HOLD_BACK)
    assert got.decision == pf.HOLD_BACK
    # The reason still says WHY: nobody reading it mistakes it for a stale pain.
    assert got.reason == pf.REASON_NO_EVIDENCE
    assert got.no_evidence_policy == pf.POLICY_HOLD_BACK
    with pytest.raises(ValueError):
        pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id,
                        no_evidence_policy="sometimes")


def test_the_policy_only_covers_no_evidence_never_bad_evidence(world):
    """`advance` for a lead we know nothing about must not also wave through a
    lead whose only pain is fixed, stale or undated."""
    solved = _lead(world.db, world.strategy, "Solved Prospect")
    _evidence(world.db, solved, days=5, fixed_days=1)
    stale = _lead(world.db, world.strategy, "Stale Prospect")
    _evidence(world.db, stale, days=1200)
    for lead, reason in ((solved, pf.REASON_ALL_SOLVED), (stale, pf.REASON_ALL_STALE)):
        got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id,
                              no_evidence_policy=pf.POLICY_ADVANCE)
        assert (got.decision, got.reason) == (pf.HOLD_BACK, reason)


def test_evidence_that_is_not_a_pain_is_not_a_pain(world):
    """Funding news is dated evidence about the company; it is not a problem."""
    lead = _lead(world.db, world.strategy)
    _evidence(world.db, lead, days=3, kind=le.FUNDING, source=le.SOURCE_NEWSAPI)
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id)
    # REQUIREMENT CHANGED (M-62): the decision was HOLD_BACK while "no pain on
    # record" held a lead back; the owner's 2026-12-13 decision advances it.
    # What this test is about is unchanged: funding is NOT counted as a pain,
    # so the reason is `no_evidence` and no item is returned.
    assert (got.decision, got.reason) == (pf.ADVANCE, pf.REASON_NO_EVIDENCE)
    assert got.items == ()


def test_only_undated_or_future_dated_pain_holds_back(world):
    lead = _lead(world.db, world.strategy)
    _evidence(world.db, lead, days=2, kind=le.HIRING_SIGNAL,
              detail={"date_basis": jp.BASIS_NONE})
    _evidence(world.db, lead, days=-40)
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id)
    assert (got.decision, got.reason) == (pf.HOLD_BACK, pf.REASON_ONLY_UNDATED)
    assert got.counts[pf.UNDATED] == 1 and got.counts[pf.FUTURE_DATED] == 1


def test_a_solved_item_does_not_hide_a_stale_one(world):
    """Mixed, none fresh: the reason names what is left once the fixed ones are
    set aside."""
    lead = _lead(world.db, world.strategy)
    _evidence(world.db, lead, days=10, fixed_days=2)
    _evidence(world.db, lead, days=500, kind=le.WEBSITE_PROBLEM)
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id)
    assert (got.decision, got.reason) == (pf.HOLD_BACK, pf.REASON_ALL_STALE)


def test_a_mixed_batch_is_partitioned_with_counts(world):
    db = world.db
    fresh = _lead(db, world.strategy, "Fresh Prospect")
    _evidence(db, fresh, days=89)
    stale = _lead(db, world.strategy, "Stale Prospect")
    _evidence(db, stale, days=90)
    solved = _lead(db, world.strategy, "Solved Prospect")
    _evidence(db, solved, days=4, fixed_days=1)
    undated = _lead(db, world.strategy, "Undated Prospect")
    _evidence(db, undated, days=4, kind=le.HIRING_SIGNAL, detail={"date_basis": jp.BASIS_NONE})
    bare = _lead(db, world.strategy, "Bare Prospect")
    vendor = _lead(db, world.strategy, "Vendor Prospect")
    _evidence(db, vendor, days=30, kind=le.HIRING_SIGNAL, source="predictleads",
              detail={"date_basis": jp.BASIS_VENDOR})

    # REQUIREMENT CHANGED (M-62): the owner's 2026-12-13 decision makes
    # `advance` the default for a lead with no pain on record, so the literal
    # reading this block pins is now asked for by name. Its expectations are
    # the ones it always had; `truncated` is a new key (review fix 7).
    got = pf.select(db, [fresh, stale, solved, undated, bare, vendor], now=NOW,
                    owner_user_id=world.owner.id, no_evidence_policy=pf.POLICY_HOLD_BACK)
    assert [v.lead_id for v in got.advance] == [fresh.id, vendor.id]
    assert [v.lead_id for v in got.hold_back] == [stale.id, solved.id, undated.id, bare.id]
    assert got.counts == {
        "considered": 6, pf.ADVANCE: 2, pf.HOLD_BACK: 4, "not_owned": 0, "truncated": 0,
        "reasons": {pf.REASON_FRESH: 2, pf.REASON_ALL_STALE: 1, pf.REASON_ALL_SOLVED: 1,
                    pf.REASON_ONLY_UNDATED: 1, pf.REASON_NO_EVIDENCE: 1},
    }
    assert got.no_evidence_policy == pf.POLICY_HOLD_BACK

    # The default: the bare lead goes on, and ONLY the bare lead changes side.
    relaxed = pf.select(db, [fresh, stale, solved, undated, bare], now=NOW,
                        owner_user_id=world.owner.id)
    assert relaxed.no_evidence_policy == pf.POLICY_ADVANCE
    assert [v.lead_id for v in relaxed.advance] == [fresh.id, bare.id]
    assert [v.lead_id for v in relaxed.hold_back] == [stale.id, solved.id, undated.id]

    empty = pf.select(db, [], now=NOW, owner_user_id=world.owner.id)
    assert empty.advance == () and empty.hold_back == ()
    assert empty.counts["considered"] == 0


def test_another_accounts_lead_is_never_read(world):
    """R-C4: the owner filter runs BEFORE any evidence is read."""
    db = world.db
    mine = _lead(db, world.strategy, "Mine Prospect")
    _evidence(db, mine, days=5)
    theirs = _lead(db, world.other_strategy, "Theirs Prospect")
    _evidence(db, theirs, days=5)

    with pytest.raises(pf.LeadNotOwned):
        pf.lead_verdict(db, theirs, now=NOW, owner_user_id=world.owner.id)
    with pytest.raises(pf.LeadNotOwned):
        pf.lead_verdict(db, mine, now=NOW, owner_user_id=uuid.uuid4())
    with pytest.raises(pf.LeadNotOwned):
        pf.lead_verdict(db, mine, now=NOW, owner_user_id=None)  # type: ignore[arg-type]

    got = pf.select(db, [mine, theirs], now=NOW, owner_user_id=world.owner.id)
    assert [v.lead_id for v in got.advance] == [mine.id]
    assert got.hold_back == ()
    assert got.counts["not_owned"] == 1
    # Not in either list, and none of its evidence in anything returned.
    seen = {item.lead_id for v in got.advance + got.hold_back for item in v.items}
    assert seen == {mine.id}

    flipped = pf.select(db, [mine, theirs], now=NOW, owner_user_id=world.other.id)
    assert [v.lead_id for v in flipped.advance] == [theirs.id]
    assert flipped.counts["not_owned"] == 1


def _snapshot(db) -> dict:
    db.expire_all()
    return {table.name: sorted(repr(tuple(row)) for row in db.execute(sa.select(table)))
            for table in Base.metadata.sorted_tables}


def test_nothing_is_written_and_no_lead_status_moves(world):
    db = world.db
    held = _lead(db, world.strategy, "Held Prospect")
    _evidence(db, held, days=900)
    moved = _lead(db, world.strategy, "Moved Prospect")
    _evidence(db, moved, days=3)
    bare = _lead(db, world.strategy, "Bare Prospect")
    before = _snapshot(db)
    assert before["lead_evidence"] and before["leads"]

    pf.select(db, [held, moved, bare], now=NOW, owner_user_id=world.owner.id)
    pf.lead_verdict(db, held, now=NOW, owner_user_id=world.owner.id)
    assert not db.new and not db.dirty and not db.deleted

    assert _snapshot(db) == before
    for lead in (held, moved, bare):
        assert db.get(m.Lead, lead.id).status == m.LeadStatus.ENRICHED
    assert db.execute(sa.select(sa.func.count()).select_from(m.Message)).scalar_one() == 0


def test_the_module_has_no_write_call_in_it():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    writes = {"add", "add_all", "commit", "flush", "delete", "merge", "insert", "update",
              "bulk_save_objects", "setattr"}
    called = {node.func.attr if isinstance(node.func, ast.Attribute) else
              getattr(node.func, "id", "") for node in ast.walk(tree)
              if isinstance(node, ast.Call)}
    assert called & writes == set()
    # ... and it assigns to no attribute of a row or of anything else.
    assigned = [node for node in ast.walk(tree)
                if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign))
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                if isinstance(target, ast.Attribute)]
    assert assigned == []


# --------------------------------------------------------------------------
# Not a send gate (R-L1)
# --------------------------------------------------------------------------

def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _send_path_files() -> list[Path]:
    files: list[Path] = []
    for dotted in SEND_PATH:
        path = ROOT / dotted.replace(".", "/")
        if path.is_dir():
            files.extend(sorted(path.rglob("*.py")))
        else:
            assert path.with_suffix(".py").is_file(), f"{dotted} moved: update SEND_PATH"
            files.append(path.with_suffix(".py"))
    return files


def test_the_module_imports_nothing_from_workers_or_the_send_path():
    imported = _imports(MODULE)
    offenders = sorted(name for name in imported
                       if any(name == bad or name.startswith(bad + ".") for bad in SEND_PATH))
    assert offenders == []
    # No model client, no HTTP client, no fetcher.
    for banned in ("anthropic", "httpx", "requests", "app.services.anthropic_client",
                   "app.services.safe_fetch", "app.services.job_posts"):
        assert not any(n == banned or n.startswith(banned + ".") for n in imported), banned
    assert {n for n in imported if n.startswith("app.")} <= {
        "app.db.models", "app.services", "app.services.system_settings"} | {
        n for n in imported if n.startswith("app.db.models.")}


def test_the_send_path_does_not_mention_the_module():
    """It is a pipeline-stage decision about who goes on to enrichment and
    scoring. Freshness never blocks a send (signal_radar's rule), so nothing
    that dispatches, renders or guards a message may know this module exists.
    When the stage is wired into `app/workers/lead_tasks.py` that ONE file is
    the exception to add here, by name."""
    files = _send_path_files()
    assert len(files) > 20
    offenders = [str(path.relative_to(ROOT)) for path in files
                 if "pain_freshness" in path.read_text(encoding="utf-8")]
    # CHANGED 2026-12-13 (M-62): was `== []`. The requirement that changed is
    # the one this docstring names: the stage is now wired into
    # `app/workers/lead_tasks.py` (behind `pain_freshness_enabled`, default
    # False, record-only), so that ONE file is the exception. Any other
    # send-path file mentioning the module still turns this red.
    assert offenders == ["app/workers/lead_tasks.py"]


#: Every file under app/ that may mention the module, by name. ONE guard,
#: changed twice on 2026-12-13 (M-62); it began as "nothing calls it yet",
#: asserting an empty list. The two requirements that changed:
#:   1. review fix 2: the scoring gate takes its freshness verdict from
#:      `classify` here instead of keeping a second, different rule (180 days
#:      against the owner's 90), so `app/services/scoring_gate.py` calls it;
#:   2. the Run Pipeline v2 wiring: the flag is registered (default False) in
#:      `app/services/system_settings.py`, and the lead chain records the
#:      verdict (`app/workers/lead_tasks.py` (record_pain_freshness_impl)).
#: `app/db/models.py` and `app/services/account_erasure.py` name only the
#: column `leads.pain_freshness_json` (migration 0135): where the verdict is
#: stored, and where an erased lead's copy is nulled.
#: What the test protects is unchanged: anything else naming this module -- a
#: prompt, a route, a send-path file -- fails it and has to be added on purpose.
KNOWN_MENTIONS = ["app/db/models.py", "app/services/account_erasure.py",
                  "app/services/scoring_gate.py", "app/services/system_settings.py",
                  "app/workers/lead_tasks.py"]


def test_only_the_named_files_mention_it():
    mentions = [str(path.relative_to(ROOT)) for path in sorted((ROOT / "app").rglob("*.py"))
                if path != MODULE and "pain_freshness" in path.read_text(encoding="utf-8")]
    assert mentions == KNOWN_MENTIONS


# --------------------------------------------------------------------------
# The switch
# --------------------------------------------------------------------------

def test_the_flag_is_off_and_read_defensively(db_session):
    assert pf.FLAG == "pain_freshness_enabled"
    assert pf.FLAG_DEFAULT is False
    # Not registered in system_settings.DEFAULTS yet: that reads as OFF, not
    # as a KeyError that takes the caller down.
    assert pf.enabled(db_session) is False
    # Anything but a real True is off.
    for junk in (1, "true", "on", None, [True]):
        assert pf.enabled(db_session, read=lambda _db, _key, value=junk: value) is False
    assert pf.enabled(db_session, read=lambda _db, _key: True) is True

    def broken(_db, _key):
        raise RuntimeError("settings table unreachable")
    assert pf.enabled(db_session, read=broken) is False


# --------------------------------------------------------------------------
# Review fix 1: an unsolved item is aged from the LAST time it was seen
# unsolved, and the result says which date it used.
# --------------------------------------------------------------------------

def _seen(days: float) -> dict:
    return {"last_seen_at": _ago(days).isoformat()}


def test_a_problem_seen_again_today_is_fresh_and_keeps_its_first_sighting():
    got = pf.classify(_row(days=100, kind="website_problem", detail=_seen(0)), now=NOW)
    assert got.verdict == pf.FRESH_UNSOLVED
    assert got.aged_from == pf.AGED_FROM_LAST_SEEN
    assert got.age_days == 0
    assert got.first_seen_at == _ago(100)       # the first sighting is not lost
    assert got.seen_at == NOW
    assert got.as_dict()["aged_from"] == "last_seen_at"
    assert got.as_dict()["first_seen_at"] == _ago(100).isoformat()


def test_a_problem_never_seen_again_is_aged_from_its_first_sighting():
    got = pf.classify(_row(days=100, kind="website_problem"), now=NOW)
    assert (got.verdict, got.aged_from, got.age_days) == (pf.STALE, pf.AGED_FROM_OBSERVED, 100)
    assert got.seen_at == got.first_seen_at == _ago(100)
    assert got.last_seen_ignored is None


def test_the_last_sighting_obeys_the_same_strict_window():
    assert pf.classify(_row(days=400, detail=_seen(89)), now=NOW).verdict == pf.FRESH_UNSOLVED
    assert pf.classify(_row(days=400, detail=_seen(90)), now=NOW).verdict == pf.STALE


@pytest.mark.parametrize(("stamp", "why"), [
    ("yesterday-ish", "unreadable"),
    (17, "unreadable"),
    ((NOW - timedelta(days=300)).isoformat(), "before_first"),   # before the first sighting
    ((NOW + timedelta(days=30)).isoformat(), "in_the_future"),
])
def test_a_last_sighting_that_is_not_usable_never_makes_an_old_pain_fresh(stamp, why):
    got = pf.classify(_row(days=200, detail={"last_seen_at": stamp}), now=NOW)
    assert got.verdict == pf.STALE
    assert got.aged_from == pf.AGED_FROM_OBSERVED
    assert got.last_seen_ignored == why


def test_a_source_dated_row_is_not_re_aged_by_a_later_sighting():
    """Seeing a 200-day-old job post again today does not make it a new post:
    its date is the employer's, and `job_posts` calls that stale."""
    detail = {"date_basis": pf.BASIS_EMPLOYER, "still_open": True, **_seen(0)}
    got = pf.classify(_row(days=200, kind="hiring_signal", detail=detail), now=NOW)
    assert (got.verdict, got.aged_from) == (pf.STALE, pf.AGED_FROM_OBSERVED)
    assert got.last_seen_ignored == "source_dated"


def test_seen_again_does_not_beat_solved():
    got = pf.classify(_row(days=100, fixed_at=_ago(1), detail=_seen(0)), now=NOW)
    assert got.verdict == pf.SOLVED


# --------------------------------------------------------------------------
# Review fix 7: a read that hits the row cap says so, and is never "no evidence"
# --------------------------------------------------------------------------

def test_a_truncated_read_is_reported_and_never_reads_as_no_evidence(world):
    """Newest-first, cap 2: the two rows read are one lead's fresh ones, so the
    other two leads' rows were NOT read. Before the fix they came back
    `no_evidence`, which under the owner's policy would wave them through."""
    fresh = _lead(world.db, world.strategy, "Fresh Prospect")
    _evidence(world.db, fresh, days=1)
    _evidence(world.db, fresh, days=2, kind=le.WEBSITE_PROBLEM)
    older = _lead(world.db, world.strategy, "Older Prospect")
    _evidence(world.db, older, days=40)                  # fresh, but beyond the cap
    stale = _lead(world.db, world.strategy, "Stale Prospect")
    _evidence(world.db, stale, days=500)
    got = pf.select(world.db, [fresh, older, stale], now=NOW, owner_user_id=world.owner.id,
                    max_rows=2)
    assert got.truncated is True
    assert got.truncated_reason
    assert [v.lead_id for v in got.advance] == [fresh.id]      # a fresh pain WAS read
    assert {v.lead_id: (v.reason, v.truncated) for v in got.hold_back} == {
        older.id: (pf.REASON_TRUNCATED, True), stale.id: (pf.REASON_TRUNCATED, True)}
    assert pf.REASON_NO_EVIDENCE not in got.counts["reasons"]
    assert got.counts["truncated"] == 2

    one = pf.lead_verdict(world.db, older, now=NOW, owner_user_id=world.owner.id, max_rows=1)
    assert (one.decision, one.reason, one.truncated) == (pf.ADVANCE, pf.REASON_FRESH, False)


def test_a_read_exactly_at_the_cap_is_not_truncated(world):
    lead = _lead(world.db, world.strategy)
    _evidence(world.db, lead, days=500)
    _evidence(world.db, lead, days=600)
    got = pf.select(world.db, [lead], now=NOW, owner_user_id=world.owner.id, max_rows=2)
    assert got.truncated is False and got.truncated_reason is None
    assert got.counts["truncated"] == 0
    assert got.hold_back[0].reason == pf.REASON_ALL_STALE
    with pytest.raises(ValueError):
        pf.select(world.db, [lead], now=NOW, owner_user_id=world.owner.id, max_rows=0)


def test_one_leads_own_truncated_read_is_undecided(world):
    lead = _lead(world.db, world.strategy)
    for days in (500, 600, 700):
        _evidence(world.db, lead, days=days)
    got = pf.lead_verdict(world.db, lead, now=NOW, owner_user_id=world.owner.id, max_rows=2)
    assert (got.decision, got.reason, got.truncated) == (pf.HOLD_BACK, pf.REASON_TRUNCATED,
                                                         True)
