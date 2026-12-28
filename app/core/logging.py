"""
Structured logging for Vectorae.

Every log line is JSON with: timestamp, level, service, event, and context fields
(strategy_id, lead_id, user_id, duration_ms, error, request_id).

Uses structlog with the standard library logging backend so it integrates with
Celery's logging configuration without conflict.

Usage:
    from app.core.logging import get_logger

    logger = get_logger("api.strategies")
    logger.info("strategy_created", strategy_id=str(strategy.id), user_id=str(user.id))
    logger.error("pipeline_step_failed", step_no=5, error=str(e), duration_ms=142)
"""
from __future__ import annotations

import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar
from typing import Any

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

# ---------------------------------------------------------------------------
# Context variable: request_id bound for the duration of each HTTP request
# ---------------------------------------------------------------------------
_request_id_var: ContextVar[str] = ContextVar("request_id", default="")


def get_request_id() -> str:
    return _request_id_var.get() or ""


# ---------------------------------------------------------------------------
# No email address in any log line (docs/features/log-redaction.md)
# ---------------------------------------------------------------------------
# About two hundred call sites log an exception's text or a traceback, and an
# exception quotes what it choked on: PostgreSQL's "DETAIL: Key (email)=(...)
# already exists." (the SERVER's message -- `hide_parameters` does not remove
# it), an SMTP library's refused recipient, a provider's reply. Policing each
# call cannot hold, so the rule is applied where every line passes:
#
#   * the standard library: `RedactedLogRecord` is the process's record
#     factory, so whichever handler and formatter render a record (ours,
#     uvicorn's, Celery's, `logging.lastResort`) are given cleaned text;
#   * structlog: the LAST processor -- the one that renders -- is wrapped, so
#     the rendered line is cleaned whatever was in the event, the bound
#     context, the context variables or the exception.
#
# Installed when this module is imported, and re-checked by `get_logger`.

EMAIL_PLACEHOLDER = "[email]"

#: Loggers whose lines are NOT cleaned. One: the console mail transport, a
#: developer tool whose purpose is to show the mail, on its own
#: non-propagating stdout logger, in development only, refused in production
#: (app/services/email_sender.py DEV_CONSOLE_LOGGER; the name is repeated
#: here because that module imports this package, and
#: tests/test_log_redaction.py fails if the two differ).
UNREDACTED_LOGGERS: frozenset[str] = frozenset({"vectorae.dev.console_mail"})

# local part, "@" (or the "%40" a browser sends in a query string), domain
# with at least one dot. Every repeat is BOUNDED (64 is the longest local
# part an address may have, 63 the longest label): an unbounded local part
# makes the search quadratic on a long run of letters. A keyed reference
# (`rcpt:<hex>`, email_sender.recipient_ref) holds no "@" and never matches.
_EMAIL = r"[\w.%+\-]{1,64}(?:@|%40)[\w\-]{1,63}(?:\.[\w\-]{1,63}){1,8}"
_EMAIL_STR = re.compile(_EMAIL)
_EMAIL_BYTES = re.compile(_EMAIL.encode("ascii"))
_PLACEHOLDER_BYTES = EMAIL_PLACEHOLDER.encode("ascii")
_MAX_DEPTH = 8

# A database error quotes the row it refused, whatever the column holds (a
# LinkedIn profile, a name, a phone number): PostgreSQL's
#   DETAIL:  Key (lower(name))=(jane doe) already exists.
#   DETAIL:  Failing row contains (41, jane doe, null).
# and SQLAlchemy's own [parameters: ...] on an engine without hide_parameters.
# The column names stay, because they say what went wrong.
VALUE_PLACEHOLDER = "[value]"
_QUOTED = re.compile(r"(?P<key>Key \([^\n]{1,500}?\)=\()"
                     r"|(?P<row>Failing row contains \()|(?P<parameters>\[parameters: )")
