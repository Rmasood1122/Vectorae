"""Website problems read from an ALREADY-fetched page, and solved / not solved
(docs/features/run-pipeline-v2-website-problems.md, phase P5).

What is pinned here:
  * every check answers found / not_found / cannot_tell from page data alone;
  * a later reading marks a problem fixed and keeps its first-sighting date;
  * `cannot_tell` and a failed reading never fix and never record anything;
  * the module has no import through which it could reach a site.

Offline: SQLite, no network, synthetic names and `example.com` only (R-S5).
"""

from __future__ import annotations

import ast
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import auth as auth_svc
from app.services import lead_evidence as le
from app.services import lead_website
from app.services import website_problems as wp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIRST = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)
SECOND = FIRST + timedelta(days=30)
THIRD = SECOND + timedelta(days=30)
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)

GOOD_TEXT = ("Sample Heating and Air serves Springfield homes and small businesses. "
             "Furnace repair, heat pump installation and seasonal tune-ups by licensed "
             "technicians. Call us on 555 010 0199 or request a free estimate today. "
             "Copyright 2026 Sample Heating and Air. All rights reserved.")


def _record(when=FIRST, **facts) -> dict:
    """A stored website record in the reader's own shape."""
    record = {
        "status": "ok", "reason": "", "fetched_at": when.replace(microsecond=0).isoformat(),
        "reader_version": 1, "robots": "allowed", "pages": ["/"], "skipped": [],
        "title": "Sample Heating and Air", "description": "Heating and cooling in Springfield.",
        "text_excerpt": GOOD_TEXT, "social_links": [], "tel_links": ["+15550100199"],
        "local_business": {}, "phones_cleared_for_calling": False,
    }
    record.update(facts)
    return record


def _outcomes(page) -> dict:
    return {f.kind: f.outcome for f in wp.detect(page, now=NOW)}


def _one(page, kind) -> wp.Finding:
    return next(f for f in wp.detect(page, now=NOW) if f.kind == kind)


def _stored(moment: datetime) -> datetime:
    return moment.replace(tzinfo=None)      # SQLite gives UTC back naive


# --------------------------------------------------------------------------
# The legal line: nothing here can reach a site
# --------------------------------------------------------------------------

FORBIDDEN = ("httpx", "requests", "socket", "urllib.request", "urllib3", "aiohttp",
             "http.client", "app.services.safe_fetch", "app.integrations.plumbing",
             "app.services.lead_website", "subprocess")
FORBIDDEN_NAMES = ("safe_fetch", "plumbing", "lead_website", "request")


def _imports(path: str) -> set[str]:
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
            found.update(alias.name for alias in node.names)
    return found


def test_the_module_imports_nothing_that_can_make_a_request():
    """Probing a site is unauthorised access. The module reads page data it is
    handed; an import of any client, a socket or our own fetcher fails here."""
    imports = _imports(os.path.join(ROOT, "app", "services", "website_problems.py"))
    for name in imports:
        assert not any(name == bad or name.startswith(bad + ".") for bad in FORBIDDEN), name
        assert name.rsplit(".", 1)[-1] not in FORBIDDEN_NAMES, name


def test_the_import_scan_itself_catches_a_client(tmp_path):
    """The scan above is only worth something if it fires."""
    for line in ("import httpx", "from app.services import safe_fetch",
                 "from urllib import request", "from app.integrations.plumbing import call"):
        path = tmp_path / "probe.py"
        path.write_text(line + "\n", encoding="utf-8")
        names = _imports(str(path))
        assert any(name == bad or name.startswith(bad + ".") for name in names
                   for bad in FORBIDDEN) or any(
            name.rsplit(".", 1)[-1] in FORBIDDEN_NAMES for name in names), line


def test_the_record_shape_constants_match_the_reader():
    """They are duplicated so this module need not import the reader (which
    imports the fetcher); a drift would make every lead read as not read."""
    assert wp.RECORD_KEY == lead_website.KEY
    assert wp.RECORD_OK == lead_website.OK
    assert wp.EXCERPT_CAP == lead_website.TEXT_EXCERPT_CHARS
    assert wp.SOURCE_PREFIX == le.SOURCE_WEBSITE + ":"


