"""Feature Group 8 — workspaces, roles, manager approval, white label.

What must hold:
  * a member acting in a workspace (X-Workspace-Id) works on the OWNER's
    data; a workspace you are not in is a 404;
  * roles are enforced at the API: viewers read-only; SDRs cannot touch
    integrations/costs or delete; personal routes ignore the header; admin
    rights come from the person signed in, never the workspace owner;
  * an SDR's launch waits for a manager; nothing is enrolled until approval;
  * invitations are single-use, expiring and bound to the invited address;
  * who may change or remove whom follows the role ladder;
  * white label: owner-only, validated, domain verified by DNS, served to
    the matching host only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.db import models as m
from app.services import rbac, system_settings, workspaces

from .conftest import auth_headers


def _user(db, email):
    user = m.User(email=email, email_verified=True)
    db.add(user)
    db.commit()
    return user


@pytest.fixture()
def team(db_session, test_user):
    ws = workspaces.personal_workspace(db_session, test_user)
    people = {}
    for role in ("manager", "sdr", "viewer"):
        user = _user(db_session, f"{role}@team.dev")
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role))
        people[role] = user
    db_session.commit()
    return ws, people


def _as(user, ws=None):
    headers = auth_headers(user)
    if ws is not None:
        headers["X-Workspace-Id"] = str(ws.id)
    return headers


def test_personal_workspace_is_created_once(client, db_session, test_user):
    listed = client.get("/workspaces").json()
    assert len(listed) == 1 and listed[0]["role"] == "owner" and listed[0]["is_personal"]
    assert client.get("/workspaces").json()[0]["id"] == listed[0]["id"]
    assert db_session.query(m.Workspace).count() == 1


def test_members_act_on_the_owners_data(client, team, verified_strategy):
    ws, people = team
    path = f"/strategies/{verified_strategy.id}/funnel"
    assert client.get(path, headers=_as(people["sdr"], ws)).status_code == 200
    assert client.get(path, headers=_as(people["sdr"])).status_code == 404   # own workspace
    outsider = people["viewer"]
    assert client.get("/workspaces", headers=_as(outsider)).status_code == 200


def test_unknown_or_foreign_workspace(client, db_session, team):
    ws, people = team
    stranger = _user(db_session, "stranger@x.dev")
    assert client.get("/deals", headers=_as(stranger, ws)).status_code == 404
    bad = {**auth_headers(people["sdr"]), "X-Workspace-Id": "not-a-uuid"}
    assert client.get("/deals", headers=bad).status_code == 400


def test_roles_are_enforced(client, db_session, team, verified_strategy, test_user):
    ws, people = team
    viewer, sdr, manager = people["viewer"], people["sdr"], people["manager"]
    assert client.get("/deals", headers=_as(viewer, ws)).status_code == 200
    assert client.post("/deals", json={"value": 1}, headers=_as(viewer, ws)).status_code == 403

    made = client.post("/deals", json={"value": 10}, headers=_as(sdr, ws))
    assert made.status_code == 201
    deal = db_session.get(m.Deal, __import__("uuid").UUID(made.json()["id"]))
    assert deal.user_id == test_user.id                 # the OWNER's deal
    assert client.delete(f"/deals/{deal.id}", headers=_as(sdr, ws)).status_code == 403
    assert client.post("/costs", json={"amount": 5}, headers=_as(sdr, ws)).status_code == 403
    assert client.post("/costs", json={"amount": 5}, headers=_as(manager, ws)).status_code == 201
    assert client.delete(f"/deals/{deal.id}", headers=_as(manager, ws)).status_code == 204


def test_personal_routes_and_admin_use_the_signed_in_user(client, db_session, team,
                                                          test_user):
    ws, people = team
    me = client.get("/auth/me", headers=_as(people["sdr"], ws)).json()
    assert me["email"] == "sdr@team.dev"

    test_user.is_admin = True
    db_session.commit()
    assert client.get("/admin/integrations").status_code == 200
    assert client.get("/admin/integrations",
                      headers=_as(people["manager"], ws)).status_code == 403


def _launchable(db, verified_strategy):
    seq = m.Sequence(strategy_id=verified_strategy.id, channel=m.ChannelType.EMAIL,
                     name="Launch me", status=m.SequenceStatus.DRAFT)
    db.add(seq)
    db.flush()
    db.add(m.SequenceStep(sequence_id=seq.id, step_no=1, template="hi", delay_days=0))
    db.commit()
    return seq


def test_sdr_launch_waits_for_a_manager(client, db_session, team, verified_strategy,
                                        verified_leads, gmail_account, fake_claude,
                                        queued_jobs, test_user):
    ws, people = team
    seq = _launchable(db_session, verified_strategy)
    held = client.post(f"/sequences/{seq.id}/enroll", json={}, headers=_as(people["sdr"], ws))
    assert held.status_code == 202 and held.json() == {"enrolled": 0,
                                                       "status": "pending_approval"}
    db_session.refresh(seq)
    assert seq.status is m.SequenceStatus.PENDING_APPROVAL
    assert db_session.query(m.Message).filter_by(sequence_id=seq.id).count() == 0
    notified = {uid for uid, event, _ in queued_jobs["events"] if event == "approval_requested"}
    assert notified == {str(test_user.id), str(people["manager"].id)}

    assert client.post(f"/sequences/{seq.id}/approve",
                       headers=_as(people["sdr"], ws)).status_code == 403
    pending = client.get("/approvals", headers=_as(people["sdr"], ws)).json()
    assert pending[0]["state"] == "pending" and pending[0]["requested_by"] == "sdr@team.dev"

    approved = client.post(f"/sequences/{seq.id}/approve", headers=_as(people["manager"], ws))
    assert approved.json() == {"status": "active", "enrolled": 3}
    assert db_session.query(m.Message).filter_by(sequence_id=seq.id).count() == 3
    decided = [(uid, kw) for uid, event, kw in queued_jobs["events"]
               if event == "approval_decided"]
    assert decided[0][0] == str(people["sdr"].id) and "approved" in decided[0][1]["title"]

    again = client.post(f"/sequences/{seq.id}/enroll", json={}, headers=_as(people["sdr"], ws))
    assert "status" not in again.json()      # approved once; no second approval


def test_reject_and_approval_optional(client, db_session, team, verified_strategy,
                                      verified_leads, gmail_account, fake_claude):
    ws, people = team
    seq = _launchable(db_session, verified_strategy)
    client.post(f"/sequences/{seq.id}/enroll", json={}, headers=_as(people["sdr"], ws))
    rejected = client.post(f"/sequences/{seq.id}/reject", json={"note": "Tone it down"})
    assert rejected.json() == {"status": "draft"}
    declined = client.get("/approvals", headers=_as(people["viewer"], ws)).json()
    assert declined[0]["state"] == "declined" and declined[0]["note"] == "Tone it down"

    ws.approval_required = False
    db_session.commit()
    direct = client.post(f"/sequences/{seq.id}/enroll", json={}, headers=_as(people["sdr"], ws))
    assert direct.json() == {"enrolled": 3}


def test_invitations(client, db_session, team, test_user):
    ws, people = team
    made = client.post("/workspaces/current/invitations",
                       json={"email": "New@Agency.dev", "role": "sdr"})
    assert made.status_code == 201 and made.json()["email"] == "new@agency.dev"
    token = made.json()["link"].split("token=", 1)[1]
    listed = client.get("/workspaces/current/invitations").json()
    assert [i["email"] for i in listed] == ["new@agency.dev"]

    wrong = _user(db_session, "someone@else.dev")
    assert client.post("/workspaces/invitations/accept", json={"token": token},
                       headers=_as(wrong)).status_code == 403
    invitee = _user(db_session, "new@agency.dev")
    ok = client.post("/workspaces/invitations/accept", json={"token": token},
                     headers=_as(invitee))
    assert ok.json() == {"workspace_id": str(ws.id), "name": ws.name, "role": "sdr"}
    assert client.post("/workspaces/invitations/accept", json={"token": token},
                       headers=_as(invitee)).status_code == 409
    roles = {m_["email"]: m_["role"] for m_ in client.get("/workspaces/current/members").json()}
    assert roles["new@agency.dev"] == "sdr"
    ids = {w["id"] for w in client.get("/workspaces", headers=_as(invitee)).json()}
    assert str(ws.id) in ids

    manager = _as(people["manager"], ws)
    assert client.post("/workspaces/current/invitations",
                       json={"email": "boss@x.dev", "role": "manager"},
                       headers=manager).status_code == 403
    assert client.post("/workspaces/current/invitations",
                       json={"email": "rep@x.dev", "role": "sdr"},
                       headers=manager).status_code == 201
    assert client.post("/workspaces/current/invitations",
                       json={"email": "v@x.dev", "role": "viewer"},
                       headers=_as(people["viewer"], ws)).status_code == 403
    assert client.post("/workspaces/current/invitations",
                       json={"email": "sdr@team.dev", "role": "viewer"}).status_code == 409

    late = client.post("/workspaces/current/invitations", json={"email": "late@x.dev",
                                                                "role": "viewer"}).json()
    row = db_session.get(m.WorkspaceInvitation, __import__("uuid").UUID(late["id"]))
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    late_user = _user(db_session, "late@x.dev")
    assert client.post("/workspaces/invitations/accept",
                       json={"token": late["link"].split("token=", 1)[1]},
                       headers=_as(late_user)).status_code == 410


def test_role_ladder(client, team, test_user):
    ws, people = team
    manager = _as(people["manager"], ws)
    sdr_id, viewer_id = people["sdr"].id, people["viewer"].id
    assert client.patch(f"/workspaces/current/members/{sdr_id}", json={"role": "manager"},
                        headers=manager).status_code == 403
    assert client.patch(f"/workspaces/current/members/{sdr_id}", json={"role": "viewer"},
                        headers=manager).status_code == 200
    assert client.patch(f"/workspaces/current/members/{test_user.id}", json={"role": "viewer"},
                        headers=manager).status_code == 403
    assert client.patch(f"/workspaces/current/members/{sdr_id}",
                        json={"role": "manager"}).status_code == 200      # owner may
    assert client.delete(f"/workspaces/current/members/{viewer_id}",
                         headers=manager).status_code == 204
    assert client.delete(f"/workspaces/current/members/{test_user.id}").status_code == 403
    assert client.delete(f"/workspaces/current/members/{people['manager'].id}",
                         headers=manager).status_code == 204                # leaving


def test_white_label(client, db_session, team, monkeypatch):
    ws, people = team
    assert client.put("/workspaces/current/branding", json={"brand_name": "X"},
                      headers=_as(people["manager"], ws)).status_code == 403
    assert client.put("/workspaces/current/branding",
                      json={"primary_color": "blue"}).status_code == 422
    assert client.put("/workspaces/current/branding",
                      json={"custom_domain": "https://bad"}).status_code == 422

    saved = client.put("/workspaces/current/branding", json={
        "white_label_enabled": True, "brand_name": "Acme Growth", "primary_color": "#0f766e",
        "support_email": "help@acme.dev", "custom_domain": "App.Acme.dev"}).json()
    assert saved["custom_domain"] == "app.acme.dev" and not saved["domain_verified"]
    record = saved["verification_record"]
    assert record["name"] == "_leadpilot-verify.app.acme.dev"

    public = client.get("/branding?host=app.acme.dev").json()
    assert public["brand_name"] == "Vectorae"          # nothing proven yet

    # REQUIREMENT CHANGED (docs/features/branded-domain-routing.md): this
    # block used to add the TXT record alone, assert `verified is True`, and
    # expect the branded page to be served. That was the defect — ownership
    # proves control of a domain, not that anything points at us, so the
    # branded link did not load while the product said it was verified. The
    # TXT alone must now leave it NOT live and NOT served; routing is a
    # second, separate record. Full coverage in
    # tests/test_branded_domain_routing.py.
    monkeypatch.setattr(settings, "white_label_cname_target", "branded.vectorae.app")
    monkeypatch.setattr(workspaces, "_txt_records", lambda name: ["other", record["value"]])
    monkeypatch.setattr(workspaces, "_cname", lambda name: None)
    monkeypatch.setattr(workspaces, "_a_records", lambda name: set())
    owned = client.post("/workspaces/current/domain/verify").json()
    assert owned["verified"] is True            # ownership, as it always meant
    assert owned["live"] is False
    assert owned["status"] == "ownership_only"
    assert client.get("/branding?host=app.acme.dev:443").json()["brand_name"] == "Vectorae"

    monkeypatch.setattr(workspaces, "_cname", lambda name: "branded.vectorae.app")
    assert client.post("/workspaces/current/domain/verify").json()["live"] is True
    public = client.get("/branding?host=app.acme.dev:443").json()
    assert (public["brand_name"], public["primary_color"]) == ("Acme Growth", "#0f766e")
    assert "custom_domain" not in public

    monkeypatch.setattr(settings, "white_label_base_domain", "leadpilot.app")
    assert client.get(f"/branding?host={ws.slug}.leadpilot.app").json()["white_label"] is True
    assert client.get("/branding?host=unknown.leadpilot.app").json()["white_label"] is False

    system_settings.set(db_session, "white_label_allowed", False)
    assert client.put("/workspaces/current/branding",
                      json={"white_label_enabled": True}).status_code == 403


def test_logo_upload_checks_the_bytes(client, tmp_path, monkeypatch, test_user):
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    ok = client.post("/workspaces/current/branding/logo",
                     files={"file": ("logo.png", png, "image/png")})
    assert ok.status_code == 201 and ok.json()["logo_url"].endswith(".png")
    assert list((tmp_path / "branding").iterdir())
    fake = client.post("/workspaces/current/branding/logo",
                       files={"file": ("logo.png", b"<svg onload=alert(1)>", "image/png")})
    assert fake.status_code == 415
    svg = client.post("/workspaces/current/branding/logo",
                      files={"file": ("logo.svg", b"<svg/>", "image/svg+xml")})
    assert svg.status_code == 415


def test_rbac_rules():
    assert rbac.is_personal("/auth/me") and rbac.is_personal("/me/api-keys")
    assert not rbac.is_personal("/meetings") and not rbac.is_personal("/deals")
    rbac.enforce("viewer", "GET", "/deals")
    rbac.enforce("sdr", "POST", "/sequences/x/enroll")
    for role, method, path in (("viewer", "POST", "/deals"), ("sdr", "DELETE", "/deals/1"),
                               ("sdr", "PUT", "/integrations/hubspot/settings"),
                               ("sdr", "POST", "/webhooks/outbound/register")):
        with pytest.raises(Exception) as exc:
            rbac.enforce(role, method, path)
        assert exc.value.status_code == 403


# --------------------------------------------------------------------------
# sequence-permissions: owner/manager always handle sequences; an sdr/viewer
# only once one of them grants it (docs/features/sequence-permissions.md).
# --------------------------------------------------------------------------


def _create_body():
    return {"name": "Outreach", "steps": [{"step_no": 1, "template": "hi", "delay_days": 0}]}


def test_members_always_report_owner_and_manager_as_able_to_handle_sequences(client, team):
    ws, people = team
    rows = {r["email"]: r for r in client.get("/workspaces/current/members").json()}
    assert rows["manager@team.dev"]["can_manage_sequences"] is True
    assert rows["sdr@team.dev"]["can_manage_sequences"] is False
    assert rows["viewer@team.dev"]["can_manage_sequences"] is False


def test_grant_and_revoke_sequence_permission(client, db_session, team):
    ws, people = team
    sdr_id, viewer_id, manager_id = people["sdr"].id, people["viewer"].id, people["manager"].id

    # A manager may grant an sdr or a viewer.
    manager = _as(people["manager"], ws)
    granted = client.patch(f"/workspaces/current/members/{sdr_id}",
                           json={"can_manage_sequences": True}, headers=manager)
    assert granted.status_code == 200
    rows = {r["user_id"]: r for r in granted.json()}
    assert rows[str(sdr_id)]["can_manage_sequences"] is True
    assert rows[str(sdr_id)]["role"] == "sdr"            # role untouched

    # Revoking goes through the same route.
    revoked = client.patch(f"/workspaces/current/members/{sdr_id}",
                           json={"can_manage_sequences": False}, headers=manager)
    rows = {r["user_id"]: r for r in revoked.json()}
    assert rows[str(sdr_id)]["can_manage_sequences"] is False

    # An sdr or viewer may not grant anyone -- not even themselves.
    sdr = _as(people["sdr"], ws)
    assert client.patch(f"/workspaces/current/members/{viewer_id}",
                        json={"can_manage_sequences": True}, headers=sdr).status_code == 403

    # Granting it to an owner or a manager is refused: there is nothing to
    # grant, and the column is never consulted for them. A manager cannot
    # manage another manager at all (403, by the same rule as a role
    # change), so this needs the owner.
    not_applicable = client.patch(f"/workspaces/current/members/{manager_id}",
                                  json={"can_manage_sequences": True})
    assert not_applicable.status_code == 409
    assert not_applicable.json()["detail"]["error"] == "sequence_permission_not_applicable"

    # Sending neither field is a 422.
    assert client.patch(f"/workspaces/current/members/{sdr_id}", json={},
                        headers=manager).status_code == 422

    # The owner may grant too, and it reaches a viewer.
    granted_viewer = client.patch(f"/workspaces/current/members/{viewer_id}",
                                  json={"can_manage_sequences": True})
    rows = {r["user_id"]: r for r in granted_viewer.json()}
    assert rows[str(viewer_id)]["can_manage_sequences"] is True


def test_ungranted_sdr_and_viewer_cannot_handle_sequences(client, db_session, team,
                                                           verified_strategy):
    ws, people = team
    sdr, viewer = _as(people["sdr"], ws), _as(people["viewer"], ws)

    created = client.post(f"/strategies/{verified_strategy.id}/sequences",
                          json=_create_body(), headers=sdr)
    assert created.status_code == 403
    assert created.json()["detail"]["error"] == "sequence_permission_required"

    # A viewer is already blocked by the coarse rbac gate before the route's
    # own check ever runs -- still 403, for a different reason.
    assert client.post(f"/strategies/{verified_strategy.id}/sequences",
                       json=_create_body(), headers=viewer).status_code == 403

    seq = _launchable(db_session, verified_strategy)
    assert client.patch(f"/sequences/{seq.id}",
                        json={"auto_enroll": False}, headers=sdr).status_code == 403
    assert client.post(f"/sequences/{seq.id}/steps",
                       json={"steps": [{"template": "more", "delay_days": 1}]},
                       headers=sdr).status_code == 403
    assert client.patch(f"/sequences/{seq.id}/steps/1",
                        json={"template": "edited"}, headers=sdr).status_code == 403
    assert client.post(f"/sequences/{seq.id}/steps/1/followup-settings",
                       json={"enabled": True}, headers=sdr).status_code == 403
    assert client.delete(f"/sequences/{seq.id}", headers=sdr).status_code == 403
    # Nothing above actually changed the sequence.
    db_session.refresh(seq)
    assert seq.name == "Launch me"


def test_granted_sdr_and_viewer_can_handle_sequences(client, db_session, team,
                                                      verified_strategy):
    ws, people = team
    sdr_id, viewer_id = people["sdr"].id, people["viewer"].id
    client.patch(f"/workspaces/current/members/{sdr_id}", json={"can_manage_sequences": True})
    client.patch(f"/workspaces/current/members/{viewer_id}",
                json={"can_manage_sequences": True})
    sdr, viewer = _as(people["sdr"], ws), _as(people["viewer"], ws)

    created = client.post(f"/strategies/{verified_strategy.id}/sequences",
                          json=_create_body(), headers=sdr)
    assert created.status_code == 201
    seq_id = created.json()["id"]

    # A granted viewer can too, despite being read-only everywhere else.
    appended = client.post(f"/sequences/{seq_id}/steps",
                           json={"steps": [{"template": "more", "delay_days": 1}]},
                           headers=viewer)
    assert appended.status_code == 201

    # {"auto_enroll": False} on a sequence with it already off is a no-op
    # (sequence-editing added name/booking_url to SequencePatch, but this
    # call still proves the permission check let the granted sdr through --
    # 403 would stop here).
    patched = client.patch(f"/sequences/{seq_id}", json={"auto_enroll": False}, headers=sdr)
    assert patched.status_code == 200

    deleted = client.delete(f"/sequences/{seq_id}", headers=sdr)
    assert deleted.status_code == 204


def test_granted_sdr_launches_without_waiting_for_a_manager(client, db_session, team,
                                                             verified_strategy, verified_leads,
                                                             gmail_account, fake_claude,
                                                             queued_jobs):
    """An ungranted sdr's launch is held for approval (test_sdr_launch_waits_
    for_a_manager above); the same launch from a GRANTED sdr goes straight
    through, on the same footing as a manager."""
    ws, people = team
    client.patch(f"/workspaces/current/members/{people['sdr'].id}",
                json={"can_manage_sequences": True})
    seq = _launchable(db_session, verified_strategy)
    launched = client.post(f"/sequences/{seq.id}/enroll", json={},
                           headers=_as(people["sdr"], ws))
    assert launched.status_code == 202 and launched.json() == {"enrolled": 3}
    db_session.refresh(seq)
    assert seq.status is m.SequenceStatus.ACTIVE


# --------------------------------------------------------------------------
# sequence-editing: PATCH name/booking_url (GAP-OUT-14) and GET
# /workspaces/current's can_manage_sequences, gated by the same permission.
# --------------------------------------------------------------------------

def test_owner_can_rename_and_change_booking_url_at_any_status(client, db_session,
                                                                 email_sequence):
    assert email_sequence.status is m.SequenceStatus.ACTIVE   # launched, not just draft
    resp = client.patch(f"/sequences/{email_sequence.id}",
                        json={"name": "Renamed", "booking_url": "https://cal.com/me/intro"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Renamed"
    assert body["booking_url"] == "https://cal.com/me/intro"
    db_session.refresh(email_sequence)
    assert email_sequence.name == "Renamed"
    assert email_sequence.booking_url == "https://cal.com/me/intro"


def test_booking_url_rejects_a_non_web_address(client, email_sequence):
    assert client.patch(f"/sequences/{email_sequence.id}",
                        json={"booking_url": "not a url"}).status_code == 422


def test_blank_booking_url_clears_it(client, db_session, email_sequence):
    resp = client.patch(f"/sequences/{email_sequence.id}", json={"booking_url": ""})
    assert resp.status_code == 200 and resp.json()["booking_url"] is None
    db_session.refresh(email_sequence)
    assert email_sequence.booking_url is None


def test_a_field_left_out_of_the_patch_is_left_alone(client, db_session, email_sequence):
    before_url = email_sequence.booking_url
    resp = client.patch(f"/sequences/{email_sequence.id}", json={"name": "Only the name"})
    assert resp.status_code == 200 and resp.json()["booking_url"] == before_url
    db_session.refresh(email_sequence)
    assert email_sequence.name == "Only the name"
    assert email_sequence.booking_url == before_url


def test_ungranted_sdr_cannot_rename_a_sequence(client, team, email_sequence):
    ws, people = team
    resp = client.patch(f"/sequences/{email_sequence.id}", json={"name": "Hacked"},
                        headers=_as(people["sdr"], ws))
    assert resp.status_code == 403
    assert resp.json()["detail"]["error"] == "sequence_permission_required"


def test_granted_sdr_can_rename_a_sequence(client, db_session, team, email_sequence):
    ws, people = team
    client.patch(f"/workspaces/current/members/{people['sdr'].id}",
                json={"can_manage_sequences": True})
    resp = client.patch(f"/sequences/{email_sequence.id}", json={"name": "SDR renamed it"},
                        headers=_as(people["sdr"], ws))
    assert resp.status_code == 200 and resp.json()["name"] == "SDR renamed it"


def test_current_workspace_reports_can_manage_sequences(client, team):
    ws, people = team
    assert client.get("/workspaces/current").json()["can_manage_sequences"] is True
    sdr_headers = _as(people["sdr"], ws)
    assert client.get("/workspaces/current",
                      headers=sdr_headers).json()["can_manage_sequences"] is False
    client.patch(f"/workspaces/current/members/{people['sdr'].id}",
                json={"can_manage_sequences": True})
    assert client.get("/workspaces/current",
                      headers=sdr_headers).json()["can_manage_sequences"] is True
