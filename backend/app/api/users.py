"""The team: who has an account, and inviting the ones who do not yet.

Adding a colleague is a manager's job, so every route here but the two public
ones is behind `manager_only`. A rep can see the team on the Settings screen,
because knowing whose desk an industry sits on is the whole point of the desk
strip, but cannot change it.

Nobody is handed a password. A manager adds a name and a company address, and
the person chooses their own password through the link in the invitation. The
rules that decide whether that invitation can go out live in `invites.py`.
"""

from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from .. import config, invites, mailer
from ..auth import current_user, hash_password
from ..db import get_session
from ..models import User
from ..routing import rep_segments

router = APIRouter(prefix="/api", tags=["users"])

SEGMENT_KEYS = [s["key"] for s in config.SEGMENTS]
# Enough contrast between people that two avatars are never the same dot.
COLORS = ["#4f7aa0", "#7d6c9c", "#5d8a5a", "#a9864e", "#ab5f58", "#4462f8",
          "#3f7f7a", "#8a5f7d"]
MIN_PASSWORD = 10


def manager_only(user: User = Depends(current_user)) -> User:
    if user.role != "manager":
        raise HTTPException(
            status_code=403,
            detail="Only a manager can change the team.")
    return user


def initials_for(name: str) -> str:
    parts = [p for p in (name or "").replace("-", " ").split() if p]
    if not parts:
        return "??"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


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


def account_dict(user: User, claims=None) -> dict:
    """One row of the team list. Never the password hash, and never a token."""
    mine = rep_segments(user)
    return {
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
        "invited_at": user.invited_at.isoformat() if user.invited_at else None,
        "accepted_at": user.accepted_at.isoformat() if user.accepted_at else None,
        # Which of this person's industries somebody else also claims. routing
        # gives a lead to the first claimant, so this is the one mistake in the
        # team screen that quietly costs leads.
        "clashes": [config.SEGMENT_SHORT.get(k, k)
                    for k in mine if claims and len(claims.get(k, [])) > 1],
    }


def _claims(session: Session) -> dict:
    out = {}
    for user in session.exec(select(User)).all():
        if not user.active:
            continue
        for key in rep_segments(user):
            out.setdefault(key, []).append(user.id)
    return out


@router.get("/users")
def list_users(session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    rows = session.exec(select(User).order_by(User.id)).all()
    claims = _claims(session)
    return {
        "users": [account_dict(row, claims) for row in rows],
        "can_edit": user.role == "manager",
        "invite_domains": invites.domains(),
        "mail_ready": mailer.configured(),
        "mail_from": mailer.sender(),
        # What the test field starts out holding: the address of whoever is
        # looking at the screen.
        "me_email": user.email,
        "segments": [{"key": s["key"], "label": s["short"]} for s in config.SEGMENTS],
        # Industries with nobody on them: their leads arrive unassigned.
        "orphans": [config.SEGMENT_SHORT.get(k, k)
                    for k in SEGMENT_KEYS if k not in claims],
    }


class NewUser(BaseModel):
    name: str = ""
    email: str = ""
    title: str = ""
    role: str = "rep"
    segments: str = ""


@router.post("/users")
def add_user(payload: NewUser, session: Session = Depends(get_session),
             boss: User = Depends(manager_only)):
    name = (payload.name or "").strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Give them a name.")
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

    # The account exists before the invitation goes out, and holds a password
    # nobody has. If the mail then fails, what is left is an account somebody
    # can invite again rather than a half-created user.
    count = len(session.exec(select(User)).all())
    user = User(
        name=name, email=email, title=(payload.title or "").strip() or None,
        role=payload.role, segments=segments,
        password_hash=invites.unusable_password(),
        initials=initials_for(name), color=COLORS[count % len(COLORS)],
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    try:
        invites.send(session, user, boss)
    except invites.InviteError as error:
        return {"user": account_dict(user, _claims(session)),
                "invited": False, "problem": str(error)}
    user.invited_at = datetime.utcnow()
    session.add(user)
    session.commit()
    session.refresh(user)
    return {"user": account_dict(user, _claims(session)), "invited": True}


@router.post("/users/{user_id}/invite")
def resend(user_id: int, session: Session = Depends(get_session),
           boss: User = Depends(manager_only)):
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
    return {"user": account_dict(user, _claims(session)), "invited": True}


class MailTest(BaseModel):
    to: str = ""


@router.post("/users/mail-test")
def mail_test(payload: MailTest = MailTest(),
              session: Session = Depends(get_session),
              boss: User = Depends(manager_only)):
    """Prove the mail pipe. Creates nothing and changes no account.

    A deployment with no key, a wrong key or an unverified sending domain looks
    exactly like a working one until somebody invites a colleague who then
    never appears. This answers it in one click.

    The address defaults to the manager's own and can be typed over, because
    whoever is checking a deployment is not always reading the mailbox they
    signed in with. What keeps that from being a mail cannon is in invites.py:
    the mail carries no link that grants anything, it names who asked for it,
    and there is a floor on how often it can go out.
    """
    try:
        return {"sent": invites.send_test(boss, payload.to),
                "from": mailer.sender()}
    except invites.InviteError as error:
        raise HTTPException(status_code=400, detail=str(error))


class EditUser(BaseModel):
    name: Optional[str] = None
    title: Optional[str] = None
    role: Optional[str] = None
    segments: Optional[str] = None
    active: Optional[bool] = None


@router.patch("/users/{user_id}")
def edit_user(user_id: int, payload: EditUser,
              session: Session = Depends(get_session),
              boss: User = Depends(manager_only)):
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if payload.name is not None and payload.name.strip():
        user.name = payload.name.strip()
        user.initials = initials_for(user.name)
    if payload.title is not None:
        user.title = payload.title.strip() or None
    if payload.role is not None:
        if payload.role not in ("rep", "manager"):
            raise HTTPException(status_code=400, detail="A role is rep or manager.")
        user.role = payload.role
    if payload.segments is not None:
        user.segments = parse_segments(payload.segments)
    if payload.active is not None:
        if not payload.active and user.id == boss.id:
            raise HTTPException(
                status_code=400,
                detail="You would be switching off your own account.")
        if not payload.active and user.role == "manager":
            others = [u for u in session.exec(select(User)).all()
                      if u.active and u.role == "manager" and u.id != user.id]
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
    return {"user": account_dict(user, _claims(session))}


# ------------------------------------------------------- the public half ---

class Accept(BaseModel):
    token: str = ""
    password: str = ""


@router.get("/invite/check")
def check_invite(token: str = "", session: Session = Depends(get_session)):
    """What the invitation page asks before it draws a form: is this link still
    good, and whose is it. Deliberately says nothing about an account unless
    the signature checks out."""
    user = invites.read_token(session, token)
    if user is None:
        return {"ok": False}
    return {"ok": True, "name": user.name, "email": user.email,
            "min_password": MIN_PASSWORD}


@router.post("/invite/accept")
def accept_invite(payload: Accept, session: Session = Depends(get_session)):
    user = invites.read_token(session, payload.token)
    if user is None:
        raise HTTPException(
            status_code=400,
            detail="This link is not valid any more. It works once and runs "
                   "out after seven days, so ask for a new one.")
    password = payload.password or ""
    if len(password) < MIN_PASSWORD:
        raise HTTPException(
            status_code=400,
            detail="Use at least " + str(MIN_PASSWORD) + " characters.")
    user.password_hash = hash_password(password)
    user.accepted_at = datetime.utcnow()
    session.add(user)
    session.commit()
    # Every other link signed against the old hash is dead from here, this
    # one included.
    return {"ok": True, "email": user.email}