#: What each value ends with, the bracket that closes it, and whether the ending
#: says so itself. A bare ")." or "]" can just as well stand inside the value.
_ENDINGS = {
    "key": (re.compile(r"\) (?:already exists|is not present|is still referenced"
                       r"|conflicts with)"), ")", True),
    "row": (re.compile(r"\)\."), ")", False),
    "parameters": (re.compile(r"\]"), "]", False),
}
#: What follows a value that is over: nothing, a line that PostgreSQL, SQLAlchemy
#: or Python writes next, or the quote after a line break that a repr() escaped.
_GOES_ON = re.compile(
    r"\s*\Z|(?:\\+n)+\\*['\"]\)(?=[\s\"]|\Z)"
    r"|(?:[^\S\n]*(?:\n|\\+n))+[^\S\n]*(?:\[SQL|\[parameters: |\(Background on |(?:CONTEXT|HINT|QUERY|STATEMENT|SCHEMA NAME):|The above exception"
    r"|During handling of|Traceback \(most)")
#: The quote that ends a string in JSON: one with no backslash of its own.
_STRING_END = re.compile(r'(?<!\\)(?:\\\\)*"')
#: What a cleaned value may still hold: placeholders and the marks around them.
_CLEANED = re.compile(r"(?:\[(?:email|token|value)\]|[\s,'\"(){}:]|null)*", re.ASCII)


def _hide_values(text: str, *, cut: bool, in_json: bool) -> str:
    """`text` without the values a database error quotes.

    A value may hold anything, line breaks and brackets too, so it runs to the
    first ending that is surely one, else to the last one before the next error,
    and with none it runs to the end of the text (in JSON: of the string).
    Hiding too much costs a word of the log; too little prints a person's data.
    `text` is read once from left to right, however many errors it holds."""
    marks = list(_QUOTED.finditer(text))
    parts, done, string_end = [], 0, -1
    for at, mark in enumerate(marks):
        start = mark.end()
        ending, bracket, sure = _ENDINGS[mark.lastgroup]
        if mark.start() < done or text.startswith(VALUE_PLACEHOLDER + bracket, start):
            continue                       # inside the last value, or cleaned before
        end = len(text)
        if in_json:
            if string_end < start:
                quote = _STRING_END.search(text, start)
                string_end = quote.end() - 1 if quote else end
            end = string_end
        look, over = start, None
        for following in range(at + 1, len(marks) + 1):
            edge = min(marks[following].start(), end) if following < len(marks) else end
            for found in ending.finditer(text, look, edge):
                over = found
                if not sure and _GOES_ON.match(text, found.end(), end):
                    break
            else:
                if cut and not sure and edge == end:
                    over = None            # the real ending may have been cut off
            if over is not None or edge == end:
                break
            look = edge
        stop = over.start() if over else end
        if over and _CLEANED.fullmatch(text, start, stop):
            continue                       # every line is cleaned twice
        parts += text[done:start], VALUE_PLACEHOLDER, "" if over else bracket
        done = stop
    return "".join(parts) + text[done:]


# A sealed link token (app/core/crypto.py) is the reader's right to act: anyone
# who has it can unsubscribe that person. Fernet starts every one with "gAAAA".
TOKEN_PLACEHOLDER = "[token]"
_TOKEN = re.compile(r"gAAAA[\w-]{20,}(?:=|%3D){0,2}")


# Characters. A longer text is cut before any pattern reads it: whoever can make
# us log a megabyte must not be able to keep the process busy with it. A rendered
# line may be longer, so that one long field does not cost the ones behind it.
MAX_TEXT = 60_000
MAX_LINE = 8 * MAX_TEXT


def _redact_str(value: str, *, limit: int = MAX_TEXT, in_json: bool = False) -> str:
    note = ""
    if len(value) > limit:
        note = f" ...[cut, {len(value)} characters]"
        # The unbroken run at the cut goes too: half an address or half a token
        # has no shape left that a pattern knows.
        kept = value[:limit - len(note)].rsplit(None, 1)
        value = kept[0] if len(kept) == 2 else ""
    if "@" in value or "%40" in value:
        value = _EMAIL_STR.sub(EMAIL_PLACEHOLDER, value)
    if "gAAAA" in value:
        value = _TOKEN.sub(TOKEN_PLACEHOLDER, value)
    if "Key (" in value or "Failing row" in value or "[parameters: " in value:
        value = _hide_values(value, cut=bool(note), in_json=in_json)
    return value + note


def _redact_line(line: str) -> str:
    """One rendered line. Its strings were cleaned before; this is for what the
    renderer made into text itself. Never raises, like `redact`."""
    try:
        return _redact_str(line, limit=MAX_LINE, in_json=line[:2] == '{"' and line[-1:] == "}")
    except Exception:  # noqa: BLE001 - see `redact`
        return line


