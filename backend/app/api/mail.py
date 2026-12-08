"""Cold mail: draft, edit, send, log the send.

Every address here belongs to a real company found on the map, so nothing
leaves this machine on its own. The app drafts the mail; a person reads it,
decides, and sends it, one mail and one named recipient at a time.

A mail only leaves from the deal, from the mailbox of whoever presses Send,
through their own provider (`mailbox.py`). There is no shared sender, no bulk
send, and no way to log a mail sent somewhere else.

A deal gets three mails at most while nobody answers: the first one, then two
follow-ups as replies in the same thread, each written ahead and each sent by
a person on or after its planned day. After the last one comes the call. A
deal that moves past Contacted, because they answered, stops the follow-ups.
"""

import json
import os
import threading
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from .. import (after_push, config, mail_design, mailbox, outreach, settings_store,
               tracking, visibility)
from ..auth import current_user
from ..db import engine, get_session
from ..models import (AppSetting, Company, Contact, Deal, MailDraft, Mailbox, Note,
                      SentMail, User)
from ..outreach import draft_for, follow_up_for
from ..serializers import deal_mrr
from .deals import log_stage_event

router = APIRouter(prefix="/api", tags=["mail"])


def _utcnow():
    return datetime.utcnow()


def _contact_for(session: Session, company_id: int,
                 deal: Optional[Deal]) -> Optional[Contact]:
    """The deal's own contact wins; otherwise the company's primary one."""
    if deal is not None and deal.primary_contact_id:
        contact = session.get(Contact, deal.primary_contact_id)
        if contact is not None:
            return contact
    contacts = session.exec(
        select(Contact).where(Contact.company_id == company_id)).all()
    for contact in contacts:
        if contact.is_primary:
            return contact
    return contacts[0] if contacts else None


def _history(session: Session, deal_id: int) -> list:
    """What already went for this deal, oldest first."""
    return list(session.exec(select(SentMail).where(SentMail.deal_id == deal_id)
                             .order_by(SentMail.step, SentMail.sent_at)).all())


def _stopped(deal: Deal, draft: Optional[MailDraft]) -> bool:
    """A follow-up is for somebody who has not answered. Once the deal has
    moved past Contacted, there is nothing left to follow up."""
    return bool(draft and draft.step and draft.status == "draft"
                and deal.stage not in config.PRE_ENGAGEMENT_STAGES)


def _row(deal: Deal, company: Company, owner: Optional[User],
         contact: Optional[Contact], draft: Optional[MailDraft],
         history: Optional[list] = None) -> dict:
    return {
        "deal_id": deal.id,
        "company_id": company.id,
        "company": company.name,
        "city": company.city,
        "flag": settings_store.country_flag(company.country or ""),
        "segment": company.segment,
        "segment_short": config.SEGMENT_SHORT.get(company.segment or "", ""),
        "segment_color": config.SEGMENT_COLOR.get(company.segment or "", "#94a3b8"),
        "stage": deal.stage,
        "stage_label": config.STAGE_LABEL.get(deal.stage, deal.stage),
        "field_staff": company.field_staff,
        "current_tool": company.current_tool,
        "mrr": deal_mrr(deal),
        "owner": {"id": owner.id, "name": owner.name, "initials": owner.initials,
                  "color": owner.color} if owner else None,
        "to_name": (draft.to_name if draft else None) or (contact.name if contact else None),
        "to_email": (draft.to_email if draft else None) or (contact.email if contact else None),
        "subject": draft.subject if draft else "",
        "body": draft.body if draft else "",
        "status": draft.status if draft else "none",
        # What this mail should be written in, and what actually wrote it. A
        # Danish company sent an English mail by accident is the failure this
        # pair is here to make visible.
        "language": (company.language
                     or config.language_for(company.country, company.city)),
        "written_by": draft.written_by if draft else None,
        # True while the push that created this deal is still writing its
        # first mail, so the tab can say so instead of offering to write one.
        "preparing": after_push.preparing(deal.id) and not (draft and draft.subject),
        "edited": bool(draft.edited) if draft else False,
        "sent_at": draft.sent_at.isoformat() if draft and draft.sent_at else None,
        "sent_from": getattr(draft, "sent_from", None) if draft else None,
        "skipped_reason": draft.skipped_reason if draft else None,
        # Which of the three mails this is: 0 the first, then the follow-ups.
        "step": draft.step if draft else 0,
        "follow_ups": len(config.FOLLOW_UP_DAYS),
        "due_on": draft.due_on.isoformat() if draft and draft.due_on else None,
        "stopped": _stopped(deal, draft),
        "history": [{
            "step": sent.step, "subject": sent.subject, "body": sent.body,
            "to_email": sent.to_email, "sent_from": sent.sent_from,
            "sent_at": sent.sent_at.isoformat() if sent.sent_at else None,
        } for sent in (history or [])],
    }


