"""Layout, audience and opt-out for emails Vectorae sends its OWN customers
about the product (docs/features/product-updates.md).

Two classes, and the difference is legal, not cosmetic:
  service message   about something the person did (their mailbox plan was
                    saved). No opt-out.
  product news      feedback requests and product updates. Treated as
                    commercial under CAN-SPAM: a working opt-out link and the
                    postal address, and never sent to someone who opted out.
Transport is app/services/email_sender.py, as for every system email.
"""
from __future__ import annotations

import html as _html
import uuid
from datetime import datetime, timezone

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.config import settings
from app.core import crypto
from app.db.models import User

_PURPOSE = "product_mail_opt_out"


def eligible_clauses() -> tuple:
    """Accounts an email about the product may go to: proven address, not
    suspended, claimed by a person, and not opted out. Administrators get
    every update whatever their opt-out says: it is their own announcement."""
    return (User.email_verified.is_(True), User.is_suspended.is_(False),
            User.password_hash.is_not(None),
            or_(User.product_mail_opt_out_at.is_(None), User.is_admin.is_(True)))


def opt_out_link(user_id: uuid.UUID) -> str:
    token = crypto.encrypt_link_json({"u": str(user_id), "p": _PURPOSE})
    return f"{settings.recipient_link_base}/product-mail/unsubscribe/{token}"


def user_for_token(db: Session, token: str) -> User | None:
    """The account a link names, or None for anything invalid."""
    try:
        data = crypto.decrypt_link_json(token)
        if data.get("p") != _PURPOSE:
            return None
        return db.get(User, uuid.UUID(str(data["u"])))
    except Exception:  # noqa: BLE001 -- a bad token is an answer, not an error
        return None


def opt_out(db: Session, user: User) -> None:
    if user.product_mail_opt_out_at is None:
        user.product_mail_opt_out_at = datetime.now(timezone.utc)
        db.commit()


def one_line(value: object, limit: int = 150) -> str:
    """Safe in a subject line: printable, single-line, bounded."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())[:limit]


def compose(*, subject: str, name: str | None, intro: list[str],
            sections: list[tuple[str, list[str]]], button: tuple[str, str],
            footer: str, opt_out_url: str | None = None) -> tuple[str, str, str]:
    """(subject, html, text) from plain text; every value is escaped here."""
    app, esc = settings.app_name, _html.escape
    greeting = f"Hi {one_line(name, 80)}," if one_line(name, 80) else "Hi,"
    label, path = button
    url = settings.frontend_url.rstrip("/") + path
    text = [greeting, "", *intro, ""]
    html = ['<!doctype html><html><body style="font-family:system-ui,-apple-system,'
            'Segoe UI,Roboto,sans-serif;line-height:1.6;color:#111">',
            f"<p>{esc(greeting)}</p>", *(f"<p>{esc(line)}</p>" for line in intro)]
    for heading, lines in sections:
        text += [heading, *(f"- {line}" for line in lines), ""]
        html.append(f'<h3 style="margin:20px 0 6px">{esc(heading)}</h3><ul>'
                    + "".join(f"<li>{esc(line)}</li>" for line in lines) + "</ul>")
    text += [f"{label}: {url}", "", f"-- The {app} team", "", footer]
    html.append(f'<p style="margin:24px 0"><a href="{esc(url)}" style="background:#1d4ed8;'
                'color:#fff;padding:12px 20px;border-radius:8px;text-decoration:none">'
                f"{esc(label)}</a></p><p>&mdash; The {esc(app)} team</p>"
                f'<hr><p style="font-size:12px;color:#777">{esc(footer)}')
    if opt_out_url:
        text += [settings.sender_identity, f"Stop these emails: {opt_out_url}"]
        html.append(f"<br>{esc(settings.sender_identity)}<br>"
                    f'<a href="{esc(opt_out_url)}">Stop these emails</a>')
    html.append("</p></body></html>")
    return one_line(subject), "".join(html), "\n".join(text) + "\n"
