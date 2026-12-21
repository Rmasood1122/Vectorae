"""POST /strategies/{id}/leads/verify/imported -- the REST surface of
app/services/bulk_verify_imported.py (docs/features/bulk-import-manual-verify.md,
"Bulk action").

Pins the route's contract: a preview by default, an apply that needs the
count, a reason is required, and another tenant's strategy answers the same
404 as a missing one (R-C4). Offline and deterministic (R-G6).
"""

from __future__ import annotations

import uuid

import pytest

from app.db import models as m


@pytest.fixture()
def strategy(db_session, test_user):
    product = m.Product(user=test_user, name="P", description="d",
                        type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    row = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture()
def auth(test_user):
    from tests.conftest import auth_headers

    return auth_headers(test_user)


def _imported(db_session, strategy, status=m.LeadStatus.FLAGGED):
    lead = m.Lead(strategy_id=strategy.id, source="bulk_import", status=status,
                  email=f"{uuid.uuid4().hex[:8]}@example.com", title="Owner")
    db_session.add(lead)
    db_session.commit()
    return lead


def test_a_request_with_no_body_is_a_preview(client, db_session, strategy, auth):
    lead = _imported(db_session, strategy)

    r = client.post(f"/strategies/{strategy.id}/leads/verify/imported", headers=auth,
                    json={})

    assert r.status_code == 200, r.text
    assert r.json()["dry_run"] is True
    assert r.json()["eligible"] == 1
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.FLAGGED


def test_an_apply_without_the_count_is_refused(client, db_session, strategy, auth):
    _imported(db_session, strategy)

    r = client.post(f"/strategies/{strategy.id}/leads/verify/imported", headers=auth,
                    json={"dry_run": False, "reason": "ok"})

    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "bulk_verify_count_required"


def test_an_apply_with_a_blank_reason_is_refused(client, db_session, strategy, auth):
    _imported(db_session, strategy)

    r = client.post(f"/strategies/{strategy.id}/leads/verify/imported", headers=auth,
                    json={"dry_run": False, "reason": " ", "expected_count": 1})

    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "bulk_verify_reason_required"


def test_an_apply_verifies_the_leads(client, db_session, strategy, auth):
    lead = _imported(db_session, strategy)

    r = client.post(f"/strategies/{strategy.id}/leads/verify/imported", headers=auth,
                    json={"dry_run": False, "reason": "uploaded by me",
                          "expected_count": 1})

    assert r.status_code == 200, r.text
    assert r.json()["verified"] == 1
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED


def test_a_stale_count_is_refused_with_409(client, db_session, strategy, auth):
    _imported(db_session, strategy)

    r = client.post(f"/strategies/{strategy.id}/leads/verify/imported", headers=auth,
                    json={"dry_run": False, "reason": "ok", "expected_count": 5})

    assert r.status_code == 409
    assert r.json()["detail"]["error"] == "bulk_verify_count_changed"


def test_another_tenants_strategy_answers_404(client, db_session, test_user, auth):
    other = m.User(email="other-verify@leadpilot.dev", email_verified=True)
    db_session.add(other)
    db_session.flush()
    product = m.Product(user=other, name="Q", description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    theirs = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(theirs)
    db_session.commit()
    _imported(db_session, theirs)

    r = client.post(f"/strategies/{theirs.id}/leads/verify/imported", headers=auth,
                    json={"dry_run": True})

    assert r.status_code == 404
