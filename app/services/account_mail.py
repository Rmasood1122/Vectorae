"""Layout of the service emails Vectorae sends its OWN customers about something
they did (docs/features/mailbox-planner.md). Transport is
app/services/email_sender.py, as for every system email.
"""
from __future__ import annotations

import html as _html

from app.config import settings


def one_line(value: object, limit: int = 150) -> str:
    """Safe in a subject line: printable, single-line, bounded."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())[:limit]


def compose(*, subject: str, name: str | None, intro: list[str],
            sections: list[tuple[str, list[str]]], button: tuple[str, str],
            footer: str) -> tuple[str, str, str]:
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
    html.append("</p></body></html>")
    return one_line(subject), "".join(html), "\n".join(text) + "\n"