def _language(company: Company) -> str:
    return company.language or config.language_for(company.country, company.city)


def _eligible(session: Session, user: User, mine: bool):
    deals = session.exec(select(Deal).where(Deal.stage.in_(config.MAIL_STAGES))).all()
    # A rep writes and sees mail for their own deals only, whatever was asked.
    if mine or not visibility.sees_all(user):
        deals = [d for d in deals if d.owner_id == user.id]
    companies = {c.id: c for c in session.exec(select(Company)).all()}
    users = {u.id: u for u in session.exec(select(User)).all()}
    drafts = {d.deal_id: d for d in session.exec(select(MailDraft)).all()}
    return deals, companies, users, drafts


@router.get("/mail")
def list_mail(scope: str = "team", segment: str = "", status: str = "",
              session: Session = Depends(get_session),
              user: User = Depends(current_user)):
    deals, companies, users, drafts = _eligible(session, user, scope == "mine")
    segments = {s for s in segment.split(",") if s}

    rows = []
    counts = {"none": 0, "draft": 0, "sent": 0, "skipped": 0}
    for deal in deals:
        company = companies.get(deal.company_id)
        if company is None:
            continue
        if segments and company.segment not in segments:
            continue
        draft = drafts.get(deal.id)
        counts[draft.status if draft else "none"] = \
            counts.get(draft.status if draft else "none", 0) + 1
        if status and (draft.status if draft else "none") != status:
            continue
        rows.append(_row(deal, company, users.get(deal.owner_id),
                         _contact_for(session, company.id, deal), draft))

    # No mailbox, no mail: those rows are shown but can never be sent, so they
    # sit at the bottom rather than at the top of a prospecting list.
    rows.sort(key=lambda r: (r["to_email"] is None, -r["mrr"]))
    # How a mail got written is kept in the row but never sent to the browser:
    # the rep's screen is about the prospect, not about our plumbing.
    return {
        "rows": rows,
        "counts": counts,
        "stages": [config.STAGE_LABEL.get(s, s) for s in config.MAIL_STAGES],
    }


def _compose(session: Session, deal: Deal, company: Company,
             user: Optional[User], draft: Optional[MailDraft]):
    """(subject, body, written_by, earlier, contact) for the mail this deal
    is at: the first one, or the follow-up the draft row has become."""
    contact = _contact_for(session, company.id, deal)
    owner = session.get(User, deal.owner_id) if deal.owner_id else user
    earlier = _history(session, deal.id) if draft is not None and draft.step else []
    if earlier:
        # Signed by whoever sent the first mail, to the address it went to:
        # a follow-up from somebody else reads as a different conversation.
        first = earlier[0]
        signer = session.get(User, first.sent_by_id) if first.sent_by_id else None
        subject, body, written_by = follow_up_for(
            company, deal, contact, signer or owner, draft.step,
            [(sent.step, sent.subject, sent.body) for sent in earlier])
    else:
        subject, body, written_by = draft_for(company, deal, contact, owner)
    return subject, body, written_by, earlier, contact


def _write_draft(session: Session, deal: Deal, company: Company,
                 user: User, force: bool) -> MailDraft:
    draft = session.exec(
        select(MailDraft).where(MailDraft.deal_id == deal.id)).first()
    if draft is not None and draft.subject and not force:
        return draft

    subject, body, written_by, earlier, contact = _compose(
        session, deal, company, user, draft)

    if draft is None:
        draft = MailDraft(deal_id=deal.id, company_id=company.id)
        session.add(draft)
    if earlier:
        # The name stays as it was on the first mail; the address is where
        # that mail actually went.
        draft.to_email = earlier[0].to_email or (contact.email if contact else None)
    else:
        draft.to_name = contact.name if contact else None
        draft.to_email = contact.email if contact else None
    draft.subject = subject
    draft.body = body
    draft.written_by = written_by
    draft.edited = False
    if draft.status == "skipped":
        draft.status = "draft"
        draft.skipped_reason = None
    elif draft.status != "sent":
        draft.status = "draft"
    draft.updated_at = _utcnow()
    session.commit()
    session.refresh(draft)
    return draft


