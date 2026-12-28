# No email address in a log line

**Status:** built 2026-12-04 on `claude/kind-darwin-kcax4y`; not merged, not deployed.
**Requirement (founder, 2026-12-04):** "fix it that no mail will Print on logs".
**Tests:** `tests/test_log_redaction.py`. **Setting:** none; it cannot be switched off.

## What was still wrong

The earlier pass changed the log calls: no call is handed something named like
an address (`tests/test_no_mail_in_logs.py`). That test says what it cannot see:
an address inside an exception's **text**. About two hundred call sites in
`app/` log `str(exc)`, `logger.exception(...)` or a traceback, and an exception
quotes what it choked on:

- PostgreSQL answers a duplicate with `DETAIL: Key (email)=(<address>) already
  exists.` That is the **server's** message. `hide_parameters=True` on the
  engine removes the statement's parameters from the error and leaves this line.
- An SMTP library names the refused recipient; a provider's reply repeats it.

`app/core/errors.py` (global_exception_handler) logged `error=str(exc)` and the
traceback for every unhandled error, so a failed insert printed the address.

## The rule, and where it is applied

Anything shaped like an email address is replaced with `[email]` in **every
line the process logs**, at the two places every line passes
(`app/core/logging.py`):

| Logger | Where | What it covers |
|---|---|---|
| standard library (`logging`) | `RedactedLogRecord`, set as the process's record factory | string arguments, the formatted message (an exception passed as an argument included), the formatted traceback. Whichever handler and formatter print the record (uvicorn's, Celery's, `logging.lastResort`) are given cleaned text |
| structlog (`get_logger`) | `RedactingRenderer`, wrapped round the last processor | the event, every field, bound context, context variables, and the rendered line itself, so a traceback or an object's repr is covered too |

It is installed when `app/core/logging.py` is imported (`install_redaction`),
and `get_logger` re-checks it. The three entry modules import it: `app/main.py`
(API), `app/workers/celery_app.py` (worker and beat) and `app/db/migrate.py`
(the migration run before the API starts). The test starts a fresh interpreter
for each and reads what it prints.

`app/core/errors.py` and `app/workers/monitoring.py` also clean the exception
text they log themselves, so the event is clean before it is rendered.

Both engines under `app/` set `hide_parameters=True` (`app/db/base.py` already
did; `app/db/migrate.py` now does).

## What counts as an address

One bounded pattern: up to 64 characters of letters, digits and `. _ % + -`,
then `@` (or `%40`, which is how a browser sends it in a query string), then a
domain with at least one dot. Bounded on purpose: an unbounded local part makes
the search quadratic on a long run of letters.

- Left alone: the keyed reference `rcpt:<hex>` (`email_sender.recipient_ref`),
  which holds no `@`; ids; anything with no `@`.
- Over-matches, by design: `user:password@host.example.com` in a connection
  string loses `password@host.example.com`; `name@1.2.3` is replaced.
- The step never raises. On any surprise the value is passed through and the
  rendered line is cleaned again as text.

## Two more things a database error prints

Added 2026-12-28, after an error in production printed an unsubscribe token and
a LinkedIn profile id. In the same two places:

| In the text | Becomes |
|---|---|
| the values in `Key (profile)=(...) already exists.`, `Failing row contains (...).` and `[parameters: ...]` | `[value]`; the column names stay |
| a sealed link token (`gAAAA...`), which lets whoever holds it unsubscribe that person | `[token]` |

A value that is an email address keeps the more telling `[email]`.

A value may hold line breaks and brackets, and the column can be an expression
(`Key (lower(name))=`). It is hidden up to the first ending that is surely one
(followed by nothing, or by the line PostgreSQL, SQLAlchemy or Python writes
next), else up to the last ending before the next error, and with no ending at
all up to the end of the text. In a rendered JSON line it never reaches past its
own string, so the other fields stay.

## Very long text

A text of more than 60,000 characters is cut before any pattern reads it, and a
rendered line at 480,000 (`app/core/logging.py` (MAX_TEXT)). It then ends in
`...[cut, <n> characters]`. The word at the cut goes too, because half an
address or half a token has no shape that a pattern knows; a database value that
was cut is hidden to its end. The database patterns read a text once from left
to right: 104,000 characters of repeated `Key (a)=(` took 23 seconds before.

## Decisions

- **The stored row is unchanged.** `task_errors.error_message` and `.traceback`
  keep the full text; only the log line is cleaned.
- **The developer console mail transport is the one exception**
  (`UNREDACTED_LOGGERS`). It exists to show a developer the mail, on its own
  non-propagating stdout logger, in development only, and is refused in
  production (`tests/test_email_sender_logging.py`).
- **`record.exc_info` is not altered.** The exception object stays as raised;
  its text is cleaned when it is formatted.

## What this does not cover

- **Anything else outside a database error:** phone numbers, people's names,
  company names, subjects, message bodies, tokens that are not sealed link
  tokens, postal addresses. Those rely on the
  call-site rule and `tests/test_no_mail_in_logs.py`.
- **A database value that itself holds the text of another database error**
  (`Key (x)=(` inside a name): a part of it can stay.
- **Output that does not go through a logger:** `print()`, an uncaught
  exception's traceback written by the interpreter, a `warnings` message.
  (In the Celery worker, stdout and stderr are redirected into logging, so
  there they are covered; in the API they are not.)
- **Lines written before `app/core/logging.py` is imported**, and processes that
  never import it: `app/worker_health.py`, scripts under `scripts/`.
- **Logs made outside the process:** the hosting platform's own request log
  records the URL as received. Three kinds of route can carry an address in the
  URL: `DELETE /admin/suppression-list/{email}`, and the free-text `search` /
  `q` query parameters (`GET /leads`, `GET /guardrails`, `GET /tutorials`).
  uvicorn's own access line for them is cleaned; the platform's is not.
- **Extra fields on a standard-library record** (`logger.info(..., extra={})`).
  No formatter in use prints them.
- **An address with a quote or a non-ASCII character in the local part** is
  cleaned from the first character the pattern accepts, so a fragment of the
  local part can remain. An address longer than 64 characters before the `@`
  keeps its first characters.
- **A library that replaces the record factory or reconfigures structlog** after
  start-up removes the step until the next `get_logger` call. Nothing in the
  installed stack does (checked: Celery, uvicorn, kombu, structlog, pytest).
- **Stored text:** `task_errors`, audit rows and error columns are not cleaned.
