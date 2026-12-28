"""Weekly send volume per strategy (docs/features/run-pipeline-v2-send-health.md).

The owner's rule (P12): 22,500 mails sent in a week is healthy, fewer is not,
and the number is per strategy. Every clock and every row timestamp is pinned
(R-G6, M-69); every address is synthetic (R-S5).
"""

from __future__ import annotations

import ast
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import structlog
from sqlalchemy import event, insert

from app.db import models as m

NOW = datetime(2026, 9, 14, 9, 0, tzinfo=UTC)
IN_WEEK = NOW - timedelta(days=2)
ROOT = Path(__file__).resolve().parents[1]

#: Modules on or beside the dispatch path. send_health may import none of them.
DISPATCH_PATH = (
    "app.workers", "app.integrations", "app.services.sequence_engine",
    "app.services.send_review", "app.services.send_holds", "app.services.email_sender",
    "app.services.custom_smtp_service", "app.services.smtp_channel",
    "app.services.daily_send_approval", "app.services.first_touch_guard",
    "app.services.campaign_control", "app.services.recipient_guards",
    "app.services.send_time", "app.services.run_recipients",
)


def _owner(db, label: str = "owner") -> m.User:
    user = m.User(email=f"{label}-{uuid.uuid4().hex[:8]}@example.com")
    db.add(user)
    db.flush()
    return user