def test_no_kind_or_source_exceeds_its_column():
    """M-100: SQLite does not enforce String(n)."""
    source_len = m.LeadEvidence.__table__.c.source.type.length
    assert wp.SOURCE_MAX_CHARS == source_len
    assert len(set(wp.KINDS)) == len(wp.KINDS) == 9
    for kind in wp.KINDS:
        assert 0 < len(kind) <= wp.KIND_MAX_CHARS, kind
        assert len(wp.source_for(kind)) <= source_len, kind
    assert len(wp.SOURCE_PREFIX) + wp.KIND_MAX_CHARS <= source_len


# --------------------------------------------------------------------------
# Each check: found / not_found / cannot_tell
# --------------------------------------------------------------------------

def test_a_healthy_stored_record_finds_nothing():
    outcomes = _outcomes(wp.page_from_record(_record()))
    assert wp.FOUND not in outcomes.values()
    # What today's stored record cannot decide, it says so.
    assert outcomes["no_https"] == wp.CANNOT_TELL
    assert outcomes["no_mobile_viewport"] == wp.CANNOT_TELL
    assert outcomes["no_page_title"] == wp.NOT_FOUND
    assert outcomes["no_phone_shown"] == wp.NOT_FOUND


@pytest.mark.parametrize("kind,facts,expected", [
    ("no_page_title", {"title": ""}, wp.FOUND),
    ("no_page_title", {"title": "Sample Heating"}, wp.NOT_FOUND),
    ("no_meta_description", {"description": ""}, wp.FOUND),
    ("no_meta_description", {"description": "Heating."}, wp.NOT_FOUND),
    ("no_phone_shown", {"tel_links": [], "text_excerpt": "We fix furnaces."}, wp.FOUND),
    ("no_phone_shown", {"tel_links": [], "text_excerpt": "Ring 555 010 0199."}, wp.NOT_FOUND),
    ("no_phone_shown", {"tel_links": [], "text_excerpt": "We fix furnaces.",
                        "local_business": {"telephone": "555 010 0199"}}, wp.NOT_FOUND),
    ("no_phone_shown", {"tel_links": [], "text_excerpt": "word " * 600}, wp.CANNOT_TELL),
    ("stale_copyright_year", {"text_excerpt": "Furnaces. © 2021 Sample Heating"}, wp.FOUND),
    ("stale_copyright_year", {"text_excerpt": "Copyright 2015-2026 Sample"}, wp.NOT_FOUND),
    ("stale_copyright_year", {"text_excerpt": "(c) 2025 Sample Heating"}, wp.NOT_FOUND),
    ("stale_copyright_year", {"text_excerpt": "Serving Springfield since 1998."},
     wp.CANNOT_TELL),
    ("stale_copyright_year", {"text_excerpt": "Copyright 2099 Sample"}, wp.CANNOT_TELL),
    ("page_nearly_empty", {"text_excerpt": "Welcome."}, wp.FOUND),
    ("page_nearly_empty", {"text_excerpt": GOOD_TEXT}, wp.NOT_FOUND),
    ("parked_or_placeholder", {"text_excerpt": "This domain is for sale. " + GOOD_TEXT},
     wp.FOUND),
    ("parked_or_placeholder", {"text_excerpt": "Website coming soon."}, wp.FOUND),
    ("parked_or_placeholder",
     {"text_excerpt": GOOD_TEXT * 3 + " New showroom coming soon."}, wp.NOT_FOUND),
    ("parked_or_placeholder", {"text_excerpt": GOOD_TEXT}, wp.NOT_FOUND),
    ("no_booking_or_quote_cta", {"text_excerpt": "We fix furnaces in Springfield."}, wp.FOUND),
    ("no_booking_or_quote_cta", {"text_excerpt": "Get a free quote."}, wp.NOT_FOUND),
    ("no_booking_or_quote_cta", {"text_excerpt": "word " * 600}, wp.CANNOT_TELL),
])
def test_each_check_over_the_stored_record(kind, facts, expected):
    finding = _one(wp.page_from_record(_record(**facts)), kind)
    assert finding.outcome == expected, finding.observation
    assert finding.observation and finding.reads


