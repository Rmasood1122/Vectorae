"""No email address in any line the process writes to its log (R-S5).

Founder requirement, 2026-12-04: "fix it that no mail will Print on logs".

tests/test_no_mail_in_logs.py guards the log CALLS (no call is handed
something named like an address). It says itself what it cannot see: an
address inside an exception's text. A database driver quotes the offending
value (`DETAIL: Key (email)=(...) already exists.` -- `hide_parameters` does
not remove that, it is the server's message), an SMTP library quotes the
recipient, and about two hundred call sites log `str(exc)` or a traceback.

So the rule is enforced where every line passes: `app/core/logging.py`
replaces anything shaped like an address with `[email]`, for the standard
library's records and for structlog's events alike.

Read at the right layer. Redaction that happens while a line is RENDERED is
invisible to `caplog.records` and to `structlog.testing.capture_logs()`
(which swaps the whole processor chain for an in-memory list), so these
tests read what a log shipper would: the text a real formatter wrote to a
stream, and what structlog printed to stdout.

Synthetic addresses only. Offline; no clock, no network.
"""

from __future__ import annotations

import ast
import io
import logging
import os
import pathlib
import subprocess
import sys

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DataError, IntegrityError

from app.core import errors
from app.core import logging as app_logging
from app.core.logging import RequestIDMiddleware, get_logger

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "app"

ADDRESS = "Dana.Flint@Customer-Mail.Example.com"
ENCODED = "Dana.Flint%40Customer-Mail.Example.com"
PLACEHOLDER = "[email]"
#: Nothing of the address may survive: not the whole, not either half.
FRAGMENTS = ("dana.flint", "customer-mail.example.com")


def assert_no_address(text_: str, *, where: str) -> None:
    lowered = text_.lower()
    for fragment in FRAGMENTS:
        assert fragment not in lowered, f"{fragment!r} in {where}: {text_[:600]}"


# --------------------------------------------------------------------------
# What a log shipper sees
# --------------------------------------------------------------------------

class Shipped:
    """The text real formatters wrote for every record that reached the root
    logger: the standard library's, Celery's and uvicorn's."""

    def __init__(self) -> None:
        from celery.utils.log import ColorFormatter
        from uvicorn.logging import DefaultFormatter

        self.streams: dict[str, io.StringIO] = {}
        self.handlers: list[logging.Handler] = []
        formatters = {
            "stdlib": logging.Formatter("%(levelname)s %(name)s %(message)s"),
            "celery": ColorFormatter("[%(levelname)s/%(processName)s] %(message)s",
                                     use_color=False),
            "uvicorn": DefaultFormatter("%(levelprefix)s %(message)s", use_colors=False),
        }
        for name, formatter in formatters.items():
            stream = io.StringIO()
            handler = logging.StreamHandler(stream)
            handler.setLevel(logging.DEBUG)
            handler.setFormatter(formatter)
            self.streams[name] = stream
            self.handlers.append(handler)

    def text(self) -> str:
        return "\n".join(stream.getvalue() for stream in self.streams.values())

    def assert_clean(self, *, expect: str) -> None:
        for name, stream in self.streams.items():
            written = stream.getvalue()
            assert expect in written, f"the {name} handler wrote no line with {expect!r}"
            assert_no_address(written, where=f"the {name} handler's output")


@pytest.fixture()
def shipped():
    capture = Shipped()
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.DEBUG)
    for handler in capture.handlers:
        root.addHandler(handler)
    try:
        yield capture
    finally:
        for handler in capture.handlers:
            root.removeHandler(handler)
        root.setLevel(level)


def _raise_with_address():
    raise ValueError(f"550 5.1.1 no such user {ADDRESS}")


# --------------------------------------------------------------------------
# (c) plain log calls, (d) a traceback -- the standard library
# --------------------------------------------------------------------------

