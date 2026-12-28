"""Links in an email on the sender's own domain (app/services/link_domains.py)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.config import settings
from app.db import models as m
from app.services import link_domains as svc
from app.services import message_personalization, open_tracking, sender_auth
from app.services import sequence_engine as engine
from app.services import unsubscribe_gate as gate
from app.services.smtp_channel import SmtpChannel
from app.workers import outreach_tasks
from tests.conftest import NOW, auth_headers
from tests.test_sender_account_priority import _enroll, _smtp
from tests.test_unsubscribe_gate import YES, Live, Smtp, _at, _parsed, _send

API = "https://api.vectorae-test.example"
API_HOST = "api.vectorae-test.example"
DOMAIN = "sender.example.com"
HOST = f"links.{DOMAIN}"


@pytest.fixture(autouse=True)
def _https_deployment(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", API)
    monkeypatch.setattr(settings, "link_base_url", None)
    monkeypatch.setattr(gate, "DOWN_FOR_SECONDS", 0.0)


class Dns:
    """The TXT records of the world; `None` for a name means the lookup failed."""

    def __init__(self):
        self.records: dict[str, list[str] | None] = {}

    def __call__(self, name):
        return self.records.get(name, [])

    def publish(self, user_id, domain=DOMAIN):
        name, value = svc.txt_record(user_id, domain)
        self.records[name] = [*(self.records.get(name) or []), value]

    def withdraw(self, user_id, domain=DOMAIN):
        name, value = svc.txt_record(user_id, domain)
        self.records[name].remove(value)


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    dns = Dns()
    monkeypatch.setattr(sender_auth, "doh_txt", dns)
    return dns


@pytest.fixture()
def owner(dns, test_user):
    """The signed-in account has shown that the domain is its own."""
    dns.publish(test_user.id)


@pytest.fixture()
def mailbox(db_session, verified_strategy):
    return _smtp(db_session, verified_strategy, domain=DOMAIN)


@pytest.fixture()
def stranger(db_session):
    """Another account, with a mailbox on the same domain."""
    from app.core.crypto import encrypt

    user = m.User(email="stranger@leadpilot.dev", email_verified=True)
    db_session.add(user)
    db_session.flush()
    db_session.add(m.CustomSmtpAccount(
        user_id=user.id, email_address=f"kim@{DOMAIN}", smtp_port=587, smtp_host="smtp.x.test",
        smtp_username="kim", smtp_password_ciphertext=encrypt("not-a-real-password"),
        daily_limit=25, is_active=True))
    db_session.commit()
    return user


def _row(db, user_id, *, host=HOST, domain=DOMAIN, verified=True):
    row = m.LinkDomain(user_id=user_id, sending_domain=domain, link_host=host,
                       verified_at=datetime.now(timezone.utc) if verified else None)
    db.add(row)
    db.commit()
    return row


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------


class TestNames:
    @pytest.mark.parametrize("raw, host", [
        ("Links.Example.COM", "links.example.com"), (" links.example.com. ", "links.example.com"),
        ("links.münchen.example", "links.xn--mnchen-3ya.example")])
    def test_a_host_name_is_normalised(self, raw, host):
        assert svc.normalise_domain(raw) == host

    @pytest.mark.parametrize("raw", [
        "", "localhost", "https://links.example.com", "links.example.com/x", "a@example.com",
        "links.example.com:8443", "10.0.0.1", "::1", "[::1]", "127.1", "-a.example.com",
        "a..example.com", "a_b.example.com", "links.example.com\nx.example.com",
        "*.example.com", "x" * 64 + ".example.com"])
    def test_anything_else_is_refused(self, raw):
        with pytest.raises(svc.LinkDomainError) as exc:
            svc.normalise_domain(raw)
        assert (exc.value.status, exc.value.detail["error"]) == (422, "link_domain_invalid")

    @pytest.mark.parametrize("name, shared", [
        ("com", True), ("co.uk", True), ("com.au", True), ("onrender.com", True),
        ("example.com", False), ("example.co.uk", False), ("co.example", False)])
    def test_names_a_registry_or_a_host_shares_out(self, name, shared):
        assert svc.is_public_suffix(name) is shared


# --------------------------------------------------------------------------
# The routes
# --------------------------------------------------------------------------


@pytest.mark.usefixtures("owner")
class TestRoutes:
    def _put(self, client, link_host=HOST, sending_domain=DOMAIN):
        return client.put("/link-domains", json={"sending_domain": sending_domain,
                                                 "link_host": link_host})

    def test_a_domain_with_nothing_set_up_is_listed_as_a_mismatch(self, client, mailbox):
        body = client.get("/link-domains").json()
        assert body == {"cname_target": API_HOST, "items": [{
            "id": None, "sending_domain": DOMAIN, "link_host": None, "status": "not_set",
            "links_use": API_HOST, "mismatch": True, "mailboxes": 1, "verified_at": None,
            "last_checked_at": None, "last_error": None, "proof_needed": False,
            "txt_name": f"_vectorae.{DOMAIN}", "txt_value": svc.txt_record(
                mailbox.user_id, DOMAIN)[1]}]}

    def test_set_verify_and_delete(self, client, mailbox, monkeypatch):
        live = Live(monkeypatch)
        saved = self._put(client, f" LINKS.{DOMAIN.upper()}. ")
        assert saved.status_code == 200
        saved = saved.json()
        assert (saved["link_host"], saved["status"], saved["links_use"], saved["mismatch"]) == (
            HOST, "pending", API_HOST, True)
        assert live.urls == []                            # saving asks nobody

        done = client.post(f"/link-domains/{saved['id']}/verify").json()
        assert (done["status"], done["links_use"], done["mismatch"]) == ("verified", HOST, False)
        assert done["verified_at"] and done["last_error"] is None
        assert live.urls[0].startswith(f"https://{HOST}/unsubscribe-check/")

        assert client.delete(f"/link-domains/{saved['id']}").status_code == 204
        assert client.get("/link-domains").json()["items"][0]["status"] == "not_set"

    def test_the_check_is_made_as_for_a_host_a_user_typed(self, client, mailbox, monkeypatch):
        """R-L7: private addresses refused, https only."""
        asked = []
        monkeypatch.setattr(gate, "http_get",
                            lambda url, *, public_only: asked.append(public_only) or YES)
        saved = self._put(client).json()
        client.post(f"/link-domains/{saved['id']}/verify")
        assert asked == [True]

    @pytest.mark.parametrize("answer", [
        (302, b""), (404, b""), (200, b"<html>parked</html>"), httpx.ConnectError("tls")])
    def test_a_failed_check_is_an_answer_with_the_reason(self, client, mailbox, monkeypatch,
                                                         answer):
        Live(monkeypatch, answer)
        saved = self._put(client).json()
        done = client.post(f"/link-domains/{saved['id']}/verify")
        assert done.status_code == 200
        done = done.json()
        assert (done["status"], done["verified_at"], done["links_use"]) == (
            "failed", None, API_HOST)
        assert HOST in done["last_error"] and done["last_checked_at"]

    def test_a_check_that_fails_later_takes_the_host_out_of_use(self, client, mailbox,
                                                                monkeypatch):
        live = Live(monkeypatch)
        saved = self._put(client).json()
        client.post(f"/link-domains/{saved['id']}/verify")
        live.answers = [(404, b"")]
        assert client.post(f"/link-domains/{saved['id']}/verify").json()["status"] == "failed"

    def test_another_host_has_to_be_verified_again_and_the_same_one_does_not(
            self, client, mailbox):
        saved = self._put(client).json()
        client.post(f"/link-domains/{saved['id']}/verify")
        assert self._put(client).json()["status"] == "verified"
        moved = self._put(client, f"go.{DOMAIN}").json()
        assert (moved["id"], moved["status"], moved["verified_at"]) == (
            saved["id"], "pending", None)

    @pytest.mark.parametrize("sending_domain, link_host", [
        (DOMAIN, DOMAIN),                                   # the domain itself
        (DOMAIN, "links.elsewhere.example.com"),
        (DOMAIN, f"links-{DOMAIN}"),                        # ends with it, is not inside it
        (DOMAIN, f"{DOMAIN}.evil.example.com"),
        (DOMAIN, "10.0.0.1"),
        (DOMAIN, f"https://{HOST}"),
        ("example.com", HOST),                              # a parent of the mailbox's domain
        ("nobody.example.com", "links.nobody.example.com"),  # no mailbox there
        ("com", "links.com"),
        ("co.uk", "links.co.uk"),
        ("gmail.com", "links.gmail.com"),
    ])
    def test_a_pair_that_is_not_the_senders_own_is_refused(self, client, db_session, mailbox,
                                                           sending_domain, link_host):
        response = self._put(client, link_host, sending_domain)
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == "link_domain_invalid"
        assert db_session.query(m.LinkDomain).count() == 0

    def test_a_field_we_do_not_know_is_refused(self, client, mailbox):
        assert client.put("/link-domains", json={
            "sending_domain": DOMAIN, "link_host": HOST, "verified_at": "2026-01-01"}
        ).status_code == 422

    def test_a_removed_mailbox_gives_no_domain(self, client, db_session, mailbox):
        mailbox.removed_at = NOW
        db_session.commit()
        assert self._put(client).status_code == 422
        assert client.get("/link-domains").json()["items"] == []

    def test_verify_is_rate_limited(self, client, mailbox, monkeypatch, fake_redis):
        monkeypatch.setattr(settings, "RATE_LIMIT_CRM_WRITE", 2)
        saved = self._put(client).json()
        codes = [client.post(f"/link-domains/{saved['id']}/verify").status_code
                 for _ in range(3)]
        assert codes == [200, 200, 429]

    def test_every_route_needs_a_sign_in(self, anon_client):
        some = uuid.uuid4()
        assert {anon_client.get("/link-domains").status_code,
                anon_client.put("/link-domains", json={}).status_code,
                anon_client.post(f"/link-domains/{some}/verify").status_code,
                anon_client.delete(f"/link-domains/{some}").status_code} == {401}


class TestTenantIsolation:
    def test_another_accounts_row_is_404_and_is_not_listed(self, client, db_session, mailbox,
                                                           stranger):
        theirs = _row(db_session, stranger.id)
        verified_at = theirs.verified_at
        for response in (client.post(f"/link-domains/{theirs.id}/verify"),
                         client.delete(f"/link-domains/{theirs.id}")):
            assert response.status_code == 404
            assert response.json()["detail"]["error"] == "link_domain_not_found"
        db_session.refresh(theirs)
        assert theirs.verified_at.replace(tzinfo=None) == verified_at.replace(tzinfo=None)
        items = client.get("/link-domains").json()["items"]
        assert [i["id"] for i in items] == [None]

    def test_another_accounts_verified_host_is_never_used_for_our_mail(
            self, db_session, mailbox, stranger, test_user):
        _row(db_session, stranger.id)
        assert svc.verified_for_sender(db_session, test_user.id, mailbox.email_address) is None
        assert svc.link_hosts(db_session, test_user.id) == set()

    def test_the_stranger_sees_only_their_own(self, client, db_session, stranger, test_user,
                                              mailbox):
        _row(db_session, test_user.id)
        body = client.get("/link-domains", headers=auth_headers(stranger)).json()
        assert [i["status"] for i in body["items"]] == ["not_set"]


class TestProofOfTheDomain:
    """Review finding 5: a mailbox is whatever somebody typed into a form, so an
    account could verify the link host of a domain that is not its own -- the
    host answers for everybody -- and keep the real owner out for ever."""

    def _saved(self, client, headers=None):
        saved = client.put("/link-domains", headers=headers, json={
            "sending_domain": DOMAIN, "link_host": HOST})
        assert saved.status_code == 200, saved.text
        return saved.json()

    def _verify(self, client, headers=None):
        row = self._saved(client, headers)
        done = client.post(f"/link-domains/{row['id']}/verify", headers=headers)
        assert done.status_code == 200, done.text
        return done.json()

    def _refused(self, item):
        assert (item["status"], item["verified_at"], item["proof_needed"]) == (
            "failed", None, True)
        assert "TXT record" in item["last_error"] and len(item["last_error"]) <= 200

    def test_a_typed_mailbox_proves_nothing(self, client, mailbox, monkeypatch):
        """Its server is the user's own choice, and so is what it accepts."""
        monkeypatch.setattr(SmtpChannel, "health_check", lambda self: True)
        live = Live(monkeypatch)
        self._refused(self._verify(client))
        assert live.urls == []                  # nobody is asked before the proof

    @pytest.mark.parametrize("host, username, logs_in, proven", [
        (f"mail.{DOMAIN}", None, True, True),           # the domain's own server
        ("smtp.gmail.com", None, True, True),           # hosted there: they checked it
        ("smtp.office365.com", None, True, True),
        ("smtp.gmail.com", None, False, False),         # the login was refused
        ("smtp.gmail.com", "mallory@attacker.example", True, False),
        (f"mail.{DOMAIN}.attacker.example", None, True, False),
        ("attacker.example", None, True, False),
    ])
    def test_a_login_counts_where_the_server_can_speak_for_the_domain(
            self, client, db_session, mailbox, monkeypatch, host, username, logs_in, proven):
        mailbox.smtp_host = host
        mailbox.smtp_username = username or mailbox.email_address
        db_session.commit()
        monkeypatch.setattr(SmtpChannel, "health_check", lambda self: logs_in)
        done = self._verify(client)
        assert (done["status"] == "verified") is proven
        if not proven:
            self._refused(done)

    def test_a_connected_google_mailbox_counts(self, client, db_session, gmail_account,
                                               mailbox):
        gmail_account.email_address = f"dana@{DOMAIN}"
        db_session.commit()
        assert self._verify(client)["status"] == "verified"

    @pytest.mark.parametrize("sign_in, proven", [
        (f"dana@{DOMAIN}", True),
        # A tenant's administrator can set `mail` to any address at all; the
        # sign-in name must be on a domain that tenant has shown to be its own.
        ("dana@attacker.onmicrosoft.com", False), (None, False)])
    def test_a_microsoft_mailbox_counts_by_its_sign_in_name(
            self, client, db_session, microsoft365_account, mailbox, monkeypatch, sign_in,
            proven):
        from app.integrations import microsoft365

        microsoft365_account.email_address = f"dana@{DOMAIN}"
        db_session.commit()
        monkeypatch.setattr(microsoft365, "get_valid_access_token", lambda *a, **k: "at")
        monkeypatch.setattr(microsoft365.Microsoft365OAuth, "fetch_sign_in_name",
                            lambda self, token: sign_in)
        assert (self._verify(client)["status"] == "verified") is proven

    def test_the_record_is_the_accounts_own(self, client, dns, mailbox, stranger, test_user):
        dns.publish(stranger.id)
        self._refused(self._verify(client))
        dns.publish(test_user.id)
        done = self._verify(client)
        assert (done["status"], done["proof_needed"]) == ("verified", False)

    def test_a_lookup_that_failed_says_so_and_asks_for_no_new_record(self, client, dns,
                                                                     mailbox):
        dns.records[f"_vectorae.{DOMAIN}"] = None
        done = self._verify(client)
        assert done["status"] == "failed" and "could not be read" in done["last_error"]

    def test_the_real_owner_takes_the_host_back(self, client, db_session, dns, mailbox,
                                                stranger, test_user):
        theirs = _row(db_session, stranger.id)          # squatted, and verified
        dns.publish(test_user.id)
        assert self._verify(client)["status"] == "verified"
        db_session.refresh(theirs)
        assert theirs.verified_at is None and "another account" in theirs.last_error
        body = client.get("/link-domains", headers=auth_headers(stranger)).json()
        assert body["items"][0]["proof_needed"] is True

    def test_a_mailbox_is_not_enough_to_take_a_host_from_somebody(
            self, client, db_session, gmail_account, mailbox, stranger):
        """An employee has a mailbox on the domain and does not run it."""
        theirs = _row(db_session, stranger.id)
        gmail_account.email_address = f"dana@{DOMAIN}"
        db_session.commit()
        self._refused(self._verify(client))
        db_session.refresh(theirs)
        assert theirs.verified_at is not None

    def test_nor_from_somebody_whose_record_still_stands(self, client, db_session, dns,
                                                         mailbox, stranger, test_user):
        theirs = _row(db_session, stranger.id)
        dns.publish(stranger.id)
        dns.publish(test_user.id)
        done = self._verify(client)
        assert done["status"] == "failed" and "another account" in done["last_error"]
        db_session.refresh(theirs)
        assert theirs.verified_at is not None
        # The domain changed hands: only one record is left.
        dns.withdraw(stranger.id)
        assert self._verify(client)["status"] == "verified"


