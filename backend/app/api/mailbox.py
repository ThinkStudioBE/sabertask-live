"""Connecting, and letting go of, a user's own mailbox.

The connection is a round trip through Google in the user's browser, so two
of these are pages rather than calls: one that sends the browser away and one
it comes back to. Both end on the Settings screen with a short code in the
address, never with an address or a reason in it.
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from .. import mailbox
from ..auth import current_admin, current_user, is_admin
from ..db import get_session
from ..models import User

router = APIRouter(prefix="/api")


def _back(code: str) -> RedirectResponse:
    return RedirectResponse("/?mailbox=" + code, status_code=302)


def _status(session: Session, user: User) -> dict:
    return dict(mailbox.status(session, user), can_setup=is_admin(user))


@router.get("/mailbox")
def mailbox_status(session: Session = Depends(get_session),
                   user: User = Depends(current_user)):
    return _status(session, user)


class ClientIn(BaseModel):
    client_id: str = ""
    client_secret: str = ""


@router.post("/mailbox/setup")
def setup(payload: ClientIn, session: Session = Depends(get_session),
          boss: User = Depends(current_admin)):
    """The customer's own Google client, pasted by one of their admins. It is
    checked with Google before it is kept, and nothing here ever returns it."""
    try:
        mailbox.save_client(session, payload.client_id, payload.client_secret,
                            boss.name)
    except mailbox.MailboxError as problem:
        raise HTTPException(status_code=400, detail=str(problem))
    return _status(session, boss)


@router.post("/mailbox/setup/remove")
def setup_remove(session: Session = Depends(get_session),
                 boss: User = Depends(current_admin)):
    try:
        mailbox.remove_client(session)
    except mailbox.MailboxError as problem:
        raise HTTPException(status_code=400, detail=str(problem))
    return _status(session, boss)


@router.get("/mailbox/connect")
def connect(user: User = Depends(current_user)):
    try:
        return RedirectResponse(mailbox.start_url(user), status_code=302)
    except mailbox.MailboxError as error:
        return _back(error.code)


@router.get("/mailbox/callback")
def callback(code: str = "", state: str = "", error: str = "",
             session: Session = Depends(get_session),
             user: User = Depends(current_user)):
    if error or not code:
        # The user pressed Cancel on Google's screen, or it refused them.
        return _back("declined")
    if not mailbox.read_state(state, user.id):
        return _back("expired")
    try:
        mailbox.finish(session, user, code)
    except mailbox.MailboxError as problem:
        print("[mailbox] " + str(problem))
        return _back(problem.code)
    return _back("connected")


@router.post("/mailbox/disconnect")
def disconnect(session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    mailbox.disconnect(session, user)
    return _status(session, user)
