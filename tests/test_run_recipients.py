"""Who a run's mails go to: the owner, and the workspace's manager if it has one
(docs/features/run-pipeline-v2-run-recipients.md; P2.1 of
docs/program/run-pipeline-v2/STEPS.yaml).

Offline, SQLite, synthetic `example.com` addresses only (R-S5). Every
`created_at` an ordering depends on is pinned (M-69). The log test reads BOTH
`caplog` and structlog's capture (M-108).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest
import structlog
from sqlalchemy import func, select

from app.db import models as m
from app.services import run_recipients as rr

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)


def _user(db, email, **fields):
    values = {"email": email, "password_hash": "x", "email_verified": True}
    values.update(fields)
    user = m.User(**values)
    db.add(user)
    db.flush()
    return user


def _workspace(db, owner, slug="acme"):
    ws = m.Workspace(name=f"{slug} workspace", slug=slug, owner_user_id=owner.id)
    db.add(ws)
    db.flush()
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=owner.id, role="owner",
                             created_at=NOW - timedelta(days=90)))
    db.flush()
    return ws


def _member(db, ws, user, role, days_ago):
    db.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role,
                             created_at=NOW - timedelta(days=days_ago)))
    db.flush()


def _strategy(db, owner):
    product = m.Product(user_id=owner.id, name="Synthetic product", description="d",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.commit()
    return strategy


@pytest.fixture()
def owner(db_session):
    return _user(db_session, "owner@example.com")


def test_owner_and_every_manager_address_is_resolved_and_deduplicated(db_session, owner):
    ws = _workspace(db_session, owner)
    later = _user(db_session, "manager-later@example.com")
    first = _user(db_session, "manager-first@example.com")
    _member(db_session, ws, later, "manager", days_ago=5)
    _member(db_session, ws, first, "manager", days_ago=40)

    got = rr.recipients_for(db_session, _strategy(db_session, owner))

    assert got.owner.id == owner.id
    assert [u.email for u in got.managers] == ["manager-first@example.com",
                                               "manager-later@example.com"]
    assert got.manager.id == first.id, "the longest-standing manager is THE manager"
    assert got.manager_fallback is False
    assert got.workspace_id == ws.id
    addresses = [got.owner.email] + [u.email for u in got.managers]
    assert len(addresses) == len(set(addresses))


def test_a_workspace_with_no_manager_resolves_the_owner_alone_and_says_so(db_session, owner):
    ws = _workspace(db_session, owner)
    _member(db_session, ws, _user(db_session, "sdr@example.com"), "sdr", days_ago=3)
    _member(db_session, ws, _user(db_session, "viewer@example.com"), "viewer", days_ago=2)

    got = rr.recipients_for(db_session, _strategy(db_session, owner))

    assert got.owner.id == owner.id
    assert got.manager is None and got.managers == ()
    assert got.manager_fallback is True


def test_only_this_workspaces_members_are_ever_resolved(db_session, owner):
    """R-C4: another account's manager is never a recipient of this run."""
    mine = _workspace(db_session, owner)
    my_manager = _user(db_session, "mine@example.com")
    _member(db_session, mine, my_manager, "manager", days_ago=10)

    stranger = _user(db_session, "stranger@example.com")
    theirs = _workspace(db_session, stranger, slug="other")
    their_manager = _user(db_session, "theirs@example.com")
    _member(db_session, theirs, their_manager, "manager", days_ago=400)
    # The owner of THIS strategy is merely a manager in the stranger's workspace.
    _member(db_session, theirs, owner, "manager", days_ago=300)

    got = rr.recipients_for(db_session, _strategy(db_session, owner))
    assert got.owner.id == owner.id
    assert [u.id for u in got.managers] == [my_manager.id]

    other = rr.recipients_for(db_session, _strategy(db_session, stranger))
    assert other.owner.id == stranger.id
    # There, our owner really IS a manager -- and is one there only.
    assert [u.id for u in other.managers] == [their_manager.id, owner.id]
    assert my_manager.id not in [u.id for u in other.managers]


def test_a_suspended_or_unverified_manager_is_not_a_recipient(db_session, owner):
    ws = _workspace(db_session, owner)
    _member(db_session, ws, _user(db_session, "gone@example.com", is_suspended=True),
            "manager", days_ago=50)
    _member(db_session, ws, _user(db_session, "unproven@example.com", email_verified=False),
            "manager", days_ago=40)
    good = _user(db_session, "good@example.com")
    _member(db_session, ws, good, "manager", days_ago=1)

    got = rr.recipients_for(db_session, _strategy(db_session, owner))
    assert [u.id for u in got.managers] == [good.id]
    assert rr.mailable(got.owner) is True


def test_an_owner_with_no_workspace_row_resolves_alone_and_creates_nothing(db_session, owner):
    """A workspace is created on first use; resolving recipients is a read."""
    got = rr.recipients_for(db_session, _strategy(db_session, owner))
    assert got.owner.id == owner.id and got.manager is None
    assert got.workspace_id is None and got.manager_fallback is True
    assert db_session.execute(select(func.count()).select_from(m.Workspace)).scalar() == 0


def test_a_strategy_whose_owner_cannot_be_found_is_refused_not_guessed(db_session, owner):
    import uuid

    strategy = m.Strategy(id=uuid.uuid4(), product_id=uuid.uuid4(),
                          flow_type=m.FlowType.WITH_CLIENTS)   # points at no product
    with pytest.raises(rr.RecipientsUnavailable):
        rr.recipients_for(db_session, strategy)


def test_no_address_reaches_any_log_line(db_session, owner, caplog):
    ws = _workspace(db_session, owner)
    _member(db_session, ws, _user(db_session, "manager@example.com", full_name="Sam Synthetic"),
            "manager", days_ago=9)
    strategy = _strategy(db_session, owner)

    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        rr.recipients_for(db_session, strategy)

    lines = ([r.getMessage().lower() for r in caplog.records]
             + [repr(e).lower() for e in events])
    assert lines, "the resolution logged nothing at all"
    for line in lines:
        assert "@" not in line and "example.com" not in line, line
        assert "synthetic" not in line, line