class TestStandardLibraryRecords:
    def test_an_address_passed_as_an_argument(self, shipped):
        logging.getLogger("app.probe").error("could not reach %s today", ADDRESS)

        shipped.assert_clean(expect=f"could not reach {PLACEHOLDER} today")

    def test_an_address_already_in_the_message(self, shipped):
        logging.getLogger("app.probe").warning(f"Row 4: created lead {ADDRESS}")

        shipped.assert_clean(expect=f"Row 4: created lead {PLACEHOLDER}")

    def test_an_exception_passed_as_an_argument(self, shipped):
        """`logger.error("... FAILED: %s", exc)` -- the commonest shape in app/."""
        logging.getLogger("app.probe").error(
            "send FAILED: %s", RuntimeError(f"relay refused {ADDRESS}"))

        shipped.assert_clean(expect=f"send FAILED: relay refused {PLACEHOLDER}")

    def test_named_arguments(self, shipped):
        """Celery logs a failed task as `"... raised unexpected: %(exc)s" % {...}`."""
        logging.getLogger("celery.app.trace").error(
            "Task %(name)s[%(id)s] raised unexpected: %(exc)s",
            {"name": "leadpilot.leads.source", "id": "t-1",
             "exc": repr(ValueError(f"duplicate {ADDRESS}"))})

        shipped.assert_clean(expect="Task leadpilot.leads.source[t-1] raised unexpected")

    def test_a_traceback(self, shipped):
        try:
            _raise_with_address()
        except ValueError:
            logging.getLogger("app.probe").exception("the import failed")

        shipped.assert_clean(expect="the import failed")
        written = shipped.text()
        assert "Traceback (most recent call last)" in written
        assert f"ValueError: 550 5.1.1 no such user {PLACEHOLDER}" in written
        assert "_raise_with_address" in written, "the frames are still there to debug with"

    def test_what_a_record_reports_about_itself(self, caplog):
        """The same text any other handler or formatter would be given."""
        with caplog.at_level(logging.DEBUG):
            try:
                _raise_with_address()
            except ValueError:
                logging.getLogger("app.probe").exception("failed for %s", ADDRESS)

        record = next(r for r in caplog.records if r.name == "app.probe")
        assert record.getMessage() == f"failed for {PLACEHOLDER}"
        assert_no_address(repr(record.args), where="record.args")
        assert record.exc_text and PLACEHOLDER in record.exc_text
        assert_no_address(record.exc_text, where="record.exc_text")
        assert_no_address(caplog.text, where="caplog.text")

    def test_an_address_in_a_request_line(self):
        """uvicorn's access formatter reads the record's ARGUMENTS, not its
        message, so they are cleaned when the record is made. A browser
        sends the @ of a query value as %40."""
        from uvicorn.logging import AccessFormatter

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(AccessFormatter(
            '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            use_colors=False))
        access = logging.getLogger("uvicorn.access")
        level = access.level
        access.addHandler(handler)
        access.setLevel(logging.INFO)
        try:
            for path in (f"/unsubscribe?email={ENCODED}&x=1", f"/find?email={ADDRESS}"):
                access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", path,
                            "1.1", 200)
        finally:
            access.removeHandler(handler)
            access.setLevel(level)

        written = stream.getvalue()
        assert f"GET /unsubscribe?email={PLACEHOLDER}&x=1 HTTP/1.1" in written
        assert f"GET /find?email={PLACEHOLDER} HTTP/1.1" in written
        assert_no_address(written, where="the access log")


# --------------------------------------------------------------------------
# (c) and (d) again -- structlog, as it is printed
# --------------------------------------------------------------------------

class TestStructlogEvents:
    """`get_logger` made inside the test prints to the stdout pytest is
    capturing, through the process's real processor chain."""

    def test_a_field_an_event_and_a_bound_value(self, capsys):
        log = get_logger("probe.structlog")

        log.info("lead_created", field=ADDRESS)
        log.bind(owner=ADDRESS).warning(f"could not reach {ADDRESS}")
        log.error("import_failed", rows=[{"email": ADDRESS, "n": 1}, (ADDRESS,)],
                  error=RuntimeError(f"refused {ADDRESS}"), raw=ADDRESS.encode())

        printed = capsys.readouterr().out
        assert "lead_created" in printed and "import_failed" in printed
        assert printed.count(PLACEHOLDER) >= 6
        assert_no_address(printed, where="structlog's printed output")

    def test_a_traceback(self, capsys):
        log = get_logger("probe.structlog")
        try:
            _raise_with_address()
        except ValueError:
            log.exception("import_failed")

        printed = capsys.readouterr().out
        assert "import_failed" in printed and "ValueError" in printed
        assert_no_address(printed, where="structlog's printed traceback")

    def test_a_context_variable(self, capsys):
        structlog.contextvars.bind_contextvars(requested_by=ADDRESS)
        try:
            get_logger("probe.structlog").info("request_started")
        finally:
            structlog.contextvars.unbind_contextvars("requested_by")

        printed = capsys.readouterr().out
        assert "request_started" in printed and PLACEHOLDER in printed
        assert_no_address(printed, where="structlog's printed output")

    def test_the_json_pipeline_configure_logging_builds(self, capsys):
        """`configure_logging` is the JSON set-up this module offers. Both
        kinds of line go through one formatter there."""
        saved = structlog.get_config()
        root = logging.getLogger()
        handlers, level = list(root.handlers), root.level
        try:
            app_logging.configure_logging("DEBUG")
            structlog.get_logger("probe.json").bind(owner=ADDRESS).info(
                "lead_created", field=ADDRESS)
            logging.getLogger("probe.json.stdlib").error("could not reach %s", ADDRESS)
            try:
                _raise_with_address()
            except ValueError:
                logging.getLogger("probe.json.stdlib").exception("the import failed")
                structlog.get_logger("probe.json").exception("import_failed")
        finally:
            root.handlers[:] = handlers
            root.setLevel(level)
            structlog.configure(**saved)

        printed = capsys.readouterr().out
        assert '"event": "lead_created"' in printed
        assert f'"event": "could not reach {PLACEHOLDER}"' in printed
        assert printed.count("Traceback (most recent call last)") == 2
        assert_no_address(printed, where="the JSON log")


# --------------------------------------------------------------------------
# (a) a database error through the real unhandled-exception handler
# --------------------------------------------------------------------------

def _sqlite_integrity_error() -> IntegrityError:
    """A REAL IntegrityError from an engine without `hide_parameters`: the
    worst case, with the statement's parameters in the message."""
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.execute(text("CREATE TABLE people (email TEXT PRIMARY KEY)"))
        connection.execute(text("INSERT INTO people (email) VALUES (:e)"), {"e": ADDRESS})
        try:
            connection.execute(text("INSERT INTO people (email) VALUES (:e)"),
                               {"e": ADDRESS})
        except IntegrityError as exc:
            assert ADDRESS in str(exc), "the premise: the parameters are in the text"
            return exc
    raise AssertionError("the duplicate insert was accepted")


def _postgres_integrity_error() -> IntegrityError:
    """What PostgreSQL answers, with `hide_parameters` ON: the parameters are
    gone and the SERVER's own DETAIL line still quotes the value."""
    exc = IntegrityError(
        "INSERT INTO users (email) VALUES (%(email)s)", {"email": ADDRESS},
        Exception('duplicate key value violates unique constraint "uq_users_email"\n'
                  f"DETAIL:  Key (email)=({ADDRESS}) already exists."),
        hide_parameters=True)
    assert ADDRESS in str(exc) and "[parameters" not in str(exc)
    return exc


def _postgres_data_error() -> DataError:
    return DataError(
        "INSERT INTO leads (email) VALUES (%(email)s)", {"email": ADDRESS},
        Exception(f'invalid input syntax for type uuid: "{ADDRESS}"'),
        hide_parameters=True)


DATABASE_ERRORS = {
    "sqlite-integrity-with-parameters": _sqlite_integrity_error,
    "postgres-integrity-detail-line": _postgres_integrity_error,
    "postgres-data-error": _postgres_data_error,
}


def _failing_client(make_error) -> TestClient:
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    app.add_exception_handler(Exception, errors.global_exception_handler)

    @app.post("/leads")
    def create_lead():
        raise make_error()

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("make_error", DATABASE_ERRORS.values(), ids=DATABASE_ERRORS.keys())
class TestAnUnhandledDatabaseError:
    def test_nothing_in_the_records_either_logger_holds(self, make_error, caplog):
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            response = _failing_client(make_error).post("/leads")

        assert response.status_code == 500
        assert_no_address(response.text, where="the 500 response")
        logged = [e for e in events if e["event"] == "unhandled_exception"]
        assert len(logged) == 1, "the failure is still logged"
        assert logged[0]["error_type"] in ("IntegrityError", "DataError")
        assert PLACEHOLDER in logged[0]["error"] and "Traceback" in logged[0]["traceback"]
        assert_no_address(repr(events), where="the structlog events")
        for record in caplog.records:
            assert_no_address(record.getMessage(), where="a caplog record")
            assert_no_address(record.exc_text or "", where="a caplog record's traceback")

    def test_nothing_in_what_is_written_out(self, make_error, shipped, capsys,
                                            monkeypatch):
        # A logger made now prints to the stdout pytest is capturing.
        monkeypatch.setattr(errors, "logger", get_logger("core.errors"))

        response = _failing_client(make_error).post("/leads")

        assert response.status_code == 500
        printed = capsys.readouterr().out
        assert "unhandled_exception" in printed and PLACEHOLDER in printed
        assert "Traceback (most recent call last)" in printed
        assert_no_address(printed, where="structlog's printed output")
        assert_no_address(shipped.text(), where="the standard library handlers' output")


# --------------------------------------------------------------------------
# (b) the Celery failure handler
# --------------------------------------------------------------------------

class _Rows:
    """Stands in for the session the handler writes its task_errors row with."""

    saved: list = []

    def add(self, row):
        self.saved.append(row)

    def commit(self):
        pass

    def close(self):
        pass


class TestTheCeleryFailureHandler:
    @pytest.fixture()
    def rows(self, monkeypatch):
        import app.core.database as database

        _Rows.saved = []
        monkeypatch.setattr(database, "SessionLocal", _Rows)
        return _Rows.saved

    def _fail(self):
        from app.workers import monitoring

        try:
            _raise_with_address()
        except ValueError as exc:
            import traceback

            monitoring._handle_task_failure(
                task_id="task-1", task_name="leadpilot.test.not_critical",
                args=("strategy-1",), kwargs={"lead_id": "lead-1"},
                exception=exc, tb_str=traceback.format_exc())

    def test_the_event_carries_no_address(self, rows, caplog):
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            self._fail()

        failed = [e for e in events if e["event"] == "celery_task_failed"]
        assert len(failed) == 1 and failed[0]["error_type"] == "ValueError"
        assert failed[0]["error_message"] == f"550 5.1.1 no such user {PLACEHOLDER}"
        assert_no_address(repr(events), where="the structlog events")

    def test_what_is_written_out_carries_no_address(self, rows, capsys, monkeypatch):
        from app.workers import monitoring

        monkeypatch.setattr(monitoring, "logger", get_logger("workers.monitoring"))

        self._fail()

        printed = capsys.readouterr().out
        assert "celery_task_failed" in printed and PLACEHOLDER in printed
        assert_no_address(printed, where="structlog's printed output")

    def test_the_stored_row_is_unchanged(self, rows):
        """Only the LOG line is cleaned. The task_errors row an administrator
        reads keeps the full text, as before."""
        self._fail()

        assert len(rows) == 1
        assert rows[0].error_message == f"550 5.1.1 no such user {ADDRESS}"
        assert ADDRESS in rows[0].traceback


# --------------------------------------------------------------------------
# The rule itself
# --------------------------------------------------------------------------

class TestWhatCountsAsAnAddress:
    @pytest.mark.parametrize("given,expected", [
        ("a@example.com", "[email]"),
        ("to=a.b+tag@mail.example.co.uk subject", "to=[email] subject"),
        ("Key (email)=(first_last@example.com) already exists.",
         "Key (email)=([email]) already exists."),
        ("<a@example.com>, 'b@example.org'; c@example.net.", "<[email]>, '[email]'; [email]."),
        ("/x?email=a%40example.com&next=1", "/x?email=[email]&next=1"),
        ("A@EXAMPLE.COM", "[email]"),
        ("mailto:a@example.com", "mailto:[email]"),
    ])
    def test_an_address_becomes_the_placeholder(self, given, expected):
        assert app_logging.redact(given) == expected

    @pytest.mark.parametrize("kept", [
        "rcpt:1a2b3c4d5e6f",
        "email sent provider=resend recipient=rcpt:0f9e8d7c6b5a message_id=prov-123",
        "no address here",
        "@property",
        "retry @ 5 minutes",
        "lead_id=3f2c user_id=77",
        "",
    ])
    def test_everything_else_is_left_alone(self, kept):
        assert app_logging.redact(kept) == kept

    def test_the_recipient_reference_survives_next_to_an_address(self):
        from app.services.email_sender import recipient_ref

        ref = recipient_ref(ADDRESS)
        assert app_logging.redact(f"failed for {ref} ({ADDRESS})") == \
            f"failed for {ref} ({PLACEHOLDER})"

    def test_bytes_and_containers(self):
        assert app_logging.redact(b"to=a@example.com") == b"to=[email]"
        assert app_logging.redact({"to": ["a@example.com", ("b@example.com", 3)],
                                   "a@example.com": None}) == \
            {"to": ["[email]", ("[email]", 3)], "[email]": None}

    def test_a_long_line_with_no_address_is_cheap_to_reject(self):
        """One bounded pattern: a megabyte of letters with a stray @ must not
        make the search quadratic. No clock is read -- an unbounded pattern
        does not finish this in the life of a test run."""
        blob = "a" * 1_000_000 + "@" + "b" * 1_000_000
        assert app_logging.redact(blob) == blob


# --------------------------------------------------------------------------
# (e) the step can never take a log call down
# --------------------------------------------------------------------------

class _Unprintable:
    def __repr__(self):
        raise RuntimeError("no repr")

    __str__ = __repr__


class TestItNeverRaises:
    @pytest.mark.parametrize("value", [
        None, 0, 3.5, True, b"\xff\xfe not text", bytearray(b"a@example.com"),
        object(), _Unprintable(), {"a": {"b": [None, b"x", {1, 2}]}}, [[[[[[[["deep"]]]]]]]],
        {None: 1, 2: "x", ("t",): "y"}, frozenset({"a@example.com"}), ValueError,
    ])
    def test_redact_passes_any_value_through(self, value):
        app_logging.redact(value)

    def test_a_structure_that_contains_itself(self):
        loop: dict = {"name": "x"}
        loop["self"] = loop
        rows: list = [loop]
        rows.append(rows)

        app_logging.redact(loop)
        app_logging.redact(rows)

    def test_structlog_events_with_awkward_values(self, capsys):
        loop: dict = {}
        loop["self"] = loop
        log = get_logger("probe.awkward")

        log.info("awkward", nothing=None, raw=b"\xff\xfe", number=7, nested={"a": [None]},
                 loop=loop, kind=ValueError, pair=(1, b"a@example.com"))
        log.info(None)
        log.info(b"bytes event a@example.com")
        log.info("")

        printed = capsys.readouterr().out
        assert "awkward" in printed and "a@example.com" not in printed

    def test_standard_library_records_with_awkward_values(self, shipped):
        probe = logging.getLogger("app.probe")

        probe.info("plain")
        probe.info(None)
        probe.info(b"bytes a@example.com")
        probe.info("%s %s %d", None, b"\xff", 7)
        probe.info("%(a)s", {"a": None})
        probe.info(ValueError("an exception as the message, a@example.com"))
        probe.info("100%% of %s", "a@example.com")
        probe.info("no arguments, a stray percent sign: 100% for a@example.com")

        written = shipped.streams["stdlib"].getvalue()
        assert "plain" in written and "a@example.com" not in written
        assert "100% for [email]" in written

    def test_a_record_that_cannot_be_formatted_fails_as_it_always_did(self):
        """Wrong arguments are the caller's bug; `logging` reports them from
        the handler and carries on. The record itself can still be made."""
        record = logging.getLogRecordFactory()(
            "app.probe", logging.INFO, __file__, 1, "%d items", ("a@example.com",), None)

        assert record.args == (PLACEHOLDER,)
        with pytest.raises(TypeError):
            record.getMessage()


# --------------------------------------------------------------------------
# Where it is installed
# --------------------------------------------------------------------------

class TestItIsInstalled:
    def test_in_this_process(self):
        assert app_logging.redaction_installed()
        assert logging.getLogRecordFactory() is app_logging.RedactedLogRecord

    def test_it_comes_back_if_something_replaces_the_record_factory(self):
        previous = logging.getLogRecordFactory()
        logging.setLogRecordFactory(logging.LogRecord)
        try:
            assert not app_logging.redaction_installed()
            get_logger("probe.reinstall")
            assert app_logging.redaction_installed()
        finally:
            logging.setLogRecordFactory(previous)

    @pytest.mark.parametrize("module", [
        "app.main",                  # the API (uvicorn)
        "app.workers.celery_app",    # the worker AND beat: neither imports a task module first
        "app.db.migrate",            # `python -m app.db.migrate`, before the API starts
    ])
    def test_every_process_gets_it_just_by_importing_its_entry_module(self, module):
        """A fresh interpreter, because in this one everything is imported
        already. The line is written the way that process would write it:
        a handler on the root logger, added after the import."""
        script = (
            "import logging, sys\n"
            f"import {module}\n"
            "logging.basicConfig(stream=sys.stdout, level=logging.INFO, force=True)\n"
            f"logging.getLogger('probe').error('probe line for %s', {ADDRESS!r})\n"
            "try:\n"
            f"    raise ValueError('no such user ' + {ADDRESS!r})\n"
            "except ValueError:\n"
            "    logging.getLogger('probe').exception('probe traceback')\n"
            "import structlog\n"
            f"structlog.get_logger('probe').info('probe_event', field={ADDRESS!r})\n"
        )
        result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=dict(os.environ),
                                capture_output=True, text=True, timeout=300)

        assert result.returncode == 0, result.stderr[-2000:]
        out = result.stdout + result.stderr
        assert f"probe line for {PLACEHOLDER}" in out
        assert f"ValueError: no such user {PLACEHOLDER}" in out
        assert "probe_event" in out
        assert_no_address(out, where=f"the output of a process that imported {module}")

    def test_the_developer_console_transport_is_the_one_exception(self):
        """It exists to SHOW a developer the mail, on its own logger, in
        development only, and is refused in production
        (tests/test_email_sender_logging.py TestTheConsoleTransport)."""
        from app.services import email_sender

        assert app_logging.UNREDACTED_LOGGERS == {email_sender.DEV_CONSOLE_LOGGER}
        record = logging.getLogRecordFactory()(
            email_sender.DEV_CONSOLE_LOGGER, logging.WARNING, __file__, 1,
            "EMAIL NOT SENT to=%s", (ADDRESS,), None)
        assert record.getMessage() == f"EMAIL NOT SENT to={ADDRESS}"


# --------------------------------------------------------------------------
# (f) the engines
# --------------------------------------------------------------------------

class TestEnginesHideStatementParameters:
    def test_the_application_engine(self):
        from app.db.base import engine

        assert engine.hide_parameters is True

    def test_every_engine_made_under_app(self):
        """Read as source: an engine made inside a function (the migration
        runner's) is not there to inspect until it runs."""
        missing = []
        for path in sorted(APP.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not (isinstance(node, ast.Call)
                        and getattr(node.func, "id", getattr(node.func, "attr", ""))
                        in ("create_engine", "create_async_engine")):
                    continue
                hidden = [k for k in node.keywords if k.arg == "hide_parameters"]
                if not (hidden and isinstance(hidden[0].value, ast.Constant)
                        and hidden[0].value.value is True):
                    missing.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        assert missing == [], f"create_engine without hide_parameters=True: {missing}"