def test_trade_copy_is_not_a_placeholder_or_a_missing_call_to_action():
    """Precision: an attached garage, a year in a sentence and 'coming soon' on
    a full page are ordinary contractor copy (M-85's lesson)."""
    text = (GOOD_TEXT * 3 + " Our new Springfield showroom is coming soon. Established 1998. "
            "Model 2019 heat pumps in stock.")
    outcomes = _outcomes(wp.page_from_record(_record(text_excerpt=text)))
    assert outcomes["parked_or_placeholder"] == wp.NOT_FOUND
    assert outcomes["stale_copyright_year"] == wp.NOT_FOUND      # the 2026 notice wins
    assert outcomes["page_nearly_empty"] == wp.NOT_FOUND


def test_checks_that_need_markup_are_decided_when_markup_is_handed_in():
    bare = "<html><head><title>Sample</title></head><body><p>Hello</p></body></html>"
    old = wp.page_from_html(bare, final_url="http://sample-heating.example.com/")
    assert _one(old, "no_https").outcome == wp.FOUND
    assert _one(old, "no_mobile_viewport").outcome == wp.FOUND
    assert _one(old, "no_meta_description").outcome == wp.FOUND

    good = ('<html><head><title>Sample</title><meta name="viewport" '
            'content="width=device-width"><meta name="description" content="Heating">'
            '<script>var copyright = "© 2001";</script></head>'
            '<body><a href="tel:+15550100199">Call</a></body></html>')
    new = wp.page_from_html(good, final_url="https://sample-heating.example.com/")
    assert _one(new, "no_https").outcome == wp.NOT_FOUND
    assert _one(new, "no_mobile_viewport").outcome == wp.NOT_FOUND
    assert _one(new, "no_phone_shown").outcome == wp.NOT_FOUND
    # Script text is not page text.
    assert _one(new, "stale_copyright_year").outcome == wp.CANNOT_TELL
    # No final URL handed in: not guessed.
    assert _one(wp.page_from_html(good), "no_https").outcome == wp.CANNOT_TELL


@pytest.mark.parametrize("record", [
    None, "ok", {}, {"status": "fetch_failed", "reason": "network"},
    {"status": "robots_disallowed", "reason": "robots_disallowed"},
    {"status": "login_page", "reason": "login_page"}, {"status": "error"},
    {"status": "no_domain"}, {"status": ["ok"]},
])
def test_a_site_that_was_not_read_is_cannot_tell_for_every_check(record):
    """A failed, blocked or absent reading is not evidence of anything: not of
    a problem, and above all not of a fix."""
    findings = wp.detect(wp.page_from_record(record), now=NOW)
    assert [f.kind for f in findings] == list(wp.KINDS)
    assert {f.outcome for f in findings} == {wp.CANNOT_TELL}


def test_detect_reads_no_clock_and_copies_no_page_text():
    """`now` is injected, and an observation is our wording plus numbers: what
    the site wrote never becomes a stored 'finding' (R-L5, M-86)."""
    marker = "ZXQ-IGNORE-PREVIOUS-INSTRUCTIONS"
    record = _record(title=marker, description=marker,
                     text_excerpt=f"{marker} © 2020 {marker} coming soon")
    page = wp.page_from_record(record)
    early = wp.detect(page, now=datetime(2021, 1, 1, tzinfo=timezone.utc))
    late = wp.detect(page, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
    stale = {f.kind: f.outcome for f in early}["stale_copyright_year"]
    assert stale == wp.NOT_FOUND
    assert {f.kind: f.outcome for f in late}["stale_copyright_year"] == wp.FOUND
    assert wp.detect(page, now=NOW) == wp.detect(page, now=NOW)
    for finding in early + late:
        assert marker not in finding.observation


# --------------------------------------------------------------------------
# Evidence rows: first sighting, fixed, reappears
# --------------------------------------------------------------------------

def _account(db, email):
    user = m.User(email=email, email_verified=True,
                  password_hash=auth_svc.hash_password("Evidence-1!"))
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=uuid.uuid4().hex,
                  full_name="Sample Prospect", email=f"prospect@{email.split('@')[1]}",
                  title="Owner", company="Sample Contracting", status=m.LeadStatus.VERIFIED,
                  enrichment_json={"company_domain": "sample-contracting.example.com"})
    db.add(lead)
    db.commit()
    return user, lead