def _redact(value: Any, depth: int) -> Any:
    kind = type(value)
    if kind is str:
        return _redact_str(value)
    if kind is bytes:
        if b"@" not in value and b"%40" not in value:
            return value
        return _EMAIL_BYTES.sub(_PLACEHOLDER_BYTES, value)
    if depth >= _MAX_DEPTH:
        return value
    if kind is dict:
        return {_redact(key, _MAX_DEPTH): _redact(item, depth + 1)
                for key, item in value.items()}
    if kind is list:
        return [_redact(item, depth + 1) for item in value]
    if kind is tuple:
        return tuple(_redact(item, depth + 1) for item in value)
    return value


def redact(value: Any) -> Any:
    """`value` with every email address replaced by `[email]`, every link token
    by `[token]` and every value a database error quotes by `[value]`.
    Text over MAX_TEXT characters is cut, and says so.

    Text and bytes are cleaned; a dict, list or tuple is copied with its
    strings cleaned (keys too), eight levels deep; anything else -- None, a
    number, an object, a subclass of those containers -- is returned as it
    is. Never raises: a logging step that throws takes the request or the
    task down with it, so on any surprise the value is returned unchanged
    (the rendered line is cleaned again afterwards, as text).
    """
    try:
        return _redact(value, 0)
    except Exception:  # noqa: BLE001 - see the docstring
        return value


class RedactedLogRecord(logging.LogRecord):
    """The standard library's record, giving out cleaned text.

    Three places hold what a formatter prints, and each is covered:
    string arguments (cleaned when the record is made, because uvicorn's
    access formatter reads `record.args` itself), the formatted message
    (`getMessage`, which is also where an exception passed as an argument
    becomes text) and the formatted traceback (`exc_text`, which every
    `logging.Formatter` stores on the record and then appends).
    `record.exc_info` -- the exception object -- is left alone.
    """

    def __init__(self, name, level, pathname, lineno, msg, args, exc_info,
                 func=None, sinfo=None, **kwargs):
        super().__init__(name, level, pathname, lineno, msg, args, exc_info,
                         func, sinfo, **kwargs)
        if name in UNREDACTED_LOGGERS:
            return
        if self.args:
            self.args = redact(self.args)
        elif type(self.msg) is str:
            # No arguments means no %-formatting will happen: safe to clean.
            self.msg = redact(self.msg)

    def getMessage(self) -> str:
        message = super().getMessage()
        if self.name in UNREDACTED_LOGGERS:
            return message
        # Our JSON formatter hands its finished line through here as well.
        return _redact_line(message)

    @property
    def exc_text(self) -> str | None:
        return redact(self.__dict__.get("exc_text"))

    @exc_text.setter
    def exc_text(self, value: str | None) -> None:
        self.__dict__["exc_text"] = value


class RedactingRenderer:
    """Wraps the last structlog processor: cleans the event going in and the
    rendered line coming out.

    Going in covers a renderer that does not return text (the hand-over to
    the standard library formatter passes the event dict on). Coming out
    covers everything the renderer itself turns into text: an exception
    object's repr, a formatted traceback, bytes.
    """

    def __init__(self, renderer: Any) -> None:
        self.renderer = renderer

    def __call__(self, logger: Any, method: str, event_dict: Any) -> Any:
        line = self.renderer(logger, method, redact(event_dict))
        return _redact_line(line) if type(line) is str else redact(line)


def redact_event(logger: Any, method: str, event_dict: Any) -> Any:
    """structlog processor: the event dict with its strings cleaned."""
    return redact(event_dict)


def redaction_installed() -> bool:
    processors = structlog.get_config()["processors"]
    return (logging.getLogRecordFactory() is RedactedLogRecord
            and bool(processors)
            and isinstance(processors[-1], (RedactingRenderer, structlog.testing.LogCapture)))


def install_redaction() -> None:
    """Make both loggers clean their lines. Safe to call any number of times.

    The structlog processor list is changed IN PLACE: a logger bound before
    this ran holds a reference to that very list, so replacing the list
    would leave every module-level logger on the old one.
    """
    if logging.getLogRecordFactory() is not RedactedLogRecord:
        logging.setLogRecordFactory(RedactedLogRecord)
    processors = structlog.get_config()["processors"]
    # LogCapture: a test is capturing events in memory; nothing is rendered.
    if processors and not isinstance(
            processors[-1], (RedactingRenderer, structlog.testing.LogCapture)):
        processors[-1] = RedactingRenderer(processors[-1])


