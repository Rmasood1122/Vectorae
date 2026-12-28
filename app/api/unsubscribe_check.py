"""GET /unsubscribe-check/{token}: can THIS service read this unsubscribe link?

The send path asks it before every email (app/services/unsubscribe_gate.py), and
a link domain is verified with it. It reads the token with the API's own keys and
does nothing else: no lookup, no change, and an answer that is the same for every
readable link. Not rate limited, because our own worker calls it once per email,
and there is nothing here to guess at: a token is authenticated ciphertext.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.services import sequence_engine as engine

router = APIRouter(tags=["unsubscribe"])

_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}


@router.get("/unsubscribe-check/{token}")
def check_unsubscribe_link(token: str) -> JSONResponse:
    try:
        engine.parse_unsubscribe_payload(token)
    except Exception:  # noqa: BLE001 -- unreadable for any reason is one answer
        return JSONResponse({"ok": False}, status_code=400, headers=_HEADERS)
    return JSONResponse({"ok": True}, headers=_HEADERS)