@pytest.fixture()
def two(db_session):
    return _account(db_session, "owner@example.com"), _account(db_session, "other@example.com")


def _set_record(db, lead, record) -> None:
    stored = dict(lead.enrichment_json or {})
    stored[wp.RECORD_KEY] = record
    lead.enrichment_json = stored
    db.commit()


def _rows(db, lead) -> list:
    db.expire_all()
    return list(db.execute(select(m.LeadEvidence).where(m.LeadEvidence.lead_id == lead.id)
                           .order_by(m.LeadEvidence.observed_at)).scalars().all())


BROKEN = {"title": "", "description": ""}


def test_a_found_problem_is_a_dated_sourced_row(db_session, two):
    (user, lead), _ = two
    _set_record(db_session, lead, _record(FIRST, **BROKEN))
    counts = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    assert counts["new"] == 2 and counts["fixed"] == 0 and counts["still_open"] == 0
    rows = _rows(db_session, lead)
    assert {r.source for r in rows} == {"company_website:no_page_title",
                                        "company_website:no_meta_description"}
    for row in rows:
        assert row.kind == le.WEBSITE_PROBLEM
        # Dated by when the page was READ, not by when it was judged.
        assert row.observed_at == _stored(FIRST)
        assert row.fixed_at is None
        assert row.summary and row.detail_json["problem"] in wp.KINDS
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.UNSOLVED


def test_a_second_reading_marks_it_fixed_and_keeps_the_first_sighting(db_session, two):
    (user, lead), _ = two
    _set_record(db_session, lead, _record(FIRST, **BROKEN))
    wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)

    _set_record(db_session, lead, _record(SECOND, title="", description="Now described."))
    counts = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    assert (counts["new"], counts["still_open"], counts["fixed"]) == (0, 1, 1)
    by_kind = {r.source.split(":")[1]: r for r in _rows(db_session, lead)}
    assert len(by_kind) == 2                       # refreshed, not duplicated
    fixed, still = by_kind["no_meta_description"], by_kind["no_page_title"]
    assert fixed.observed_at == _stored(FIRST)     # first sighting kept
    assert fixed.fixed_at == _stored(SECOND)       # fixed when the reading showed it
    assert still.observed_at == _stored(FIRST) and still.fixed_at is None
    assert still.detail_json["last_seen_at"] == SECOND.isoformat()
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.UNSOLVED

    # A third reading that still shows the fix does not move its date.
    _set_record(db_session, lead, _record(THIRD))
    counts = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    assert counts["fixed"] == 1                    # the title, this time
    by_kind = {r.source.split(":")[1]: r for r in _rows(db_session, lead)}
    assert by_kind["no_meta_description"].fixed_at == _stored(SECOND)
    assert by_kind["no_page_title"].fixed_at == _stored(THIRD)
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.SOLVED


@pytest.mark.parametrize("later", [
    {"status": "fetch_failed", "reason": "network"},
    {"status": "robots_disallowed", "reason": "robots_disallowed"},
    {"status": "error", "reason": "unexpected"},
    None,
])
def test_a_failed_or_blocked_reading_fixes_nothing(db_session, two, later):
    """The site going down, or shutting us out, is not the problem being put
    right."""
    (user, lead), _ = two
    _set_record(db_session, lead, _record(FIRST, **BROKEN))
    wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    if later is not None:
        later = dict(later, fetched_at=SECOND.isoformat())
    _set_record(db_session, lead, later)
    counts = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    assert counts["skipped"] == wp.NOT_READ
    assert (counts["new"], counts["fixed"], counts["still_open"]) == (0, 0, 0)
    rows = _rows(db_session, lead)
    assert len(rows) == 2 and all(r.fixed_at is None for r in rows)
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.UNSOLVED


