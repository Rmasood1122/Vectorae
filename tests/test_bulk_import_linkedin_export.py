"""Bulk import accepts real-world exports, LinkedIn's Connections.csv first.

LinkedIn's export starts with three lines of notes before the header, and
calls its columns "Email Address", "Position", "URL", "First Name" ... The
parser took the notes line as the header and refused every such file with
"CSV must contain 'email' column". Also covered: the row-alignment bug that
marked the row AFTER each invalid row as failed, the capped preview, the
error text the upload returns, Windows-1252 files, and the LinkedIn URL
reaching the lead (so a LinkedIn opt-out is honoured by the sealed guard).

All data below is synthetic.
"""

from __future__ import annotations

import io
import uuid

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import bulk_import as bi
from app.services.bulk_import_parser import ParseError, parse_csv_file
from app.workers import bulk_import_worker, lead_tasks

PREAMBLE = (
    'Notes:\n'
    '"When exporting your connection data, you may notice that some of the email '
    'addresses are missing."\n'
    '\n'
)
HEADER = "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
ROWS = [
    "Ada,Lovelace,https://www.linkedin.com/in/ada-example,,Analytical Co,Owner,08 Nov 2026",
    "Grace,Hopper,https://www.linkedin.com/in/grace-example,Grace@Example.com,Navy Labs,"
    "CTO,07 Nov 2026",
    "Alan,Turing,https://www.linkedin.com/in/alan-example,not-an-email,Bletchley,Founder,"
    "06 Nov 2026",
    "Katherine,Johnson,https://www.linkedin.com/in/kj-example,kj@example.org,Orbit LLC,"
    "\"Head of Ops, Flight\",05 Nov 2026",
]
LINKEDIN_CSV = PREAMBLE + HEADER + "\n".join(ROWS) + "\n"


