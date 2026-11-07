"""Permanently stopping a strategy's outreach: terminal, resume refused,
owner-only."""

import uuid


def test_stop_is_permanent(client, db_session, verified_strategy):
    r = client.post(f"/strategies/{verified_strategy.id}/campaign/stop")
    assert r.status_code == 200, r.text
    assert r.json()["campaign_state"] == "stopped"
    db_session.refresh(verified_strategy)
    assert verified_strategy.campaign_state == "stopped"

    r = client.post(f"/strategies/{verified_strategy.id}/campaign/resume")
    assert r.status_code == 409
    db_session.refresh(verified_strategy)
    assert verified_strategy.campaign_state == "stopped"


def test_stop_unknown_strategy_is_404(client):
    assert client.post(f"/strategies/{uuid.uuid4()}/campaign/stop").status_code == 404
