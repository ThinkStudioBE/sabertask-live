"""Serving the two buttons under a cold mail (see `tracking.py`).

A press is written on the deal and moves it from Lead or Contacted to Engaged,
which is what that stage means here: they read the mail and did something on
purpose. Engaged also stops the follow-up mails, which is the point: somebody
who opened our calendar should be called, not sent "follow-up 2".

The redirect always happens, whatever else goes wrong. Somebody who pressed
"Book a discovery call" has to reach the calendar even if the signature is
stale or the deal is gone: losing the booking to protect a statistic would be
exactly the wrong way round.
"""
import hmac
import threading
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlmodel import Session, select

from .. import config, hubspot_sync
from ..auth import read_session_cookie
from ..db import engine, get_session
from ..models import Deal, Note, SentMail, User
from ..tracking import KINDS, LABELS, looks_automated, sign
from .deals import apply_standard_step, log_stage_event

router = APIRouter(tags=["track"])


@router.get("/r/{kind}/{deal_id}/{signature}")
def follow(kind: str, deal_id: int, signature: str, request: Request,
           sender_id: Optional[int] = Query(None, alias="from"),
           session: Session = Depends(get_session)):
    destination = config.DISCOVER_URL
    if kind == "book":
        sender = session.get(User, sender_id) if sender_id else None
        own = ((sender.booking_url if sender else None) or "").strip()
        destination = own or config.BOOKING_URL or config.DISCOVER_URL
    if kind not in KINDS:
        return RedirectResponse(config.DISCOVER_URL, status_code=302)
    try:
        if hmac.compare_digest(signature, sign(deal_id, kind, sender_id)):
            _record(session, deal_id, kind, request)
    except Exception as error:  # noqa: BLE001 - they still get where they were going
        session.rollback()
        print("[track] could not record a %s press on deal %s: %s"
              % (kind, deal_id, type(error).__name__))
    return RedirectResponse(destination, status_code=302)


def _record(session: Session, deal_id: int, kind: str, request: Request) -> None:
    deal = session.get(Deal, deal_id)
    if deal is None:
        return
    agent = request.headers.get("user-agent", "")
    if looks_automated(agent):
        return
    # One of us, signed in, trying the button in a preview or in their own Sent
    # folder. That is not the prospect.
    if read_session_cookie(request.cookies.get(config.SESSION_COOKIE)) is not None:
        return
    # A press needs a mail to have come from, and not one that left a moment
    # ago: scanners that pretend to be a browser give themselves away by when
    # they arrive.
    last = session.exec(select(SentMail.sent_at).where(SentMail.deal_id == deal.id)
                        .order_by(SentMail.sent_at.desc()).limit(1)).first()
    if last is None:
        return
    if (datetime.utcnow() - last).total_seconds() < config.CTA_GRACE_SECONDS:
        print("[track] ignored a %s press on deal %s right after the send (agent %r)"
              % (kind, deal.id, agent[:100]))
        return

    now = datetime.utcnow()
    # No user: the prospect did this, nobody here did.
    session.add(Note(deal_id=deal.id, user_id=None, kind="note",
                     body="They " + LABELS[kind] + "."))
    moved = deal.stage in config.PRE_ENGAGEMENT_STAGES
    if moved:
        log_stage_event(session, deal, deal.stage, "engaged", None)
        deal.stage = "engaged"
        deal.stage_changed_at = now
        apply_standard_step(deal, "engaged", {})
    deal.updated_at = now
    session.add(deal)
    session.commit()
    if moved:
        # Their CRM follows, as it does on any stage change, but not on the
        # prospect's time: the redirect does not wait for HubSpot.
        threading.Thread(target=_push, args=(deal.id,), daemon=True).start()


def _push(deal_id: int) -> None:
    try:
        with Session(engine) as session:
            deal = session.get(Deal, deal_id)
            if deal is not None:
                hubspot_sync.push_quietly(session, deal)
    except Exception as error:  # noqa: BLE001
        print("[track] HubSpot after a press: " + type(error).__name__)
