"""Transactional email (password reset, email verification) through Resend's HTTP API.

Without RESEND_API_KEY (and EMAIL_FROM) the email is written to the server log instead, so every flow still
works in development: copy the link from the log. In production the body is never logged, because it can
contain a single-use link.
"""

from __future__ import annotations

import html
import logging

import httpx

from app.core.config import get_settings

log = logging.getLogger("venxr.email")

RESEND_URL = "https://api.resend.com/emails"


class EmailError(Exception):
    """Resend refused or couldn't be reached."""


def email_configured() -> bool:
    s = get_settings()
    return bool(s.resend_api_key and s.email_from)


def render(lines: list[str], button: tuple[str, str] | None, footer: str | None = None) -> tuple[str, str]:
    """Builds the (html, text) bodies from short plain paragraphs."""
    s = get_settings()
    brand = html.escape(s.company_name)
    foot = footer or f"You're receiving this because of activity on your {s.company_name} account."
    paragraphs = "".join(f'<p style="margin:0 0 12px">{html.escape(line)}</p>' for line in lines)
    button_html = ""
    if button:
        label, url = (html.escape(button[0]), html.escape(button[1]))
        button_html = (
            f'<tr><td style="padding:4px 28px 20px"><a href="{url}" style="display:inline-block;background:#111;'
            f'color:#fff;text-decoration:none;font-weight:600;padding:11px 18px;border-radius:9px">{label}</a>'
            f'<p style="margin:14px 0 0;font-size:12px;color:#666;word-break:break-all">'
            f"Or paste this link into your browser: {url}</p></td></tr>"
        )
    body = (
        '<!doctype html><html><body style="margin:0;background:#f6f6f6;font-family:-apple-system,Segoe UI,Inter,'
        'Arial,sans-serif;color:#111"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">'
        '<tr><td align="center" style="padding:32px 16px"><table role="presentation" width="100%" cellpadding="0" '
        'cellspacing="0" style="max-width:520px;background:#fff;border:1px solid #e6e6e6;border-radius:12px">'
        f'<tr><td style="padding:28px 28px 8px;font-size:18px;font-weight:700">{brand}</td></tr>'
        f'<tr><td style="padding:8px 28px 4px;font-size:15px;line-height:1.6">{paragraphs}</td></tr>'
        f"{button_html}"
        f'<tr><td style="padding:0 28px 26px;font-size:12px;color:#777;line-height:1.5">{html.escape(foot)}</td></tr>'
        "</table></td></tr></table></body></html>"
    )
    text = "\n".join([*lines, *(["", f"{button[0]}: {button[1]}"] if button else []), "", foot])
    return body, text


async def send_email(to: str, subject: str, lines: list[str], button: tuple[str, str] | None = None) -> None:
    """Sends one email. Raises EmailError if Resend refuses it."""
    s = get_settings()
    body, text = render(lines, button)
    if not email_configured():
        if s.is_prod:
            log.warning("email not sent (RESEND_API_KEY / EMAIL_FROM missing): %r", subject)
        else:
            log.info(
                "[email] (not sent: set RESEND_API_KEY and EMAIL_FROM)\n  to: %s\n  subject: %s\n  %s",
                to,
                subject,
                text.replace("\n", "\n  "),
            )
        return
    payload = {
        "from": s.email_from,
        "to": [to],
        "subject": subject,
        "html": body,
        "text": text,
        "reply_to": s.support_email,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
            res = await client.post(RESEND_URL, json=payload, headers={"authorization": f"Bearer {s.resend_api_key}"})
    except httpx.HTTPError as e:
        raise EmailError(f"Email service unreachable: {type(e).__name__}") from e
    if res.status_code >= 400:
        raise EmailError(f"Email failed ({res.status_code}): {res.text[:200]}")