@pytest.mark.usefixtures("owner")
def test_an_answer_about_an_old_host_is_not_stored(db_session, mailbox, test_user, monkeypatch):
    """The user changes the host while the check is still running."""
    row = _row(db_session, test_user.id, verified=False)

    def answer(url, *, public_only):
        svc.save(db_session, test_user.id, sending_domain=DOMAIN, link_host=f"go.{DOMAIN}")
        return YES

    monkeypatch.setattr(gate, "http_get", answer)
    assert svc.verify(db_session, test_user.id, row.id).verified_at is None


# --------------------------------------------------------------------------
# Which host an email's links are on
# --------------------------------------------------------------------------


@pytest.mark.parametrize("address, used", [
    (f"dana@{DOMAIN}", True), (f"Dana@{DOMAIN.upper()}", True),
    (f"dana@mail.{DOMAIN}", False), ("dana@example.com", False),
    (f"dana@x{DOMAIN}", False), (None, False), ("not-an-address", False)])
def test_a_row_applies_to_exactly_its_own_domain(db_session, test_user, address, used):
    _row(db_session, test_user.id)
    assert (svc.verified_for_sender(db_session, test_user.id, address) is not None) is used


class TestTheEmail:
    @pytest.fixture()
    def smtp(self, monkeypatch):
        return Smtp(monkeypatch)

    @pytest.fixture()
    def queued(self, db_session, fake_claude, mailbox, email_sequence, verified_leads, smtp):
        return _enroll(db_session, email_sequence)[0]

    def test_the_text_and_the_header_use_the_verified_host(self, db_session, queued, smtp,
                                                           test_user, monkeypatch):
        _row(db_session, test_user.id)
        live = Live(monkeypatch)
        assert _send(db_session, queued) == "sent"
        sent = _parsed(smtp.wire[0])
        url = sent["List-Unsubscribe"].strip("<>")
        assert url.startswith(f"https://{HOST}/unsubscribe/")
        assert url in sent.get_content() and API_HOST not in sent.get_content()
        assert live.urls == [url.replace("/unsubscribe/", "/unsubscribe-check/")]

    @pytest.mark.parametrize("change", [{"verified": False}, {"domain": "other.example.com",
                                                             "host": "links.other.example.com"}])
    def test_otherwise_they_stay_on_the_deployments_host(self, db_session, queued, smtp,
                                                         test_user, change):
        _row(db_session, test_user.id, **change)
        assert _send(db_session, queued) == "sent"
        assert _parsed(smtp.wire[0])["List-Unsubscribe"].startswith(f"<{API}/unsubscribe/")

    @pytest.fixture()
    def broken(self, monkeypatch):
        """The customer's host answers 404 and our own page works."""
        state = {"broken": True}
        monkeypatch.setattr(gate, "http_get", lambda url, *, public_only: (
            (404, b"") if HOST in url and state["broken"] else YES))
        monkeypatch.setattr(svc, "FAILURE_SPACING", timedelta(0))
        return state

    def _sent_link(self, smtp):
        return _parsed(smtp.wire[-1])["List-Unsubscribe"]

    def test_one_bad_answer_holds_the_email_and_keeps_the_host(
            self, db_session, queued, smtp, test_user, broken):
        """Changed requirement (review finding 10): one bad answer used to
        un-verify the host, and nothing ever looked at it again."""
        row = _row(db_session, test_user.id)
        assert _send(db_session, queued) == gate.HELD
        db_session.refresh(row)
        assert row.verified_at is not None and row.failed_checks == 1
        assert HOST in row.last_error and smtp.wire == []
        broken["broken"] = False
        assert _send(db_session, queued, now=_at(queued.scheduled_at)) == "sent"
        assert self._sent_link(smtp).startswith(f"<https://{HOST}/unsubscribe/")
        db_session.refresh(row)
        assert (row.failed_checks, row.last_error) == (0, None)

    def test_a_host_that_keeps_failing_is_left_out_and_comes_back_by_itself(
            self, client, db_session, queued, smtp, test_user, broken, email_sequence):
        row = _row(db_session, test_user.id)
        for _ in range(svc.FAILURES_BEFORE_FALLBACK):
            assert _send(db_session, queued, now=_at(queued.scheduled_at)) == gate.HELD
        assert _send(db_session, queued, now=_at(queued.scheduled_at)) == "sent"
        assert self._sent_link(smtp).startswith(f"<{API}/unsubscribe/")
        item, = client.get("/link-domains").json()["items"]
        assert (item["status"], item["links_use"], item["mismatch"]) == ("failed", API_HOST, True)

        assert svc.recheck_failing(db_session) == {"checked": 1, "working": 0}
        assert svc.verified_for_sender(db_session, test_user.id, f"a@{DOMAIN}") is None
        broken["broken"] = False
        assert svc.recheck_failing(db_session) == {"checked": 1, "working": 1}
        db_session.refresh(row)
        assert (row.failed_checks, row.last_error) == (0, None)
        assert svc.verified_for_sender(db_session, test_user.id, f"a@{DOMAIN}") is not None
        assert svc.recheck_failing(db_session) == {"checked": 0, "working": 0}

    def test_one_burst_of_emails_is_one_failure(self, db_session, queued, smtp, test_user,
                                                broken, monkeypatch):
        monkeypatch.setattr(svc, "FAILURE_SPACING", timedelta(minutes=5))
        row = _row(db_session, test_user.id)
        for message in db_session.query(m.Message).filter_by(step_no=1).all():
            assert _send(db_session, message) == gate.HELD
        db_session.refresh(row)
        assert row.failed_checks == 1

    def test_a_host_never_verified_is_not_rechecked(self, db_session, test_user, broken):
        _row(db_session, test_user.id, verified=False)
        assert svc.recheck_failing(db_session) == {"checked": 0, "working": 0}

    def test_the_existing_health_sweep_rechecks_them(self, db_session, monkeypatch):
        """No new beat entry; and neither half can stop the other."""
        from app.services import mailbox_health
        from app.workers import deliverability_tasks as tasks

        monkeypatch.setattr(tasks, "SessionLocal", lambda: db_session)
        monkeypatch.setattr(db_session, "close", lambda: None)
        monkeypatch.setattr(mailbox_health, "refresh_all", lambda session: {"mailboxes": 2})
        monkeypatch.setattr(svc, "recheck_failing",
                            lambda session: {"checked": 1, "working": 1})
        assert tasks.refresh_mailbox_health() == {
            "mailboxes": 2, "link_domains": {"checked": 1, "working": 1}}
        monkeypatch.setattr(svc, "recheck_failing",
                            lambda session: (_ for _ in ()).throw(RuntimeError("x")))
        assert tasks.refresh_mailbox_health() == {"mailboxes": 2, "link_domains": None}

    def test_an_outage_of_our_own_api_does_not_unverify_anybody(self, db_session, queued,
                                                                test_user, monkeypatch):
        row = _row(db_session, test_user.id)
        Live(monkeypatch, (503, b""))
        assert _send(db_session, queued) == gate.HELD
        db_session.refresh(row)
        assert row.verified_at is not None and row.last_error is None

    def test_one_emails_host_never_reaches_the_next(self, db_session, queued, test_user, smtp):
        _row(db_session, test_user.id)
        assert _send(db_session, queued) == "sent"
        assert svc.active() is None
        lead = m.Lead(id=uuid.uuid4(), email="other@example.com")
        assert f"{API}/unsubscribe/" in engine.build_compliant_email(lead, "s", "b")[1]

    def test_nor_when_the_send_raises(self, db_session, queued, test_user, monkeypatch):
        _row(db_session, test_user.id)
        monkeypatch.setattr(outreach_tasks, "_hold_unsubscribe_check",
                            lambda *a: (_ for _ in ()).throw(KeyError("boom")))
        Live(monkeypatch, (503, b""))
        with pytest.raises(KeyError):
            _send(db_session, queued)
        assert svc.active() is None


