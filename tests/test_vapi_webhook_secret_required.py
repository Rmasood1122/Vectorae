"""Vapi's webhook_secret is required on Admin > Integrations.

Without it /webhooks/vapi fails closed (verify_vapi), so the card must not
read "Configured" with only api_key + phone_number_id set."""

from app.services import credentials


def _vapi(status):
    return next(p for p in status if p["provider"] == "vapi")


def test_webhook_secret_is_listed_as_required():
    spec = credentials.spec_for("vapi")
    assert "webhook_secret" in spec.keys
    assert "webhook_secret" not in spec.optional


def test_not_configured_without_webhook_secret(db_session):
    credentials.set_system_secret(db_session, "vapi", "api_key", "k")
    credentials.set_system_secret(db_session, "vapi", "phone_number_id", "p")
    vapi = _vapi(credentials.system_status(db_session))
    assert vapi["configured"] is False
    key = next(k for k in vapi["keys"] if k["key"] == "webhook_secret")
    assert key == {"key": "webhook_secret", "is_set": False, "optional": False}
    assert credentials.is_configured(db_session, "vapi") is False


def test_configured_with_all_three(db_session):
    for k in ("api_key", "phone_number_id", "webhook_secret"):
        credentials.set_system_secret(db_session, "vapi", k, "v")
    assert _vapi(credentials.system_status(db_session))["configured"] is True
    assert credentials.is_configured(db_session, "vapi") is True


def test_admin_can_still_save_webhook_secret(client, db_session, test_user):
    test_user.is_admin = True
    db_session.commit()
    resp = client.put("/admin/integrations/vapi",
                      json={"values": {"api_key": "k", "phone_number_id": "p",
                                       "webhook_secret": "s3cret"}})
    assert resp.status_code == 200, resp.text
    assert "s3cret" not in resp.text
    assert resp.json()["configured"] is True
