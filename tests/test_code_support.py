"""Code-grounded support agents: offline tests.

The promise under test: an answer comes only from documents generated from
source; the source itself (bodies, string literals, default values) never
reaches a document, a prompt, or an answer. Every model call is a fake.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.services.code_support import redact
from app.services.code_support.answer import MIN_CONFIDENCE, answer_question
from app.services.code_support.channels import Channel, shape_reply
from app.services.code_support.documents import build_documents, render
from app.services.code_support.escalation import (
    JsonlSink,
    MemorySink,
    Priority,
    ProblemReport,
    contact_reference,
    customer_acknowledgement,
    open_report,
    resolved_notice,
    team_message,
)
from app.services.code_support.extract import extract_module, summarise_docstring
from app.services.code_support.reader import CodeAccessError, ReadOnlyCodeRoot
from app.services.code_support.retrieve import CodeIndex, tokenize
from app.services.code_support.service import CodeSupportService

REPO_ROOT = Path(__file__).resolve().parents[1]

BODY_MARKER = "BODY_ONLY_MARKER_9731"
LITERAL_MARKER = "LITERAL_ONLY_MARKER_4412"
DEFAULT_MARKER = "DEFAULT_ONLY_MARKER_8820"

DAILY_CAP_SOURCE = f'''"""Enforce the daily send cap for an account.

```python
def example():
    return "{BODY_MARKER}"
```

>>> daily_send_cap(2)
3
"""

from app.config import settings

router = APIRouter(prefix="/outreach")

PROMPT_TEXT = "{LITERAL_MARKER}"
DAILY_LIMIT = 40


def daily_send_cap(count: int, limit: int = "{DEFAULT_MARKER}") -> bool:
    """Return True while an account is under its daily send cap."""
    if count > limit:
        return "{BODY_MARKER}" in "x"
    return settings.send_daily_cap > 0


@router.post("/caps/{{account_id}}")
def reset_cap(account_id: str):
    """Reset an account's daily count."""
    return {{"ok": True}}