class TestEveryRecipientLink:
    @pytest.fixture()
    def branded(self):
        lead = m.Lead(id=uuid.uuid4(), email="dana@example.com")
        context = svc.LinkContext(base=f"https://{HOST}", token="tok", lead_id=lead.id,
                                  address="dana@example.com")
        with svc.using(context):
            yield lead

    def test_the_pixel_and_click_links_move_too(self, branded):
        assert open_tracking.pixel_url(uuid.uuid4()).startswith(f"https://{HOST}/t/o/")
        assert open_tracking.click_url(uuid.uuid4(), "https://example.com").startswith(
            f"https://{HOST}/t/c/")

    def test_the_checked_token_is_only_for_its_own_lead_and_address(self, branded):
        assert "/unsubscribe/tok" in engine.build_compliant_email(branded, "s", "b")[1]
        branded.email = "new@example.com"
        assert "/unsubscribe/tok" not in engine.build_compliant_email(branded, "s", "b")[1]

    def test_oauth_redirects_stay_where_they_are_registered(
            self, branded):
        """GAP-DELIV-02: a provider compares them byte for byte."""
        from app.api.crm_integrations import redirect_uri
        from app.integrations.microsoft365 import Microsoft365OAuth

        assert redirect_uri("hubspot").startswith(f"{API}/")
        assert Microsoft365OAuth._redirect_uri().startswith(f"{API}/")


def test_the_link_cleaner_keeps_a_link_on_the_senders_verified_host(db_session, test_user,
                                                                   verified_strategy):
    row = _row(db_session, test_user.id, verified=False)
    assert HOST not in message_personalization._own_domains(db_session, verified_strategy)
    row.verified_at = NOW
    db_session.commit()
    assert HOST in message_personalization._own_domains(db_session, verified_strategy)
