"""The team: who has an account, and inviting the ones who do not yet.

Adding a colleague is not a manager's job but the installation's, so every
route here except the listing and the two public ones is behind
`current_admin`. Everybody can read the team, because knowing whose desk an
industry sits on is the whole point of the desk strip; a manager sees the whole
floor without also holding the keys to it.

Nobody is handed a password. A manager adds a name and a company address, and
the person chooses their own password through the link in the invitation. The
rules that decide whether that invitation can go out live in `invites.py`.
"""

import os
import threading
import time
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from .. import booking, config, invites, mailer, settings_store
from ..auth import current_admin, current_user, hash_password, is_admin
from ..db import engine, get_session
from ..models import Mailbox, User
from ..routing import rep_regions, rep_segments

router = APIRouter(prefix="/api", tags=["users"])

SEGMENT_KEYS = [s["key"] for s in config.SEGMENTS]
# Enough contrast between people that two avatars are never the same dot.
COLORS = ["#4f7aa0", "#7d6c9c", "#5d8a5a", "#a9864e", "#ab5f58", "#4462f8",
          "#3f7f7a", "#8a5f7d"]
MIN_PASSWORD = 10


def initials_for(name: str) -> str:
    parts = [p for p in (name or "").replace("-", " ").split() if p]
    if not parts:
        return "??"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def parse_regions(raw: Optional[str]) -> Optional[str]:
    """Country codes, checked against the countries this installation actually
    searches. A region nobody searches is a region with no leads in it, which
    is a quiet way to give somebody an empty desk."""
    if raw is None:
        return None
    known = set(settings_store.country_codes())
    codes = [c.strip().upper() for c in raw.split(",") if c.strip()]
    wrong = [c for c in codes if c not in known]
    if wrong:
        raise HTTPException(
            status_code=400,
            detail="Not a country this installation searches: " + ", ".join(wrong))
    return ",".join(codes) or None


def parse_segments(raw: Optional[str]) -> Optional[str]:
    """Industry keys, checked against the catalogue rather than trusted: a typo
    creates somebody who claims an industry that does not exist and therefore
    never receives a lead."""
    if raw is None:
        return None
    keys = [k.strip().lower() for k in raw.split(",") if k.strip()]
    wrong = [k for k in keys if k not in SEGMENT_KEYS]
    if wrong:
        raise HTTPException(
            status_code=400,
            detail="Not an industry: " + ", ".join(wrong))
    return ",".join(keys) or None


def mailbox_state(user: User, box: Optional[Mailbox]) -> Optional[str]:
    """Whether this person can send cold mail from their own mailbox: "on",
    "broken" (connected once, Google refuses it now) or "off". None for an
    address that could never connect one, such as the Think Studio account,
    so the row does not nag about something that cannot be done."""
    if box is not None:
        return "broken" if box.last_error else "on"
    domain = (user.email or "").lower().rsplit("@", 1)[-1]
    return "off" if domain in config.MAILBOX_DOMAINS else None


def account_dict(user: User, claims=None, box: Optional[Mailbox] = None) -> dict:
    """One row of the team list. Never the password hash, and never a token."""
    mine = rep_segments(user)
    patch = rep_regions(user)
    return {
        "regions": patch,
        "region_labels": [settings_store.country_flag(c) + " "
                          + settings_store.country_label(c, c) for c in patch],
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "title": user.title,
        "role": user.role,
        "initials": user.initials or initials_for(user.name),
        "color": user.color,
        "active": user.active,
        "segments": mine,
        "segment_labels": [config.SEGMENT_SHORT.get(k, k) for k in mine],
        # Three states a screen has to tell apart: signed in at least once,
        # invited and still waiting, and never invited at all, which is what a
        # seeded desk looks like.
        "state": ("in" if user.accepted_at
                  else "invited" if user.invited_at else "no-invite"),
        # The desks this app ships with are @sabertask.local placeholders, so
        # they cannot be invited at all. Saying so on the row beats a button
        # that always answers with a refusal.
        "can_invite": invites.domain_allowed(user.email),
        "booking_url": user.booking_url or "",
        "needs_booking": booking.can_send(user) and not (user.booking_url or "").strip(),
        "invited_at": user.invited_at.isoformat() if user.invited_at else None,
        "accepted_at": user.accepted_at.isoformat() if user.accepted_at else None,
        # The address a cold mail leaves from, and whether it still works.
        # Only the address: the token never leaves the server.
        "mailbox": mailbox_state(user, box),
        "mailbox_email": box.email if box else None,
        "mailbox_problem": box.last_error if box else None,
        # Which of this person's countries somebody else covers too. Two
        # people on one region is not wrong, it just means the industries
        # decide between them, so this is said plainly rather than as a
        # warning: it is only a problem when neither of them claims the
        # industry a lead arrives in.
        "shared": [settings_store.country_label(c, c)
                   for c in patch if claims and len(claims.get(c, [])) > 1],
    }


