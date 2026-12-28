"""Two opt-outs of one person at the same moment, on REAL PostgreSQL.

SQLite has one writer, so tests/test_unsubscribe_route_repairs.py can only
imitate the race. Here two connections run it: both look, both find nothing,
the second waits for the first one's row and is then refused by the unique
index. In production that was a 500 and a lost answer to an opt-out.
"""

from __future__ import annotations

import threading

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.db import models as m
from app.services import consent
from app.workers import lead_tasks
from tests.test_account_erasure import _user


def _lead(db) -> m.Lead:
    owner = _user(db, "race@erasure-pg.test")
    product = m.Product(user_id=owner.id, name="Synthetic", description="Synthetic product",
                        type=m.ProductType.PRODUCT)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.NO_CLIENTS)
    db.add(strategy)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="synthetic", external_id="race-1",
                  full_name="Sam Sample", email="sam.sample@example.com",
                  phone="+13125550141", linkedin_url="https://www.linkedin.com/in/sam-synthetic",
                  status=m.LeadStatus.CONTACTED)
    db.add(lead)
    db.commit()
    return lead


def test_both_succeed_and_the_person_is_suppressed_once(pg_engine, db_session, monkeypatch):
    lead_id = _lead(db_session).id
    both_looked = threading.Barrier(2, timeout=10)
    real, waited = lead_tasks.is_suppressed, threading.local()

    def looked(*args, **kwargs):
        found = real(*args, **kwargs)
        if not getattr(waited, "done", False):
            waited.done = True
            both_looked.wait()                # neither writes before both have looked
        return found

    monkeypatch.setattr(lead_tasks, "is_suppressed", looked)
    applied, errors = [], []

    def opt_out():
        with sessionmaker(bind=pg_engine)() as db:
            try:
                applied.append(consent.suppress_everywhere(
                    db, db.get(m.Lead, lead_id), source="link",
                    reason="unsubscribed_link")["applied"])
            except Exception as exc:  # noqa: BLE001 -- reported by the assert below
                errors.append(type(exc).__name__)

    threads = [threading.Thread(target=opt_out) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == [] and len(applied) == 2
    for channel in (consent.EMAIL, consent.PHONE, consent.LINKEDIN):
        assert sorted(a[channel] for a in applied) == ["already", "suppressed"]
    db_session.rollback()
    assert db_session.scalar(select(func.count(m.SuppressionEntry.id))) == 2     # email, phone
    assert db_session.scalar(select(func.count(m.LinkedInSuppression.id))) == 1
    assert db_session.scalar(select(func.count(m.ConsentEvent.id)).where(
        m.ConsentEvent.kind == consent.SUPPRESSED)) == 3
