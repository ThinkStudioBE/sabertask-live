"""Connecting, and letting go of, a user's own mailbox.

The connection is a round trip through Google in the user's browser, so two
of these are pages rather than calls: one that sends the browser away and one
it comes back to. Both end on the Settings screen with a short code in the
address, never with an address or a reason in it.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse
from sqlmodel import Session

from .. import mailbox
from ..auth import current_user
from ..db import get_session
from ..models import User

router = APIRouter(prefix="/api")


def _back(code: str) -> RedirectResponse:
    return RedirectResponse("/?mailbox=" + code, status_code=302)


@router.get("/mailbox")
def mailbox_status(session: Session = Depends(get_session),
                   user: User = Depends(current_user)):
    return mailbox.status(session, user)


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
    return mailbox.status(session, user)