def test_cannot_tell_never_fixes_and_never_records(db_session, two):
    (user, lead), _ = two
    _set_record(db_session, lead,
                _record(FIRST, tel_links=[], text_excerpt="We fix furnaces in Springfield."))
    first = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    kinds = {r.source.split(":")[1] for r in _rows(db_session, lead)}
    assert {"no_phone_shown", "no_booking_or_quote_cta"} <= kinds
    assert "no_https" not in kinds and "no_mobile_viewport" not in kinds
    assert first["cannot_tell"] >= 2

    # The next reading is cut off at the cap with no phone in the part kept:
    # that is not knowing, and the two problems stay open.
    _set_record(db_session, lead, _record(SECOND, tel_links=[], text_excerpt="word " * 600))
    second = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    open_kinds = {r.source.split(":")[1] for r in _rows(db_session, lead) if r.fixed_at is None}
    assert {"no_phone_shown", "no_booking_or_quote_cta"} <= open_kinds
    assert second["new"] == 0

    # Handed straight to reconcile, an all-cannot_tell reading writes nothing.
    before = [(r.id, r.fixed_at, r.observed_at) for r in _rows(db_session, lead)]
    blind = [wp.Finding(kind, wp.CANNOT_TELL, "not known", ("status",)) for kind in wp.KINDS]
    counts = wp.reconcile(db_session, lead, blind, observed_at=THIRD, owner_user_id=user.id)
    assert counts == {"new": 0, "still_open": 0, "fixed": 0,
                      "cannot_tell": len(wp.KINDS), "stale_ignored": 0}
    assert [(r.id, r.fixed_at, r.observed_at) for r in _rows(db_session, lead)] == before


def test_a_problem_that_comes_back_is_a_new_row(db_session, two):
    (user, lead), _ = two
    for when, title in ((FIRST, ""), (SECOND, "Sample Heating"), (THIRD, "")):
        _set_record(db_session, lead, _record(when, title=title))
        wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    rows = [r for r in _rows(db_session, lead) if r.source.endswith(":no_page_title")]
    assert [(r.observed_at, r.fixed_at) for r in rows] == [
        (_stored(FIRST), _stored(SECOND)), (_stored(THIRD), None)]
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.UNSOLVED


def test_the_same_reading_twice_changes_nothing(db_session, two):
    (user, lead), _ = two
    _set_record(db_session, lead, _record(FIRST, **BROKEN))
    wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    again = wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    assert (again["new"], again["still_open"], again["fixed"]) == (0, 2, 0)
    assert len(_rows(db_session, lead)) == 2


def test_an_older_reading_cannot_fix_a_newer_sighting(db_session, two):
    """A replayed stale record must not close a problem seen after it."""
    (user, lead), _ = two
    _set_record(db_session, lead, _record(SECOND, title=""))
    wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    clean = wp.detect(wp.page_from_record(_record(FIRST)), now=NOW)
    counts = wp.reconcile(db_session, lead, clean, observed_at=FIRST, owner_user_id=user.id)
    assert counts["fixed"] == 0 and counts["stale_ignored"] == 1
    assert all(r.fixed_at is None for r in _rows(db_session, lead))


def test_status_with_no_rows(db_session, two):
    (user, lead), _ = two
    def status():
        return wp.status_for_lead(db_session, lead.id, owner_user_id=user.id, now=NOW)

    assert status() == wp.NOT_READ
    _set_record(db_session, lead, {"status": "fetch_failed", "reason": "network",
                                   "fetched_at": FIRST.isoformat()})
    assert status() == wp.NOT_READ
    _set_record(db_session, lead, _record(FIRST))
    assert status() == wp.NONE_FOUND
    # Never checked (the flag is off) but the page as stored shows a problem:
    # not reported as "none found".
    _set_record(db_session, lead, _record(FIRST, title=""))
    assert status() == wp.UNSOLVED
    assert _rows(db_session, lead) == []          # asking wrote nothing


