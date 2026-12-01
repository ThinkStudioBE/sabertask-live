"""Connect, check and disconnect the customer's HubSpot.

The customer does all four from the Settings screen, with a token they created
in their own portal. Nothing here ever hands a token back to a browser: the
status is built by `hubspot.status()`, which is a different shape from what is
stored precisely so that cannot happen by accident.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session

from .. import hubspot, hubspot_sync
from ..auth import current_admin, current_user
from ..db import get_session
from ..models import User

router = APIRouter(prefix="/api", tags=["hubspot"])


@router.get("/hubspot")
def read_status(session: Session = Depends(get_session),
                user: User = Depends(current_user)):
    return hubspot.status()


class TokenIn(BaseModel):
    token: str = ""


@router.post("/hubspot/connect")
def connect(payload: TokenIn, session: Session = Depends(get_session),
            user: User = Depends(current_admin)):
    """The customer's private app token, checked against HubSpot and then kept.

    The token arrives once, in this one request, and is never sent back out.
    What the screen shows afterwards is which portal answered and the token's
    prefix and length, which is enough to recognise it and worth nothing to
    anybody else.
    """
    try:
        return hubspot.save_token(payload.token, user.name or "")
    except hubspot.HubSpotError as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.post("/hubspot/check")
def check(session: Session = Depends(get_session),
          user: User = Depends(current_admin)):
    """Ask HubSpot whether the stored connection still works. Stored is not the
    same as alive: a customer can delete the private app from their own side,
    and until somebody asks, both screens look identical."""
    try:
        return hubspot.check()
    except hubspot.HubSpotError as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.post("/hubspot/sync")
def sync(session: Session = Depends(get_session),
         user: User = Depends(current_admin)):
    """Everything here into their CRM in one go: prospects and clients both.

    Used once after connecting, and again whenever somebody wants to be sure
    the two are level. Day to day nobody presses this: a lead added to the
    pipeline and a deal that changes stage go across on their own.
    """
    try:
        return hubspot_sync.sync_all(session)
    except (hubspot_sync.SyncError, hubspot.HubSpotError) as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.post("/hubspot/disconnect")
def disconnect(session: Session = Depends(get_session),
               user: User = Depends(current_admin)):
    hubspot.disconnect()
    return hubspot.status()
