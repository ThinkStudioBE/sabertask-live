"""Outgoing mail over Resend's HTTPS API.

One key, no SMTP: Render's free plan blocks outbound 587, so an SMTP sender
looks configured and then quietly never delivers.

It raises rather than returning a flag. Everything sent from here is somebody
pressing a button about one named person, so "did it leave" is the only answer
worth having, and the message is written to be read by the person who pressed
it rather than by a log.
"""

from typing import Optional

import httpx

from . import config


class MailError(Exception):
    """Delivery failed, in words meant for a person."""


def configured() -> bool:
    return bool(config.RESEND_API_KEY)


def sender() -> str:
    """Who the mail says it is from, always with a name in front.

    A bare address is a valid sender, and an inbox then shows the part before
    the @ as the name: an invitation from hello@ arrives as a mail from
    "hello". So when MAIL_FROM is only an address, the app's name goes in
    front of it.
    """
    value = (config.MAIL_FROM or "").strip()
    if value and "<" not in value:
        return config.APP_NAME + " <" + value + ">"
    return value


def _reason(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return " ".join(response.text.split())[:200] or "no reason given"
    if isinstance(payload, dict):
        return str(payload.get("message") or payload.get("error") or payload)[:200]
    return str(payload)[:200]


def deliver(to: str, subject: str, text: str, html: Optional[str] = None,
            reply_to: Optional[str] = None) -> None:
    if not configured():
        raise MailError("This server cannot send mail yet: RESEND_API_KEY is "
                        "not set.")

    payload = {"from": sender(), "to": [to], "subject": subject, "text": text}
    if html:
        payload["html"] = html
    if reply_to:
        payload["reply_to"] = reply_to

    try:
        response = httpx.post(
            config.RESEND_ENDPOINT, json=payload, timeout=20.0,
            headers={"Authorization": "Bearer " + config.RESEND_API_KEY})
    except httpx.HTTPError as error:
        raise MailError("Could not reach the mail service: "
                        + type(error).__name__)

    if response.status_code == 401:
        raise MailError("The mail service rejected our key. Check "
                        "RESEND_API_KEY.")
    if response.status_code == 403:
        # Nearly always an unverified sending domain, and Resend says which.
        raise MailError("The mail service refused to send as " + sender()
                        + ": " + _reason(response))
    if response.status_code >= 400:
        raise MailError("The mail service rejected " + to + ": "
                        + _reason(response))
