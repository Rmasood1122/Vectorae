"""The path of a request as it may be written to a log.

A link in an email carries a token that acts for its recipient: whoever reads it
can unsubscribe them, or count as them. The routes that take one are logged by
their template, `/unsubscribe/{token}/confirm`, and every other path as it is.

Matched on the path and not on the route the request reached, so an address that
matched no route (an old API behind a new worker) is covered too. A new public
route with a token in its path belongs in _TOKEN_ROUTES;
tests/test_request_monitoring.py fails until it is there.
"""

from __future__ import annotations

import logging
import re

_TOKEN_ROUTES = ("unsubscribe", "unsubscribe-check", "product-mail/unsubscribe",
                 "optin/whatsapp", "public/roi", "t/c", "t/o")
_TOKEN_PATH = re.compile(rf"(/+(?:{'|'.join(_TOKEN_ROUTES)})/)([^/?]+)(.*)", re.DOTALL)


def loggable_path(path: str) -> str:
    """`path` (with or without its query), safe to log."""
    found = _TOKEN_PATH.fullmatch(path)
    if found is None:
        return path
    prefix, token, rest = found.groups()
    # The rest is the caller's text: only what a route of ours has is kept.
    ending = ".gif" if token.endswith(".gif") else ""
    if rest.partition("?")[0].rstrip("/") == "/confirm":
        ending += "/confirm"
    return f"{prefix}{{token}}{ending}"


class _LoggablePaths(logging.Filter):
    """uvicorn logs (client, method, path with query, version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) > 2 and isinstance(args[2], str):
            record.args = (*args[:2], loggable_path(args[2]), *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_LoggablePaths())