def _strategy(db, user: m.User) -> m.Strategy:
    product = m.Product(user_id=user.id, name="Synthetic product",
                        description="synthetic", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    return strategy


def _sequence(db, strategy, channel=m.ChannelType.EMAIL) -> m.Sequence:
    seq = m.Sequence(strategy_id=strategy.id, channel=channel, name="Synthetic cadence",
                     status=m.SequenceStatus.ACTIVE)
    db.add(seq)
    db.flush()
    return seq


def _lead(db, strategy) -> m.Lead:
    lead = m.Lead(strategy_id=strategy.id, source="synthetic",
                  external_id=uuid.uuid4().hex, full_name="Sam Sample",
                  email=f"lead-{uuid.uuid4().hex[:10]}@example.com",
                  status=m.LeadStatus.CONTACTED)
    db.add(lead)
    db.flush()
    return lead


def _messages(db, seq, lead, count, *, sent_at=IN_WEEK, status=m.MessageStatus.SENT,
              channel=m.ChannelType.EMAIL, created_at=None):
    """Bulk-insert `count` messages with every timestamp pinned."""
    created = created_at or NOW - timedelta(days=30)
    rows = [{"id": uuid.uuid4(), "sequence_id": seq.id, "lead_id": lead.id,
             "channel": channel, "step_no": 2, "template": "synthetic brief",
             "variant": "A", "status": status, "sent_at": sent_at,
             "created_at": created, "updated_at": created, "open_count": 0}
            for _ in range(count)]
    if rows:
        db.execute(insert(m.Message), rows)
    db.commit()


@pytest.fixture()
def world(db_session):
    owner = _owner(db_session)
    strategy = _strategy(db_session, owner)
    seq = _sequence(db_session, strategy)
    lead = _lead(db_session, strategy)
    db_session.commit()
    return {"db": db_session, "owner": owner, "strategy": strategy, "seq": seq, "lead": lead}


def _weekly(world, **kwargs):
    from app.services import send_health

    kwargs.setdefault("now", NOW)
    return send_health.weekly(world["db"], strategy_id=world["strategy"].id,
                              owner_user_id=world["owner"].id, **kwargs)


# --- the count ---------------------------------------------------------------

def test_the_count_is_sent_rows_in_the_week_scoped_to_the_strategy(world):
    db = world["db"]
    _messages(db, world["seq"], world["lead"], 5)
    # A second strategy of the SAME owner: 22,500 is per strategy (P12-A1).
    sibling = _strategy(db, world["owner"])
    _messages(db, _sequence(db, sibling), _lead(db, sibling), 4)
    # Another account entirely.
    stranger = _strategy(db, _owner(db, "stranger"))
    _messages(db, _sequence(db, stranger), _lead(db, stranger), 3)

    health = _weekly(world, threshold=100)
    assert health.sent == 5
    assert health.strategy_id == world["strategy"].id


def test_the_count_reads_sent_at_and_never_created_at(world):
    db = world["db"]
    # Created inside the week, sent before it: not this week's send (M-70).
    _messages(db, world["seq"], world["lead"], 2, sent_at=NOW - timedelta(days=9),
              created_at=NOW - timedelta(days=1))
    # Created long ago, sent inside the week: this week's send.
    _messages(db, world["seq"], world["lead"], 3, sent_at=IN_WEEK,
              created_at=NOW - timedelta(days=60))
    # Created inside the week and never sent.
    _messages(db, world["seq"], world["lead"], 4, sent_at=None,
              status=m.MessageStatus.SCHEDULED, created_at=NOW - timedelta(days=1))
    assert _weekly(world, threshold=100).sent == 3


def test_the_window_is_seven_days_half_open(world):
    db = world["db"]
    start = NOW - timedelta(days=7)
    _messages(db, world["seq"], world["lead"], 1, sent_at=start)                 # counted
    _messages(db, world["seq"], world["lead"], 1, sent_at=start - timedelta(seconds=1))
    _messages(db, world["seq"], world["lead"], 1, sent_at=NOW - timedelta(seconds=1))  # counted
    _messages(db, world["seq"], world["lead"], 1, sent_at=NOW)                   # next week's
    health = _weekly(world, threshold=100)
    assert health.sent == 2
    assert (health.window_start, health.window_end) == (start, NOW)


def test_only_email_that_actually_left_is_counted(world):
    db = world["db"]
    _messages(db, world["seq"], world["lead"], 2)                                 # SENT
    _messages(db, world["seq"], world["lead"], 1, status=m.MessageStatus.BOUNCED)
    _messages(db, world["seq"], world["lead"], 1, status=m.MessageStatus.REJECTED_DOWNSTREAM)
    # Rows that carry a sent_at but did not leave as a sent email.
    _messages(db, world["seq"], world["lead"], 3, status=m.MessageStatus.FAILED)
    _messages(db, world["seq"], world["lead"], 3, status=m.MessageStatus.CANCELLED)
    _messages(db, world["seq"], world["lead"], 3, status=m.MessageStatus.SENDING)
    wa = _sequence(db, world["strategy"], m.ChannelType.WHATSAPP)
    _messages(db, wa, world["lead"], 6, channel=m.ChannelType.WHATSAPP)
    assert _weekly(world, threshold=100).sent == 4


# --- the verdict -------------------------------------------------------------

def test_the_default_threshold_is_the_owners_number(world):
    from app.services import send_health

    assert send_health.DEFAULT_WEEKLY_THRESHOLD == 22500
    assert _weekly(world).threshold == 22500


@pytest.mark.parametrize("sent,verdict", [(22500, "healthy"), (22499, "unhealthy"),
                                          (22501, "healthy"), (0, "unhealthy")])
def test_classify_at_the_owners_number(sent, verdict):
    from app.services import send_health

    assert send_health.classify(sent, send_health.DEFAULT_WEEKLY_THRESHOLD) == verdict


def test_exactly_the_threshold_is_healthy_and_one_fewer_is_not(world):
    """The owner wrote "22500 mails weekly is sending" for healthy and "less
    than 22500" for unhealthy: exactly 22,500 is healthy. Real rows, real number."""
    db = world["db"]
    _messages(db, world["seq"], world["lead"], 22499)
    below = _weekly(world)
    assert (below.sent, below.verdict, below.shortfall) == (22499, "unhealthy", 1)
    _messages(db, world["seq"], world["lead"], 1)
    exact = _weekly(world)
    assert (exact.sent, exact.verdict, exact.shortfall) == (22500, "healthy", 0)


def test_the_threshold_is_a_parameter(world):
    _messages(world["db"], world["seq"], world["lead"], 3)
    assert _weekly(world, threshold=3).verdict == "healthy"
    assert _weekly(world, threshold=4).verdict == "unhealthy"
    assert _weekly(world, threshold=4).shortfall == 1


@pytest.mark.parametrize("bad", [0, -1, True, 22500.0, None, "22500"])
def test_a_threshold_that_is_not_a_positive_whole_number_is_refused(world, bad):
    with pytest.raises(ValueError):
        _weekly(world, threshold=bad)


def test_a_clock_without_a_zone_is_refused(world):
    with pytest.raises(ValueError):
        _weekly(world, now=datetime(2026, 9, 14, 9, 0))  # noqa: DTZ001 - the point


# --- tenancy (R-C4) ----------------------------------------------------------

def test_another_accounts_strategy_reads_exactly_like_a_missing_one(world):
    from app.services import send_health

    db = world["db"]
    stranger = _owner(db, "stranger")
    db.commit()
    with pytest.raises(send_health.StrategyNotFound) as theirs:
        send_health.weekly(db, strategy_id=world["strategy"].id,
                           owner_user_id=stranger.id, now=NOW)
    with pytest.raises(send_health.StrategyNotFound) as missing:
        send_health.weekly(db, strategy_id=uuid.uuid4(),
                           owner_user_id=world["owner"].id, now=NOW)
    assert str(theirs.value) == str(missing.value)


# --- sending badly: bounces and complaints -----------------------------------

def test_bounce_and_rejection_figures_ride_beside_the_volume(world):
    db = world["db"]
    _messages(db, world["seq"], world["lead"], 16)
    _messages(db, world["seq"], world["lead"], 3, status=m.MessageStatus.BOUNCED)
    _messages(db, world["seq"], world["lead"], 1, status=m.MessageStatus.REJECTED_DOWNSTREAM)
    # Last week's bounce is not this week's.
    _messages(db, world["seq"], world["lead"], 5, status=m.MessageStatus.BOUNCED,
              sent_at=NOW - timedelta(days=10))
    health = _weekly(world, threshold=10)
    assert health.verdict == "healthy"          # volume alone says "fine" ...
    assert (health.sent, health.bounced, health.rejected_downstream) == (20, 3, 1)
    assert health.bounce_rate == pytest.approx(0.15)   # ... the bounce rate does not


def test_the_complaint_figure_is_a_named_proxy_not_a_complaint_feed(world):
    db = world["db"]
    _messages(db, world["seq"], world["lead"], 10)
    other = _strategy(db, world["owner"])
    other_lead, second = _lead(db, other), _lead(db, world["strategy"])
    for lead, event_, ts in [
        (world["lead"], m.OutcomeEvent.UNSUBSCRIBED, IN_WEEK),
        # Changed 2026-12-28: people are counted, not clicks of one link.
        (world["lead"], m.OutcomeEvent.UNSUBSCRIBED, IN_WEEK),
        (second, m.OutcomeEvent.UNSUBSCRIBED, IN_WEEK),
        (world["lead"], m.OutcomeEvent.UNSUBSCRIBED, NOW - timedelta(days=8)),   # last week
        (world["lead"], m.OutcomeEvent.REPLIED, IN_WEEK),                        # not an opt-out
        (other_lead, m.OutcomeEvent.UNSUBSCRIBED, IN_WEEK),                      # other strategy
    ]:
        db.add(m.Outcome(lead_id=lead.id, strategy_id=lead.strategy_id, event=event_,
                         channel="email", ts=ts))
    db.commit()
    health = _weekly(world, threshold=100)
    assert health.unsubscribed == 2
    assert health.complaint_source == "proxy_unsubscribes"
    assert health.complaint_rate == pytest.approx(0.2)


def test_rates_are_absent_not_zero_when_nothing_was_sent(world):
    health = _weekly(world)
    assert health.sent == 0
    assert health.bounce_rate is None and health.complaint_rate is None
    assert health.as_dict()["bounce_rate"] is None


# --- it never holds a send (P12-A3, R-L1) ------------------------------------

def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_the_module_imports_nothing_from_the_dispatch_path():
    imported = _imports(ROOT / "app/services/send_health.py")
    offenders = sorted(name for name in imported
                       if any(name == bad or name.startswith(bad + ".") for bad in DISPATCH_PATH))
    assert offenders == []
    assert {n for n in imported if n.startswith("app.")} <= {
        "app.core.logging", "app.core.logging.get_logger", "app.db.models"} | {
        n for n in imported if n.startswith("app.db.models.")}


def test_measuring_writes_nothing_at_all(world):
    """An unhealthy verdict changes no row: no hold, no reschedule, no pause."""
    db = world["db"]
    _messages(db, world["seq"], world["lead"], 2)
    _messages(db, world["seq"], world["lead"], 3, sent_at=None,
              status=m.MessageStatus.SCHEDULED)

    def snapshot():
        db.expire_all()
        rows = db.query(m.Message).order_by(m.Message.id).all()
        return ([(r.id, r.status, r.scheduled_at, r.sent_at, r.error) for r in rows],
                db.get(m.Strategy, world["strategy"].id).campaign_state)

    before = snapshot()
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split(None, 1)[0].upper())

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        health = _weekly(world)
        db.commit()
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert health.verdict == "unhealthy"
    assert statements and set(statements) == {"SELECT"}
    assert not db.new and not db.dirty and not db.deleted
    assert snapshot() == before


# --- logs (M-108) ------------------------------------------------------------

def test_no_address_reaches_any_log_line(world, caplog):
    _messages(world["db"], world["seq"], world["lead"], 2)
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        _weekly(world)
    text = caplog.text + repr(events)
    assert world["lead"].email not in text and world["owner"].email not in text
    assert "@" not in text
    assert "Sam Sample" not in text and "Synthetic product" not in text
    assert any(e.get("event") == "send_health_measured" for e in events)