# ------------------------------------------------- the booking rule, once ---
# Drafts written before 2026-12-08 ask the prospect to answer with a day and an
# hour, or "could we take twenty minutes?", which comes to the same. Since then
# a prospect books through the button, always (outreach.BOOKING_RULE). The open
# drafts are written again once, in the background, by the model that wrote
# them. A draft a rep edited is theirs and stays, and a draft is only replaced
# by one Claude wrote: the plain template only speaks English.
REWRITE_KEY = "drafts_booking_rule_v1"


def rewrite_for_booking_once() -> None:
    threading.Thread(target=_rewrite_old_drafts, daemon=True,
                     name="rewrite-drafts").start()


def _rewrite_old_drafts() -> None:
    try:
        # The line between old and new drafts is the moment the rule first
        # started here, kept in the settings table, so a restart halfway does
        # not write the new ones over again.
        with Session(engine) as session:
            mark = session.get(AppSetting, REWRITE_KEY)
            if mark is None:
                mark = AppSetting(key=REWRITE_KEY, updated_at=_utcnow(), value=json.dumps(
                    {"before": _utcnow().isoformat(), "done": False}))
                session.add(mark)
                session.commit()
            state = json.loads(mark.value or "{}")
            if state.get("done") or "before" not in state:
                return
            before = datetime.fromisoformat(state["before"])
            deal_ids = [draft.deal_id for draft in session.exec(
                select(MailDraft).where(
                    MailDraft.status == "draft", MailDraft.edited == False,  # noqa: E712
                    MailDraft.subject != "", MailDraft.updated_at < before))]
        done = left = 0
        for deal_id in deal_ids:
            try:
                ok = _rewrite_one(deal_id)
            except Exception as error:  # noqa: BLE001 - the next one still gets its turn
                print("[mail] rewrite of deal %s: %s" % (deal_id, type(error).__name__))
                ok = False
            done += ok
            left += not ok
        if deal_ids:
            print("[mail] booking rule: %d drafts dealt with, %d left for the next start"
                  % (done, left))
        if not left:
            with Session(engine) as session:
                mark = session.get(AppSetting, REWRITE_KEY)
                state["done"] = True
                state["rewritten"] = done
                mark.value = json.dumps(state)
                mark.updated_at = _utcnow()
                session.add(mark)
                session.commit()
    except Exception as error:  # noqa: BLE001 - never worth a failed boot
        print("[mail] booking-rule rewrite stopped: " + type(error).__name__)


def _rewrite_one(deal_id: int) -> bool:
    """True when this draft needs nothing more: written again, or no longer an
    open, untouched draft. False when Claude could not write it, so the next
    start tries again."""
    with Session(engine) as session:
        draft = session.exec(select(MailDraft).where(MailDraft.deal_id == deal_id)).first()
        deal = session.get(Deal, deal_id)
        company = session.get(Company, deal.company_id) if deal else None
        if draft is None or company is None:
            return True
        if draft.status != "draft" or draft.edited or not draft.subject or _stopped(deal, draft):
            return True
        before = (draft.updated_at, draft.step)
        subject, body, written_by, _earlier, _contact = _compose(
            session, deal, company, None, draft)
        if written_by != "claude":
            return False
        # Somebody may have sent, edited or redrafted it while Claude wrote.
        session.refresh(draft)
        if (draft.updated_at, draft.step) != before or draft.status != "draft" or draft.edited:
            return True
        draft.subject = subject
        draft.body = body
        draft.written_by = written_by
        draft.updated_at = _utcnow()
        session.commit()
        return True


def _deal_and_company(session: Session, deal_id: int, user: User):
    deal = session.get(Deal, deal_id)
    if not visibility.own_deal(user, deal):
        raise visibility.not_yours("deal")
    company = session.get(Company, deal.company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="No such company")
    return deal, company


@router.get("/mail/selftest")
def selftest(session: Session = Depends(get_session),
             user: User = Depends(current_user)):
    """Whether Claude is actually writing these mails, and if not, why.

    The template drafter is the floor and it never fails, so a deployment with
    a missing or refused key looks exactly like a working one until somebody
    reads twelve mails and notices they are the same mail. This says so in one
    call. It never returns the key, only whether there is one and whether it
    looks like an Anthropic key at all.
    """
    key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    counts = {}
    for draft in session.exec(select(MailDraft)).all():
        counts[draft.written_by] = counts.get(draft.written_by, 0) + 1
    return {
        "ai_enabled": config.MAIL_AI_ENABLED,
        "key_present": bool(key),
        "key_looks_right": key.startswith("sk-ant-"),
        "key_length": len(key),
        "model": config.MAIL_MODEL,
        "last_fallback": outreach.last_fallback(),
        "drafts_by_writer": counts,
    }