'''


CAP_EVIDENCE = "app/services/daily_cap.py:" + str(next(
    i for i, line in enumerate(DAILY_CAP_SOURCE.splitlines(), 1)
    if line.startswith("def daily_send_cap")))


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return tmp_path


@pytest.fixture
def small_repo(tmp_path):
    return _repo(tmp_path, {
        "app/__init__.py": "",
        "app/services/daily_cap.py": DAILY_CAP_SOURCE,
        "app/services/invoice.py": (
            '"""Generate customer invoices."""\n\n'
            'def make_invoice(total: float):\n'
            '    """Create an invoice for a total."""\n'
            '    return total\n'
        ),
        "app/.env": "SECRET=abc",
        "app/services/secrets.py": "TOKEN = 'nope'\n",
        "app/keys/server.pem": "-----BEGIN PRIVATE KEY-----\n",
        "docs/readme.md": "# Docs are not code\n",
    })


class FakeClient:
    def __init__(self, response=None, raises: Exception | None = None):
        self.response = response
        self.raises = raises
        self.prompts: list[str] = []

    def complete_json(self, system, prompt, max_tokens=None, schema=None):
        self.prompts.append(prompt)
        if self.raises is not None:
            raise self.raises
        return self.response


@pytest.fixture
def index(small_repo):
    build = build_documents(ReadOnlyCodeRoot(small_repo))
    return CodeIndex(build.documents)


def _ok(doc_id="code:app/services/daily_cap.py", **over):
    payload = {
        "answerable": True,
        "confidence": 0.9,
        "answer": "An account is limited to a daily send cap.",
        "cited_doc_ids": [doc_id],
        "problem": None,
    }
    payload.update(over)
    return payload


# ---------------------------------------------------------------- reader

class TestReader:
    def test_lists_code_and_skips_secrets_symlinks_and_docs(self, small_repo):
        names = [f.rel_path for f in ReadOnlyCodeRoot(small_repo).files()]
        assert "app/services/daily_cap.py" in names
        assert "app/services/invoice.py" in names
        assert not any(".env" in n for n in names)
        assert "app/services/secrets.py" not in names
        assert not any(n.endswith(".pem") for n in names)
        assert not any(n.startswith("docs/") for n in names)

    def test_refuses_a_symlink_that_points_outside_the_root(self, small_repo, tmp_path_factory):
        outside = tmp_path_factory.mktemp("outside") / "stolen.py"
        outside.write_text("X = 1\n", encoding="utf-8")
        link = small_repo / "app" / "link.py"
        os.symlink(outside, link)
        root = ReadOnlyCodeRoot(small_repo)
        assert "app/link.py" not in [f.rel_path for f in root.files()]
        with pytest.raises(CodeAccessError):
            root.read_text("app/link.py")

    def test_refuses_a_path_that_climbs_out_of_the_root(self, small_repo):
        with pytest.raises(CodeAccessError):
            ReadOnlyCodeRoot(small_repo).read_text("../outside.py")

    def test_refuses_a_secret_named_file_even_when_asked_directly(self, small_repo):
        with pytest.raises(CodeAccessError):
            ReadOnlyCodeRoot(small_repo).read_text("app/.env")

    def test_an_oversized_file_is_skipped(self, tmp_path):
        repo = _repo(tmp_path, {"app/big.py": "X = 1\n" * 1000})
        root = ReadOnlyCodeRoot(repo, max_bytes=100)
        assert root.files() == []
        with pytest.raises(CodeAccessError):
            root.read_text("app/big.py")

    def test_the_root_has_no_write_operations(self):
        for name in ("write", "write_text", "delete", "unlink", "rename", "mkdir",
                     "chmod", "remove", "save"):
            assert not hasattr(ReadOnlyCodeRoot, name), name

    def test_a_missing_root_is_an_error(self, tmp_path):
        with pytest.raises(CodeAccessError):
            ReadOnlyCodeRoot(tmp_path / "does-not-exist")


# ---------------------------------------------------------------- extraction

class TestExtraction:
    def test_keeps_names_routes_settings_and_citations(self):
        facts = extract_module("app/services/daily_cap.py", DAILY_CAP_SOURCE)
        names = {s.qualname for s in facts.symbols}
        assert {"daily_send_cap", "reset_cap"} <= names
        assert facts.routes[0].method == "POST"
        assert facts.routes[0].path == "/outreach/caps/{account_id}"
        assert "send_daily_cap" in facts.settings_read
        assert any(c.name == "DAILY_LIMIT" and c.value == "40" for c in facts.constants)

    def test_never_keeps_bodies_string_literals_or_defaults(self):
        facts = extract_module("app/services/daily_cap.py", DAILY_CAP_SOURCE)
        rendered, _ = render(facts, "0" * 16)
        assert BODY_MARKER not in rendered
        assert LITERAL_MARKER not in rendered
        assert DEFAULT_MARKER not in rendered
        assert "limit: " in rendered and "= …" in rendered  # the default is marked, not shown

    def test_drops_code_examples_from_docstrings(self):
        assert summarise_docstring(
            "Enforce the cap.\n\n>>> daily_send_cap(2)\n3\n") == "Enforce the cap."
        assert summarise_docstring(
            "Enforce the cap.\n\n```python\nx = 1\n```\n") == "Enforce the cap."

    def test_a_module_that_does_not_parse_is_reported_not_raised(self):
        facts = extract_module("app/broken.py", "def (:\n")
        assert facts.syntax_error is not None
        assert facts.symbols == ()

    def test_string_constants_are_never_kept(self):
        facts = extract_module("app/x.py", f'MESSAGE = "{LITERAL_MARKER}"\nCOUNT = 3\n')
        assert [c.name for c in facts.constants] == ["COUNT"]


class TestBuiltDocuments:
    def test_documents_contain_no_source_text(self, small_repo):
        build = build_documents(ReadOnlyCodeRoot(small_repo))
        text = "\n".join(d.text for d in build.documents)
        for marker in (BODY_MARKER, LITERAL_MARKER, DEFAULT_MARKER):
            assert marker not in text
        assert "make_invoice" in text

    def test_documents_only_cover_code_and_exclude_docs_and_secrets(self, small_repo):
        build = build_documents(ReadOnlyCodeRoot(small_repo))
        ids = {d.doc_id for d in build.documents}
        assert "code:app/services/daily_cap.py" in ids
        assert not any("readme" in i or ".env" in i for i in ids)

    def test_citations_point_at_the_real_line(self, small_repo):
        build = build_documents(ReadOnlyCodeRoot(small_repo))
        doc = next(d for d in build.documents if d.rel_path == "app/services/daily_cap.py")
        lines = DAILY_CAP_SOURCE.splitlines()
        for citation in doc.citations:
            _, line = citation.rsplit(":", 1)
            assert lines[int(line) - 1].strip(), citation
        assert CAP_EVIDENCE in doc.citations

    def test_the_real_repo_builds_without_withholding_and_hides_source(self):
        build = build_documents(ReadOnlyCodeRoot(REPO_ROOT))
        assert len(build.documents) > 100
        support = next(d for d in build.documents
                       if d.rel_path == "app/services/support_chat.py")
        assert "answer_question" in support.text
        # A literal that exists only in the module body must never reach the document.
        assert "Reply with a SINGLE JSON object" not in support.text
        assert "You are Vera" not in support.text


# ---------------------------------------------------------------- redaction

class TestRedaction:
    def test_fenced_code_is_blocking(self):
        assert "fenced-code" in redact.scan("see\n```\nx\n```").blocking

    def test_private_key_is_blocking(self):
        assert "private-key" in redact.scan("-----BEGIN RSA PRIVATE KEY-----").blocking

    def test_secrets_are_masked_not_passed_through(self):
        out = redact.scan("token sk-abcdefghijklmnop1234 and api_key = hunter2hunter2")
        assert "sk-abcdef" not in out.text
        assert "hunter2hunter2" not in out.text
        assert {"token", "assigned-secret"} <= set(out.redacted)

    def test_real_addresses_are_masked_but_example_domains_are_kept(self):
        out = redact.scan("write to jane.doe@acme-corp.com or support@example.com")
        assert "jane.doe@acme-corp.com" not in out.text
        assert "support@example.com" in out.text

    def test_connection_strings_and_urls_are_masked(self):
        out = redact.scan("postgresql://user:pw@db.internal/app and https://internal.example.net/x")
        assert "db.internal" not in out.text
        assert "internal.example.net" not in out.text

    def test_plain_prose_is_clean(self):
        result = redact.scan("An account is limited to a daily send cap.")
        assert result.clean


# ---------------------------------------------------------------- retrieval

class TestRetrieval:
    def test_identifiers_are_split_on_underscores_and_camel_case(self):
        assert {"daily", "send", "cap"} <= set(tokenize("daily_send_cap"))
        assert {"daily", "cap"} <= set(tokenize("DailyCap"))

    def test_a_plain_english_question_finds_the_identifier(self, index):
        hits = index.search("how is the daily send cap enforced")
        assert hits and hits[0].document.rel_path == "app/services/daily_cap.py"

    def test_an_unrelated_question_finds_nothing(self, index):
        assert index.search("banana bread recipe for lunch") == []

    def test_an_empty_index_finds_nothing(self):
        assert CodeIndex([]).search("daily cap") == []


# ---------------------------------------------------------------- answering

class TestAnswer:
    def test_a_grounded_answer_is_returned_with_file_citations(self, index):
        client = FakeClient(_ok())
        result = answer_question("how is the daily send cap enforced", index, client=client)
        assert result.status == "answered"
        assert result.citations == ("app/services/daily_cap.py",)

    def test_the_prompt_carries_documents_and_the_question_but_no_source(self, index):
        client = FakeClient(_ok())
        answer_question("how is the daily send cap enforced", index, client=client)
        prompt = client.prompts[0]
        assert "<document" in prompt and "daily_send_cap" in prompt
        assert "<question>" in prompt
        assert BODY_MARKER not in prompt and LITERAL_MARKER not in prompt

    def test_no_matching_code_refuses_without_calling_the_model(self, index):
        client = FakeClient(_ok())
        result = answer_question("banana bread recipe", index, client=client)
        assert result.reason == "no_matching_code"
        assert client.prompts == []

    def test_an_invented_citation_refuses_the_whole_answer(self, index):
        client = FakeClient(_ok(cited_doc_ids=["code:app/services/made_up.py"]))
        result = answer_question("daily send cap", index, client=client)
        assert result.status == "refused"
        assert result.reason == "invented_citation"

    def test_low_confidence_refuses(self, index):
        client = FakeClient(_ok(confidence=MIN_CONFIDENCE - 0.1))
        assert answer_question("daily send cap", index, client=client).reason == "low_confidence"

    def test_unanswerable_refuses(self, index):
        client = FakeClient(_ok(answerable=False))
        assert answer_question("daily send cap", index, client=client).reason == "unanswerable"

    def test_a_model_failure_refuses_and_never_raises(self, index):
        client = FakeClient(raises=RuntimeError("provider down"))
        result = answer_question("daily send cap", index, client=client)
        assert result.status == "refused" and result.reason == "model_unavailable"

    def test_a_malformed_payload_refuses(self, index):
        assert answer_question("daily send cap", index,
                               client=FakeClient("not a dict")).reason == "malformed_model_output"

    def test_code_in_the_answer_is_refused_by_the_output_guard(self, index):
        client = FakeClient(_ok(answer="Call it like this:\n```python\nx = 1\n```"))
        assert answer_question("daily send cap", index, client=client).reason == "output_guard"

    def test_a_secret_shaped_answer_is_refused(self, index):
        client = FakeClient(_ok(answer="The key is sk-abcdefghijklmnop1234 for the account."))
        assert answer_question("daily send cap", index, client=client).reason == "output_guard"

    def test_an_empty_question_is_refused(self, index):
        assert answer_question("   ", index, client=FakeClient(_ok())).reason == "empty_question"

    def test_a_problem_with_verified_evidence_is_escalated(self, index):
        problem = {"title": "Cap check always passes", "summary": "The check never blocks.",
                   "severity": "high", "evidence": [CAP_EVIDENCE]}
        result = answer_question("daily send cap", index,
                                 client=FakeClient(_ok(problem=problem)))
        assert result.problem is not None
        assert result.problem.severity == "high"

    def test_a_problem_with_unverifiable_evidence_is_not_escalated(self, index):
        problem = {"title": "x", "summary": "y", "severity": "urgent",
                   "evidence": ["app/services/invented.py:1"]}
        result = answer_question("daily send cap", index,
                                 client=FakeClient(_ok(problem=problem)))
        assert result.problem is None

    def test_an_unknown_severity_is_not_escalated(self, index):
        problem = {"title": "x", "summary": "y", "severity": "critical",
                   "evidence": [CAP_EVIDENCE]}
        assert answer_question("daily send cap", index,
                               client=FakeClient(_ok(problem=problem))).problem is None

    def test_a_refusal_can_still_carry_a_verified_problem(self, index):
        problem = {"title": "Broken", "summary": "Fails.", "severity": "urgent",
                   "evidence": [CAP_EVIDENCE]}
        result = answer_question("daily send cap", index,
                                 client=FakeClient(_ok(answerable=False, problem=problem)))
        assert result.status == "refused" and result.problem is not None


# ---------------------------------------------------------------- channels

class TestChannels:
    def test_voice_is_short_and_free_of_markup(self):
        long = "**Bold** point. " * 80
        out = shape_reply(long, Channel.VOICE)
        assert len(out.split()) <= 70
        assert "*" not in out

    def test_whatsapp_respects_its_character_limit(self):
        out = shape_reply("Sentence one. " * 200, Channel.WHATSAPP)
        assert len(out) <= 900

    def test_short_text_is_untouched(self):
        assert shape_reply("Short answer.", Channel.EMAIL) == "Short answer."


# ---------------------------------------------------------------- escalation

def _problem(severity="urgent"):
    return ProblemReport(title="Cap check always passes",
                         summary="The check never blocks an account.",
                         severity=severity, evidence=(CAP_EVIDENCE,))


class TestEscalation:
    @pytest.mark.parametrize("severity,priority", [
        ("urgent", Priority.URGENT), ("high", Priority.HIGH), ("normal", Priority.NORMAL),
    ])
    def test_severity_maps_to_the_three_tiers(self, severity, priority):
        report = open_report(_problem(severity), channel="voice", contact="+15550001111")
        assert report.priority is priority

    def test_the_team_message_carries_priority_and_evidence_without_the_contact(self):
        report = open_report(_problem(), channel="email", contact="jane@acme-corp.com")
        text = team_message(report)
        assert text.startswith("Fix needed: urgent")
        assert CAP_EVIDENCE in text
        assert "jane@acme-corp.com" not in text
        assert report.contact_ref in text

    def test_the_contact_is_a_stable_reference_not_the_contact(self):
        assert contact_reference("Jane@Acme.com ") == contact_reference("jane@acme.com")
        assert "jane" not in contact_reference("jane@acme.com")
        assert contact_reference(None) is None

    def test_the_customer_is_not_promised_a_date(self):
        report = open_report(_problem(), channel="whatsapp", contact=None)
        text = customer_acknowledgement(report)
        assert report.report_id in text
        assert "not able to give a delivery date" in text

    def test_the_resolved_notice_names_the_report(self):
        report = open_report(_problem(), channel="web", contact=None)
        assert report.report_id in resolved_notice(report)

    def test_the_jsonl_sink_appends_one_record_per_report(self, tmp_path):
        sink = JsonlSink(tmp_path / "reports.jsonl")
        sink.submit(open_report(_problem("high"), channel="voice", contact="a@b.co"))
        sink.submit(open_report(_problem("normal"), channel="email", contact=None))
        lines = (tmp_path / "reports.jsonl").read_text().splitlines()
        assert len(lines) == 2
        assert '"priority": "high"' in lines[0]
        assert "a@b.co" not in lines[0]

    def test_a_problem_title_is_scrubbed_before_it_is_stored(self):
        dirty = ProblemReport(title="Leaked sk-abcdefghijklmnop1234",
                              summary="see jane@acme-corp.com", severity="normal",
                              evidence=("app/x.py:1",))
        report = open_report(dirty, channel="web", contact=None)
        assert "sk-abcdef" not in report.title
        assert "jane@acme-corp.com" not in report.summary


# ---------------------------------------------------------------- service

class TestService:
    def test_an_ordinary_question_creates_no_report(self, small_repo):
        sink = MemorySink()
        service, _ = CodeSupportService.from_repo(small_repo, sink,
                                                  client=FakeClient(_ok()))
        turn = service.handle("how is the daily send cap enforced", channel=Channel.VOICE)
        assert turn.report is None and sink.reports == []
        assert turn.reply

    def test_a_verified_problem_is_escalated_and_acknowledged_once(self, small_repo):
        sink = MemorySink()
        problem = {"title": "Cap check", "summary": "Never blocks.", "severity": "urgent",
                   "evidence": [CAP_EVIDENCE]}
        service, _ = CodeSupportService.from_repo(small_repo, sink,
                                                  client=FakeClient(_ok(problem=problem)))
        turn = service.handle("the daily send cap never stops my sends",
                              channel=Channel.WHATSAPP, contact="+15550002222")
        assert len(sink.reports) == 1
        assert sink.reports[0].priority is Priority.URGENT
        assert turn.report.report_id in turn.reply
        assert "+15550002222" not in service.team_text(turn.report)

    def test_the_service_reports_how_many_documents_it_indexed(self, small_repo):
        service, build = CodeSupportService.from_repo(small_repo, MemorySink())
        assert service.document_count == len(build.documents) > 0


def test_confidence_floor_is_stated_and_sane():
    assert 0.5 < MIN_CONFIDENCE <= 0.9