@pytest.fixture()
def published(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(lead_tasks, "start_import_verification_chain",
                        lambda batch_id: calls.append(batch_id))
    return calls


class TestParser:
    def test_linkedin_export_is_read(self):
        result = parse_csv_file(io.StringIO(LINKEDIN_CSV))
        assert result.headers == ["first_name", "last_name", "linkedin_url", "email",
                                  "company", "title", "connected_on"]
        assert len(result.rows) == 4
        grace = result.rows[1]
        assert grace["client_name"] == "Grace Hopper"
        assert grace["email"] == "grace@example.com"
        assert grace["title"] == "CTO" and grace["company"] == "Navy Labs"
        assert grace["linkedin_url"] == "https://www.linkedin.com/in/grace-example"
        assert result.rows[3]["title"] == "Head of Ops, Flight"

    def test_a_file_without_an_email_column_says_so(self):
        with pytest.raises(ParseError, match="Email Address"):
            parse_csv_file(io.StringIO("Name,Company\nAda,Analytical\n"))

    def test_a_plain_csv_still_works(self):
        result = parse_csv_file(io.StringIO("email,client_name\na@b.com,Ada\n"))
        assert result.rows == [{"email": "a@b.com", "client_name": "Ada"}]

    def test_a_header_too_far_down_is_not_guessed(self):
        text = "x\n" * 25 + "email\na@b.com\n"
        with pytest.raises(ParseError):
            parse_csv_file(io.StringIO(text))


class TestService:
    def _job(self, db, user, strategy, content: bytes):
        return bi.BulkImportService(db).create_import_job(
            user_id=user.id, filename="Connections.csv", csv_content=content,
            strategy_id=strategy.id)

    def _rows(self, db, job):
        return {r.row_number: r for r in db.execute(
            select(m.BulkImportRow).where(m.BulkImportRow.bulk_import_id == job.id)).scalars()}

    def test_counts_and_each_row_gets_its_own_status(self, db_session, test_user,
                                                     verified_strategy):
        job = self._job(db_session, test_user, verified_strategy, LINKEDIN_CSV.encode())
        assert job.status is m.BulkImportStatus.READY_FOR_PREVIEW
        assert (job.total_rows, job.valid_rows, job.failed_rows) == (4, 2, 2)
        rows = self._rows(db_session, job)
        # Row 1 (no email) failed; row 2 (valid) right after it stays valid --
        # before, the error was applied one row late.
        assert rows[1].status is m.BulkImportRowStatus.FAILED
        assert "email is required" in rows[1].error_message
        assert rows[2].status is m.BulkImportRowStatus.VALIDATED
        assert rows[3].status is m.BulkImportRowStatus.FAILED
        assert "invalid" in rows[3].error_message
        assert rows[4].status is m.BulkImportRowStatus.VALIDATED

    def test_preview_lists_valid_rows_first_and_is_capped(self, db_session, test_user,
                                                          verified_strategy, monkeypatch):
        monkeypatch.setattr(bi, "PREVIEW_ROWS_PER_KIND", 1)
        job = self._job(db_session, test_user, verified_strategy, LINKEDIN_CSV.encode())
        assert [(p["row_number"], p["status"]) for p in job.preview_json] == [
            (2, "valid"), (1, "error")]
        assert job.preview_json[0]["client_name"] == "Grace Hopper"
        assert job.error_summary["validation_error_count"] == 2
        assert len(job.error_summary["validation_errors"]) == 1

    def test_utf8_bom_and_windows_1252_files(self, db_session, test_user, verified_strategy):
        bom = self._job(db_session, test_user, verified_strategy,
                        b"\xef\xbb\xbf" + "email,client_name\na@b.com,Ada\n".encode())
        assert bom.valid_rows == 1
        cp1252 = self._job(db_session, test_user, verified_strategy,
                           "email,client_name\nz@b.com,Zoë Café\n".encode("cp1252"))
        assert cp1252.valid_rows == 1
        assert cp1252.preview_json[0]["client_name"] == "Zoë Café"

    def test_many_rows_validate_in_one_pass(self, db_session, test_user, verified_strategy):
        lines = [f"Person,{i},https://www.linkedin.com/in/p{i},"
                 f"{f'p{i}@example.com' if i % 30 == 0 else ''},Co {i},Owner,01 Nov 2026"
                 for i in range(3000)]
        job = self._job(db_session, test_user, verified_strategy,
                        (PREAMBLE + HEADER + "\n".join(lines)).encode())
        assert (job.total_rows, job.valid_rows) == (3000, 100)
        rows = self._rows(db_session, job)
        assert all(rows[i + 1].status is m.BulkImportRowStatus.VALIDATED
                   for i in range(0, 3000, 30))


class TestWorker:
    def test_imported_lead_keeps_name_title_and_linkedin(
            self, db_session, test_user, verified_strategy, published):
        job = bi.BulkImportService(db_session).create_import_job(
            user_id=test_user.id, filename="Connections.csv",
            csv_content=LINKEDIN_CSV.encode(), strategy_id=verified_strategy.id)
        bi.BulkImportService(db_session).confirm_import(job.id, test_user.id)
        bulk_import_worker.process_bulk_import(str(job.id), db_session)
        leads = {lead.email: lead for lead in db_session.execute(
            select(m.Lead).where(m.Lead.strategy_id == verified_strategy.id)).scalars()}
        assert set(leads) == {"grace@example.com", "kj@example.org"}
        grace = leads["grace@example.com"]
        assert (grace.full_name, grace.title, grace.company) == ("Grace Hopper", "CTO",
                                                                 "Navy Labs")
        assert grace.linkedin_url == "https://www.linkedin.com/in/grace-example"

    def test_a_linkedin_opt_out_drops_the_imported_lead(
            self, db_session, test_user, verified_strategy, published):
        from app.services.linkedin_outreach import normalize_profile

        db_session.add(m.LinkedInSuppression(
            profile=normalize_profile("https://www.linkedin.com/in/grace-example"),
            reason="opted_out"))
        db_session.commit()
        job = bi.BulkImportService(db_session).create_import_job(
            user_id=test_user.id, filename="Connections.csv",
            csv_content=LINKEDIN_CSV.encode(), strategy_id=verified_strategy.id)
        bi.BulkImportService(db_session).confirm_import(job.id, test_user.id)
        bulk_import_worker.process_bulk_import(str(job.id), db_session)
        grace = db_session.execute(select(m.Lead).where(
            m.Lead.email == "grace@example.com")).scalar_one()
        assert grace.status is m.LeadStatus.DROPPED


class TestUploadApi:
    def test_refused_file_returns_the_reason(self, client, verified_strategy):
        r = client.post("/bulk-import/upload", data={"strategy_id": str(verified_strategy.id)},
                        files={"file": ("x.csv", io.BytesIO(b"Name,Company\nAda,A\n"),
                                        "text/csv")})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "failed" and "email column" in body["error"]

    def test_linkedin_export_uploads_with_counts(self, client, verified_strategy):
        r = client.post("/bulk-import/upload", data={"strategy_id": str(verified_strategy.id)},
                        files={"file": ("Connections.csv", io.BytesIO(LINKEDIN_CSV.encode()),
                                        "text/csv")})
        body = r.json()
        assert body["status"] == "ready_for_preview" and body["error"] is None
        assert (body["total_rows"], body["valid_rows"], body["failed_rows"]) == (4, 2, 2)
        preview = client.get(f"/bulk-import/{body['import_id']}/preview").json()
        assert preview["valid_count"] == 2 and preview["preview"][0]["status"] == "valid"