@router.get("/mail/{deal_id}")
def one_mail(deal_id: int, session: Session = Depends(get_session),
             user: User = Depends(current_user)):
    """The cold mail of ONE deal, for the Mail tab inside the deal drawer.

    The queue screen is gone: a rep works a prospect, not a mail list, so the
    mail is fetched with the deal it belongs to. Returns the same row the list
    used to return, with status "none" when nothing has been written yet.
    """
    deal, company = _deal_and_company(session, deal_id, user)
    draft = session.exec(
        select(MailDraft).where(MailDraft.deal_id == deal_id)).first()
    return _row(deal, company, session.get(User, deal.owner_id) if deal.owner_id else None,
                _contact_for(session, company.id, deal), draft,
                _history(session, deal.id))


@router.post("/mail/{deal_id}/draft")
def draft_one(deal_id: int, session: Session = Depends(get_session),
              user: User = Depends(current_user)):
    deal, company = _deal_and_company(session, deal_id, user)
    draft = _write_draft(session, deal, company, user, force=True)
    return _row(deal, company, session.get(User, deal.owner_id) if deal.owner_id else None,
                _contact_for(session, company.id, deal), draft)


@router.post("/mail/draft-all")
def draft_all(scope: str = "team", session: Session = Depends(get_session),
              user: User = Depends(current_user)):
    deals, companies, _users, drafts = _eligible(session, user, scope == "mine")
    written = 0
    for deal in deals:
        company = companies.get(deal.company_id)
        if company is None:
            continue
        existing = drafts.get(deal.id)
        if existing is not None and existing.status in ("sent", "skipped"):
            continue
        if existing is not None and existing.subject:
            continue
        _write_draft(session, deal, company, user, force=False)
        written += 1
    return {"written": written}


class DraftPatch(BaseModel):
    subject: Optional[str] = None
    body: Optional[str] = None
    to_email: Optional[str] = None