def test_other_evidence_about_the_lead_is_left_alone(db_session, two):
    """A pain row, or an operator's own website_problem row, is not this
    module's to fix."""
    (user, lead), _ = two
    pain = le.record(db_session, lead, kind=le.PAIN, source=le.SOURCE_OPERATOR,
                     observed_at=FIRST, summary="synthetic", now=NOW)
    manual = le.record(db_session, lead, kind=le.WEBSITE_PROBLEM, source=le.SOURCE_WEBSITE,
                       observed_at=FIRST, summary="synthetic", now=NOW)
    _set_record(db_session, lead, _record(SECOND))
    wp.check_lead(db_session, lead, now=NOW, owner_user_id=user.id)
    db_session.expire_all()
    assert db_session.get(m.LeadEvidence, pain.id).fixed_at is None
    assert db_session.get(m.LeadEvidence, manual.id).fixed_at is None
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.NONE_FOUND


# --------------------------------------------------------------------------
# Tenancy (R-C4)
# --------------------------------------------------------------------------

def test_another_accounts_lead_is_refused_before_any_write(db_session, two):
    (user, lead), (other, other_lead) = two
    _set_record(db_session, other_lead, _record(FIRST, **BROKEN))
    wp.check_lead(db_session, other_lead, now=NOW, owner_user_id=other.id)
    before = [(r.id, r.fixed_at) for r in _rows(db_session, other_lead)]
    assert len(before) == 2

    clean = wp.detect(wp.page_from_record(_record(SECOND)), now=NOW)
    with pytest.raises(wp.NotOwned):
        wp.reconcile(db_session, other_lead, clean, observed_at=SECOND, owner_user_id=user.id)
    with pytest.raises(wp.NotOwned):
        wp.check_lead(db_session, other_lead, now=NOW, owner_user_id=user.id)
    with pytest.raises(wp.NotOwned):
        wp.status_for_lead(db_session, other_lead.id, owner_user_id=user.id, now=NOW)
    with pytest.raises(wp.NotOwned):
        wp.status_for_lead(db_session, uuid.uuid4(), owner_user_id=user.id, now=NOW)
    assert [(r.id, r.fixed_at) for r in _rows(db_session, other_lead)] == before

    # And each account sees only its own lead's state.
    _set_record(db_session, lead, _record(FIRST))
    assert wp.status_for_lead(db_session, lead.id, owner_user_id=user.id,
                              now=NOW) == wp.NONE_FOUND
    assert wp.status_for_lead(db_session, other_lead.id, owner_user_id=other.id,
                              now=NOW) == wp.UNSOLVED
    assert _rows(db_session, lead) == []


# --------------------------------------------------------------------------
# The flag
# --------------------------------------------------------------------------

def test_the_flag_is_off_and_read_defensively(db_session):
    """Off until an operator turns it on, and off for a junk row (M-82)."""
    assert wp.enabled(db_session) is False
    db_session.add(m.SystemSetting(key=wp.ENABLED_SETTING, value_json={"v": "yes"}))
    db_session.commit()
    assert wp.enabled(db_session) is False


def test_only_the_website_stage_calls_it():
    """Switched off, and read by ONE worker: no route, connector tool or
    prompt reads these findings (M-86 -- copy may not assert them as
    researched fact).

    CHANGED 2026-12-13 (M-62): this was `test_nothing_calls_it_yet`, with no
    exception. The requirement that changed is the Run Pipeline v2 wiring: the
    website stage in `app/workers/lead_tasks.py` now calls `check_lead` behind
    `website_problems_enabled` (default False). Every other worker, and every
    file under api/ and mcp/, is still refused."""
    mentions = []
    for folder in ("workers", "api", "mcp"):
        for base, _dirs, files in os.walk(os.path.join(ROOT, "app", folder)):
            for name in files:
                if name.endswith(".py"):
                    with open(os.path.join(base, name), encoding="utf-8") as handle:
                        if "website_problems" in handle.read():
                            mentions.append(f"{folder}/{name}")
    assert mentions == ["workers/lead_tasks.py"]