# ---------------------------------------------------------------------------
# structlog configuration
# ---------------------------------------------------------------------------

def _add_request_id(logger: Any, method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """Inject the current request_id into every log record."""
    request_id = get_request_id()
    if request_id:
        event_dict["request_id"] = request_id
    return event_dict


def _order_keys(logger: Any, method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """
    Reorder keys so common fields appear first for readability in log viewers:
    timestamp → level → service → event → [context fields]
    """
    ordered: dict[str, Any] = {}
    priority = ["timestamp", "level", "service", "event", "request_id",
                "user_id", "strategy_id", "lead_id", "task_id", "task_name",
                "duration_ms", "error"]
    for key in priority:
        if key in event_dict:
            ordered[key] = event_dict.pop(key)
    ordered.update(event_dict)
    return ordered


def configure_logging(log_level: str = "INFO") -> None:
    """
    Call once at application startup (in app/main.py create_app()).
    Sets up structlog + stdlib logging with JSON output.
    """
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _add_request_id,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        # After format_exc_info, so the formatted traceback is cleaned too.
        redact_event,
        _order_keys,
    ]

    structlog.configure(
        processors=shared_processors + [
            RedactingRenderer(structlog.stdlib.ProcessorFormatter.wrap_for_formatter),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processor=RedactingRenderer(structlog.processors.JSONRenderer()),
        foreign_pre_chain=shared_processors,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    # Quiet noisy third-party loggers
    for noisy in ["httpx", "httpcore", "urllib3", "boto3", "botocore"]:
        logging.getLogger(noisy).setLevel(logging.WARNING)

    install_redaction()


def get_logger(service_name: str) -> structlog.stdlib.BoundLogger:
    """
    Return a structlog logger pre-bound with the service name.

    Example:
        logger = get_logger("pipeline.engine")
        logger.info("step_started", step_no=5, strategy_id="abc-123")
    """
    install_redaction()
    return structlog.get_logger(service_name).bind(service=service_name)


# ---------------------------------------------------------------------------
# FastAPI middleware: bind request_id per request
# ---------------------------------------------------------------------------

class RequestIDMiddleware(BaseHTTPMiddleware):
    """
    Generates (or propagates) a request_id for every incoming HTTP request.
    Binds it to the structlog context so all log lines for the request share it.
    Sets X-Request-ID response header.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        # Use incoming X-Request-ID if provided, otherwise generate a new one
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = _request_id_var.set(request_id)

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        try:
            response = await call_next(request)
        finally:
            _request_id_var.reset(token)
            structlog.contextvars.clear_contextvars()

        response.headers["X-Request-ID"] = request_id
        return response


# ---------------------------------------------------------------------------
# Celery task logging helpers
# ---------------------------------------------------------------------------

def bind_celery_task_context(
    task_id: str,
    task_name: str,
    strategy_id: str | None = None,
    user_id: str | None = None,
) -> None:
    """
    Call at the start of a Celery task to bind task context to structlog.
    All subsequent log lines within the task will include these fields.
    """
    ctx: dict[str, Any] = {"task_id": task_id, "task_name": task_name}
    if strategy_id:
        ctx["strategy_id"] = strategy_id
    if user_id:
        ctx["user_id"] = user_id
    structlog.contextvars.bind_contextvars(**ctx)


class TaskTimer:
    """Context manager that measures task duration and logs it on exit."""

    def __init__(self, logger: structlog.stdlib.BoundLogger, event: str, **extra: Any):
        self._logger = logger
        self._event = event
        self._extra = extra
        self._start: float = 0.0

    def __enter__(self) -> "TaskTimer":
        self._start = time.monotonic()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        duration_ms = int((time.monotonic() - self._start) * 1000)
        if exc_type is None:
            self._logger.info(
                f"{self._event}_completed",
                duration_ms=duration_ms,
                **self._extra,
            )
        else:
            self._logger.error(
                f"{self._event}_failed",
                duration_ms=duration_ms,
                error=str(exc_val),
                error_type=exc_type.__name__ if exc_type else None,
                **self._extra,
            )


install_redaction()