@router.patch("/mail/{deal_id}")
def edit_draft(deal_id: int, payload: DraftPatch,
               session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    deal, company = _deal_and_company(session, deal_id, user)
    draft = session.exec(
        select(MailDraft).where(MailDraft.deal_id == deal.id)).first()
    if draft is None:
        raise HTTPException(status_code=404, detail="Nothing drafted yet")
    if draft.status == "sent":
        raise HTTPException(status_code=400, detail="That mail has already gone out")

    data = payload.dict(exclude_unset=True)
    for field in ("subject", "body", "to_email"):
        if field in data and data[field] is not None:
            setattr(draft, field, data[field])
    if "subject" in data or "body" in data:
        draft.edited = True
        draft.written_by = "rep"
    draft.updated_at = _utcnow()
    session.commit()
    session.refresh(draft)
    return _row(deal, company, session.get(User, deal.owner_id) if deal.owner_id else None,
                _contact_for(session, company.id, deal), draft)


def _plan_next(deal: Deal, sent_step: int) -> None:
    """After a mail: the next follow-up, or after the last one the call. A step
    the rep wrote themselves stays, as it does on a stage change."""
    current = (deal.next_action or "").strip()
    if current and current not in config.STANDARD_STEPS:
        return
    if sent_step < len(config.FOLLOW_UP_DAYS):
        deal.next_action = config.FOLLOW_UP_STEPS[sent_step]
        deal.next_action_date = date.today() + timedelta(days=config.FOLLOW_UP_DAYS[sent_step])
    else:
        deal.next_action = config.STAGE_NEXT_STEP["contacted"]["step"]
        deal.next_action_date = date.today() + timedelta(days=config.FOLLOW_UP_CALL_DAYS)


def _log_sent(session: Session, deal: Deal, draft: MailDraft, user: User,
              sent: dict) -> bool:
    """What the pipeline needs to know once a mail has gone: the mail is kept,
    the touch is on the deal, a lead that has been written to is contacted,
    and the next mail or the call is planned. Returns True when the draft row
    has become the next follow-up, which still has to be written."""
    now = _utcnow()
    step = draft.step or 0
    session.add(SentMail(
        deal_id=deal.id, step=step, to_email=draft.to_email,
        subject=draft.subject, body=draft.body, sent_at=now,
        sent_from=sent.get("from"), sent_by_id=user.id,
        provider_id=sent.get("id"), thread_id=sent.get("thread"),
        header_id=sent.get("header_id")))
    session.add(Note(
        deal_id=deal.id, user_id=user.id, kind="email",
        body=("Cold mail" if step == 0 else "Follow-up " + str(step)) + " sent"
             + (" from " + sent["from"] if sent.get("from") else "")
             + " to " + (draft.to_email or "the contact")
             + ': "' + draft.subject + '"',
    ))
    deal.last_touch_at = now
    deal.touch_count = (deal.touch_count or 0) + 1
    if deal.stage == "lead":
        log_stage_event(session, deal, deal.stage, "contacted", user.id)
        deal.stage = "contacted"
        deal.stage_changed_at = now

    # Nobody has answered yet as long as the deal is still at Contacted, so
    # the cadence goes on. Anywhere else (nurture, say) this was a one-off.
    more = (deal.stage in config.PRE_ENGAGEMENT_STAGES
            and step < len(config.FOLLOW_UP_DAYS))
    if deal.stage in config.PRE_ENGAGEMENT_STAGES:
        _plan_next(deal, step)
    if more:
        draft.step = step + 1
        draft.status = "draft"
        draft.subject = ""
        draft.body = ""
        draft.edited = False
        draft.due_on = date.today() + timedelta(days=config.FOLLOW_UP_DAYS[step])
        draft.sent_at = None
        draft.sent_from = None
        draft.sent_by_id = None
        draft.message_id = None
    else:
        draft.status = "sent"
        draft.sent_at = now
        draft.sent_from = sent.get("from")
        draft.sent_by_id = user.id
        draft.message_id = sent.get("id")
        draft.due_on = None
    draft.updated_at = now
    deal.updated_at = now
    session.commit()
    session.refresh(draft)
    return more


class SendIn(BaseModel):
    subject: Optional[str] = None
    body: Optional[str] = None


# Deals with a mail on its way out, so a second press of the button while the
# first is still talking to Google cannot send the same mail twice.
_sending = set()
_sending_lock = threading.Lock()


@router.post("/mail/{deal_id}/render")
def render_mail(deal_id: int, payload: SendIn,
                session: Session = Depends(get_session),
                user: User = Depends(current_user)):
    """The mail as the prospect will get it, from the text in the editor now
    and signed by whoever is looking: the person who would press Send. For the
    preview."""
    deal, company = _deal_and_company(session, deal_id, user)
    draft = session.exec(
        select(MailDraft).where(MailDraft.deal_id == deal.id)).first()
    subject = payload.subject if payload.subject is not None else (draft.subject if draft else "")
    body = payload.body if payload.body is not None else (draft.body if draft else "")
    box = session.get(Mailbox, user.id)
    address = box.email if box else user.email
    html, text, card = mail_design.render(session, user, address, subject, body,
                                          _language(company), deal.id)
    # In the preview a button opens in a new tab rather than inside the frame.
    html = html.replace("<head>", '<head><base target="_blank">', 1)
    contact = _contact_for(session, company.id, deal)
    return {"html": html, "text": text, "subject": subject,
            "buttons": card.get("buttons", []),
            "has_booking": bool(tracking.booking_page(user)),
            "from_name": card["name"], "from_address": address,
            "from_connected": box is not None,
            "to": (draft.to_email if draft and draft.to_email else
                   (contact.email if contact else None))}


class Refused(Exception):
    """Why a mail cannot go, in words for whoever asked it to."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def can_go(deal: Deal, draft: Optional[MailDraft], sender: User) -> None:
    """Everything that must hold before a mail leaves, whoever asks for it:
    somebody pressing Send now, an automatic follow-up later. Raises Refused."""
    if draft is None or not draft.subject:
        raise Refused("Nothing drafted yet")
    if draft.status == "sent":
        raise Refused("That mail has already gone out")
    if draft.status == "skipped":
        raise Refused("This one is marked as not to be written to. Draft it "
                      "again first.")
    if _stopped(deal, draft):
        raise Refused("This deal has moved past Contacted, so the follow-ups "
                      "stop here.")
    # A prospect books the call through the button under the mail, always, and
    # the text says so. Without a booking page there is no button, and the
    # mail would point at nothing.
    if not tracking.booking_page(sender):
        raise Refused("Add your booking page under Settings first: every mail "
                      "sends the prospect there to book the call.")


def deliver(session: Session, deal: Deal, company: Company, draft: MailDraft,
            sender: User) -> dict:
    """Sends the draft as it stands, from the sender's own mailbox, and does
    the bookkeeping after. The one way a mail leaves: the Send button takes
    it, and an automatic follow-up would take it too, so the checks in can_go
    and the cadence after a send are the same either way. Raises Refused."""
    can_go(deal, draft, sender)
    contact = _contact_for(session, company.id, deal)
    to = draft.to_email or (contact.email if contact else None)
    if not to:
        raise Refused("This prospect has no mailbox on file, so there is "
                      "nowhere to send it.")
    name = draft.to_name or (contact.name if contact else None)

    # The letter as it goes out: the text, signed by the sender.
    box = session.get(Mailbox, sender.id)
    html, text, _card = mail_design.render(
        session, sender, box.email if box else sender.email, draft.subject,
        draft.body, _language(company), deal.id)

    with _sending_lock:
        if deal.id in _sending:
            raise Refused("This mail is already being sent.", 409)
        _sending.add(deal.id)
    # A follow-up answers the first mail. Its Gmail thread only exists in the
    # mailbox that sent it, so another sender joins by Message-ID alone.
    first = None
    if draft.step:
        first = session.exec(select(SentMail).where(SentMail.deal_id == deal.id)
                             .order_by(SentMail.step, SentMail.sent_at)).first()
    same_box = bool(first and first.sent_by_id == sender.id and (
        box is None or not first.sent_from
        or first.sent_from.lower() == box.email.lower()))
    try:
        sent = mailbox.send(session, sender, to, name, draft.subject, text, html,
                            thread_id=first.thread_id if same_box else None,
                            reply_to_id=first.header_id if first else None)
    except mailbox.MailboxError as problem:
        raise Refused(str(problem))
    finally:
        with _sending_lock:
            _sending.discard(deal.id)

    draft.to_email = to
    if _log_sent(session, deal, draft, sender, sent):
        # The next follow-up is written now, in the background, so it is
        # ready on the day it is planned for.
        after_push.write_mail(deal.id, sender.id)
    return sent


@router.post("/mail/{deal_id}/send")
def send_mail(deal_id: int, payload: SendIn,
              session: Session = Depends(get_session),
              user: User = Depends(current_user)):
    """Sends this deal's mail from the mailbox of whoever pressed the button.

    Not from the deal's owner and not from a shared address: the person who
    reads it and decides it can go is the person it comes from. One mail, one
    press, one named recipient; there is no way to send several at once.
    """
    deal, company = _deal_and_company(session, deal_id, user)
    draft = session.exec(
        select(MailDraft).where(MailDraft.deal_id == deal.id)).first()
    try:
        can_go(deal, draft, user)

        # What is on the screen is what goes, including edits not saved yet.
        data = payload.dict(exclude_unset=True)
        changed = False
        for field in ("subject", "body"):
            value = data.get(field)
            if value is not None and value != getattr(draft, field):
                setattr(draft, field, value)
                changed = True
        if changed:
            draft.edited = True
            draft.written_by = "rep"
            draft.updated_at = _utcnow()
            session.commit()

        sent = deliver(session, deal, company, draft, user)
    except Refused as refused:
        raise HTTPException(status_code=refused.status, detail=str(refused))

    row = _row(deal, company, session.get(User, deal.owner_id) if deal.owner_id else None,
               _contact_for(session, company.id, deal), draft,
               _history(session, deal.id))
    row["sent_from"] = sent["from"]
    return row


class SkipIn(BaseModel):
    reason: Optional[str] = None


@router.post("/mail/{deal_id}/skip")
def skip(deal_id: int, payload: SkipIn, session: Session = Depends(get_session),
         user: User = Depends(current_user)):
    """Do not write to this one. Kept as a row rather than a deletion, so the
    next bulk draft does not quietly put it back on the list."""
    deal, company = _deal_and_company(session, deal_id, user)
    draft = session.exec(
        select(MailDraft).where(MailDraft.deal_id == deal.id)).first()
    if draft is None:
        draft = MailDraft(deal_id=deal.id, company_id=company.id)
        session.add(draft)
    draft.status = "skipped"
    draft.skipped_reason = payload.reason or "Not a fit"
    draft.updated_at = _utcnow()
    session.commit()
    session.refresh(draft)
    return _row(deal, company, session.get(User, deal.owner_id) if deal.owner_id else None,
                _contact_for(session, company.id, deal), draft)