def _claims(session: Session) -> dict:
    """Who covers which country."""
    out = {}
    for user in session.exec(select(User)).all():
        if not user.active:
            continue
        for code in rep_regions(user):
            out.setdefault(code, []).append(user.id)
    return out


class BookingIn(BaseModel):
    booking_url: str = ""


@router.patch("/me/booking")
def my_booking(payload: BookingIn, session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    """Everybody sets their own booking page; an admin can set anybody's
    through PATCH /users/{id}."""
    booking.save(session, user, payload.booking_url)
    return {"booking_url": user.booking_url or ""}


@router.get("/users")
def list_users(session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    rows = session.exec(select(User).order_by(User.id)).all()
    claims = _claims(session)
    boxes = {box.user_id: box for box in session.exec(select(Mailbox)).all()}
    return {
        "users": [account_dict(row, claims, boxes.get(row.id)) for row in rows],
        # Reading the team is for everybody: whose desk an industry sits on is
        # the point of the desk strip. Changing it is not a manager's job but
        # the installation's, which is a different thing and deliberately so.
        "can_edit": is_admin(user),
        "invite_domains": invites.domains(),
        "mail_ready": mailer.configured(),
        "mail_from": mailer.sender(),
        # Whether a draft will be written by Claude or by the plain template.
        # The difference is visible in the mails themselves, but only after
        # somebody has read a few and noticed they are all English and all
        # alike, which is late. It never returns the key, only whether there
        # is one.
        "drafter": ("claude" if (config.MAIL_AI_ENABLED
                                 and os.getenv("ANTHROPIC_API_KEY", "").strip())
                    else "template"),
        "drafter_model": config.MAIL_MODEL,
        "segments": [{"key": s["key"], "label": s["short"]} for s in config.SEGMENTS],
        "regions": [{"key": row["key"],
                     "label": row["flag"] + " " + row["label"]}
                    for row in settings_store.countries()],
        # Countries nobody covers. A lead found there lands on whoever adds it
        # rather than on a desk, which is survivable and worth seeing.
        "orphans": [settings_store.country_label(code, code)
                    for code in settings_store.country_codes()
                    if code not in claims],
    }


class NewUser(BaseModel):
    name: str = ""
    email: str = ""
    title: str = ""
    role: str = "rep"
    segments: str = ""
    regions: str = ""


@router.post("/users")
def add_user(payload: NewUser, session: Session = Depends(get_session),
             boss: User = Depends(current_admin)):
    name = (payload.name or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Give them a name.")
    # Not "admin": a new colleague is invited as a rep or a manager. Making
    # somebody an admin is a deliberate act on an account that already exists,
    # not a line in the dropdown you fill in while adding them.
    if payload.role not in ("rep", "manager"):
        raise HTTPException(status_code=400, detail="A role is rep or manager.")
    try:
        email = invites.check_address(payload.email)
    except invites.InviteError as error:
        raise HTTPException(status_code=400, detail=str(error))
    if session.exec(select(User).where(User.email == email)).first():
        raise HTTPException(status_code=400,
                            detail="That address already has an account.")
    segments = parse_segments(payload.segments)
    regions = parse_regions(payload.regions)

    # The account exists before the invitation goes out, and holds a password
    # nobody has. If the mail then fails, what is left is an account somebody
    # can invite again rather than a half-created user.
    count = len(session.exec(select(User)).all())
    user = User(
        name=name, email=email, title=(payload.title or "").strip() or None,
        role=payload.role, segments=segments, regions=regions,
        password_hash=invites.unusable_password(),
        initials=initials_for(name), color=COLORS[count % len(COLORS)],
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    try:
        invites.send(session, user, boss)
    except invites.InviteError as error:
        return {"user": account_dict(user, _claims(session), session.get(Mailbox, user.id)),
                "invited": False, "problem": str(error)}
    user.invited_at = datetime.utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return {"user": account_dict(user, _claims(session), session.get(Mailbox, user.id)), "invited": True}


@router.post("/users/{user_id}/invite")
def resend(user_id: int, session: Session = Depends(get_session),
           boss: User = Depends(current_admin)):
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if not user.active:
        raise HTTPException(status_code=400,
                            detail="That account is switched off. Turn it back "
                                   "on before inviting them again.")
    try:
        invites.check_address(user.email)
        invites.send(session, user, boss)
    except invites.InviteError as error:
        raise HTTPException(status_code=400, detail=str(error))
    user.invited_at = datetime.utcnow()
    # Re-inviting somebody who already set a password means they are starting
    # over, so the screen should stop saying they are in: the link they are
    # about to use replaces the password it was signed against.
    user.accepted_at = None
    session.add(user)
    session.commit()
    session.refresh(user)
    return {"user": account_dict(user, _claims(session), session.get(Mailbox, user.id)), "invited": True}


class EditUser(BaseModel):
    booking_url: Optional[str] = None
    name: Optional[str] = None
    title: Optional[str] = None
    role: Optional[str] = None
    segments: Optional[str] = None
    regions: Optional[str] = None
    active: Optional[bool] = None


@router.patch("/users/{user_id}")
def edit_user(user_id: int, payload: EditUser,
              session: Session = Depends(get_session),
              boss: User = Depends(current_admin)):
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if payload.name is not None and payload.name.strip():
        user.name = payload.name.strip()
        user.initials = initials_for(user.name)
    if payload.title is not None:
        user.title = payload.title.strip() or None
    if payload.booking_url is not None:
        booking.save(session, user, payload.booking_url)
    if payload.role is not None:
        if payload.role not in ("rep", "manager", "admin"):
            raise HTTPException(status_code=400,
                                detail="A role is rep, manager or admin.")
        user.role = payload.role
    if payload.segments is not None:
        user.segments = parse_segments(payload.segments)
    if payload.regions is not None:
        user.regions = parse_regions(payload.regions)
    if payload.active is not None:
        if not payload.active and user.id == boss.id:
            raise HTTPException(
                status_code=400,
                detail="You would be switching off your own account.")
        if not payload.active and user.role in ("manager", "admin"):
            others = [u for u in session.exec(select(User)).all()
                      if u.active and u.role in ("manager", "admin")
                      and u.id != user.id]
            if not others:
                raise HTTPException(
                    status_code=400,
                    detail="That is the last manager. Make somebody else a "
                           "manager first, or nobody can change the team.")
        # Switched off rather than deleted: their name is on deals, activities
        # and quotes, and a report that quietly loses a rep is a report nobody
        # can reconcile.
        user.active = payload.active
    session.add(user)
    session.commit()
    session.refresh(user)
    return {"user": account_dict(user, _claims(session), session.get(Mailbox, user.id))}


# ------------------------------------------------------- the public half ---

class Accept(BaseModel):
    token: str = ""
    password: str = ""


@router.get("/invite/check")
def check_invite(token: str = "", session: Session = Depends(get_session)):
    """What the invitation page asks before it draws a form: is this link still
    good, and whose is it. Deliberately says nothing about an account unless
    the signature checks out."""
    user, kind = invites.read_link(session, token)
    if user is None:
        return {"ok": False}
    return {"ok": True, "name": user.name, "email": user.email,
            "min_password": MIN_PASSWORD, "reset": kind == "reset"}


@router.post("/invite/accept")
def accept_invite(payload: Accept, session: Session = Depends(get_session)):
    user = invites.read_token(session, payload.token)
    if user is None:
        raise HTTPException(
            status_code=400,
            detail="This link is not valid any more. It works once and runs "
                   "out, so ask for a new one on the sign-in page.")
    password = payload.password or ""
    if len(password) < MIN_PASSWORD:
        raise HTTPException(
            status_code=400,
            detail="Use at least " + str(MIN_PASSWORD) + " characters.")
    first_time = user.accepted_at is None
    user.password_hash = hash_password(password)
    user.accepted_at = datetime.utcnow()
    session.add(user)
    if first_time:
        # Somebody new on the team makes their booking page like the rest did.
        booking.give_task(session, user)
    session.commit()
    # Every other link signed against the old hash is dead from here, this
    # one included.
    return {"ok": True, "email": user.email}


class Forgot(BaseModel):
    email: str = ""


# One reset mail per account per few minutes, kept in memory: a restart forgets
# it, which costs at most one extra mail. Without it the button is a way to
# fill somebody's inbox.
RESET_GAP = 5 * 60
_reset_sent = {}
_reset_lock = threading.Lock()


def _mail_reset(user_id: int) -> None:
    try:
        with Session(engine) as session:
            user = session.get(User, user_id)
            if user is not None and user.active:
                invites.send_reset(user)
    except Exception as error:      # noqa: BLE001 - nobody is waiting on this
        print("[reset] " + type(error).__name__ + ": " + str(error)[:160])


@router.post("/password/forgot")
def forgot_password(payload: Forgot, session: Session = Depends(get_session)):
    """A link to choose a new password, mailed to the account's own address.

    The answer is the same whether the address has an account or not, and the
    mail goes out after the answer, so neither the words nor the time it takes
    say who works here. Any domain: unlike an invitation this gives nobody new
    a way in, it only reaches a mailbox that already has one.
    """
    if not mailer.configured():
        raise HTTPException(
            status_code=503,
            detail="This server cannot send mail yet. Ask a manager to send "
                   "you a new link from Settings, Team.")
    email = invites.normalise(payload.email)
    user = session.exec(select(User).where(User.email == email)).first() \
        if "@" in email else None
    if user is not None and user.active:
        now = time.time()
        with _reset_lock:
            recent = now - _reset_sent.get(user.id, 0) < RESET_GAP
            if not recent:
                _reset_sent[user.id] = now
        if not recent:
            threading.Thread(target=_mail_reset, args=(user.id,),
                             name="reset-mail", daemon=True).start()
    return {"ok": True}
