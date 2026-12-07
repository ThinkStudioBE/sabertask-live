"""The two buttons under a cold mail, and how a press on one is recognised.

Taken from Beacon Sales, where the same pair sits under every first mail. The
buttons do not link straight to the calendar and the site: they point at
/r/<kind>/<deal>/<signature>, which records that somebody pressed that button
for that deal and then sends them on. That is the one thing we learn. It is not
a tracking pixel and not open-rate tracking: a pixel fires when a mail program
decides to load an image, a button is pressed by a person.

Kept apart from `api/track.py`, which serves the links, so the mail layout can
build them without importing the pipeline.
"""
import hashlib
import hmac
from typing import Optional

from . import config

KINDS = ("book", "more")

# How the deal's activity describes a press.
LABELS = {
    "book": "pressed “Book a discovery call” in the mail",
    "more": "pressed “Discover more” in the mail",
}

# Security products open every link in a message before the recipient sees it.
# These are the ones that say so; the ones that pretend to be a browser are
# caught on the clock instead (CTA_GRACE_SECONDS, in api/track.py).
BOT_AGENTS = (
    "bot", "crawler", "spider", "preview", "scanner", "proofpoint", "barracuda",
    "mimecast", "symantec", "forcepoint", "safelinks", "urldefense", "slackbot",
    "whatsapp", "telegram", "discord", "curl", "wget", "python-requests",
    "headless", "phantom", "monitoring", "uptime", "validator", "fetcher",
)


def looks_automated(user_agent: str) -> bool:
    agent = (user_agent or "").lower().strip()
    if not agent:
        return True     # every real browser sends one
    return any(marker in agent for marker in BOT_AGENTS)


def sign(deal_id: int, kind: str, sender_id: Optional[int] = None) -> str:
    """A short signature tying one deal to one button, so a link cannot be
    forged into moving somebody else's deal. Signed rather than stored, so
    there is no table of tokens to keep in step with the deals."""
    payload = "cta:%s:%s" % (kind, deal_id)
    if sender_id:
        payload += ":%d" % sender_id
    digest = hmac.new(config.SESSION_SECRET.encode(), payload.encode(),
                      hashlib.sha256).hexdigest()
    return digest[:32]


def booking_page(sender) -> str:
    """Where this sender's booking button ends up: their own page, the house
    page, or nowhere (empty) when neither exists."""
    own = ((sender.booking_url if sender else None) or "").strip()
    return own or config.BOOKING_URL


def link_for(deal_id: Optional[int], kind: str, sender_id: Optional[int] = None,
             plain: Optional[str] = None) -> str:
    """The tracked URL for one button on one deal. Without a deal (a preview
    of a mail that belongs to nothing) it is the plain destination: a button
    that works beats one we can measure."""
    destination = plain or (config.DISCOVER_URL if kind == "more" else config.BOOKING_URL)
    base = (config.PUBLIC_URL or "").rstrip("/")
    if not deal_id or not base:
        return destination
    url = "%s/r/%s/%s/%s" % (base, kind, deal_id, sign(deal_id, kind, sender_id))
    return url + ("?from=%d" % sender_id if sender_id else "")


def buttons(deal_id: Optional[int], sender, language: str) -> list:
    """[(label, url, primary)] for the mail this sender sends on this deal.
    The booking button only when there is a calendar to open."""
    book_label, more_label = config.CTA_LABELS.get(language, config.CTA_LABELS["English"])
    out = []
    page = booking_page(sender)
    if page:
        out.append((book_label, link_for(deal_id, "book", sender.id if sender else None, page), True))
    out.append((more_label, link_for(deal_id, "more"), False))
    return out
