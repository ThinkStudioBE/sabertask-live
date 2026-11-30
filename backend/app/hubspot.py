"""The customer's own HubSpot, connected by the customer.

Nobody at Think Studio, who built this, ever signs in to the customer's CRM,
and nobody outside the customer's own HubSpot ever sees the key that connects
the two. That is the whole reason this is a private app token rather than an
OAuth app of ours: an OAuth app needs a client id and a secret that somebody
has to create and paste into a deployment, and whoever does that has seen
them. A private app is made inside the customer's own portal, in one screen,
and the token it hands out never has to pass through anybody else's hands.

What the customer does, once:

* HubSpot, Settings, Integrations, Private apps, Create a private app.
* Tick the scopes in SCOPES below, on the Scopes tab.
* Copy the token it shows and paste it into the Settings screen here.

What is stored is that token and the portal it belongs to. The token is the one
thing here that must never be logged, returned by an endpoint or shown on a
screen, so `status()` is deliberately a different shape from what is stored: a
token cannot leak by somebody adding a field to the wrong dictionary. The
screen gets the prefix and the length, which is enough for the customer to see
which token is loaded and worth nothing to anybody else.

A private app token does not expire and is not refreshed. It stops working when
the customer deletes the private app, which is their way of pulling the plug
and the one that really counts. `check()` is what notices.
"""

import time
from typing import Optional

import httpx

from . import settings_store

ACCOUNT_URL = "https://api.hubapi.com/account-info/v3/details"

SETTING_KEY = "hubspot"

# What the customer ticks when they create the private app. Read as well as
# write, because a prospect that is already in their CRM should be recognised
# rather than created a second time.
SCOPES = [
    "crm.objects.companies.read",
    "crm.objects.companies.write",
    "crm.objects.contacts.read",
    "crm.objects.contacts.write",
    "crm.objects.deals.read",
    "crm.objects.deals.write",
    # To create this integration's own fields in their portal, in their own
    # group, so a HubSpot user can see which values come from Sabertask and
    # which are theirs. Without these the sync still works; it simply has
    # nowhere to write the link back to the record here.
    "crm.schemas.companies.read",
    "crm.schemas.companies.write",
    "crm.schemas.deals.read",
    "crm.schemas.deals.write",
]

# HubSpot private app tokens look like pat-eu1-0a1b2c3d-... The prefix says
# which region the portal is in and is not a secret; the rest is.
TOKEN_PREFIXES = ("pat-",)
# Long enough to rule out a half-copied paste, short enough to let HubSpot
# lengthen the format without this refusing a valid token.
TOKEN_MIN_LENGTH = 30


class HubSpotError(Exception):
    """Something went wrong that the customer should read in plain words."""


# --------------------------------------------------------- what is stored ---

def _stored() -> dict:
    data = settings_store.get(SETTING_KEY)
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    settings_store.put(SETTING_KEY, data)


def configured() -> bool:
    """Whether this installation can connect at all.

    Always, now. Nothing has to be set up on our side before the customer can
    connect: the field is on the Settings screen and the token is theirs. The
    function stays because the frontend and the sync both ask, and a hosted
    installation that one day wants to switch this off has somewhere to say so.
    """
    return True


def connected() -> bool:
    return bool(_stored().get("token"))


def _fingerprint(token: str) -> str:
    """Enough to recognise a token, not enough to use one."""
    head = token[:11] if token.startswith("pat-") else token[:4]
    return head + "..." + " (" + str(len(token)) + " characters)"


def status() -> dict:
    """What a screen may know. Never the token."""
    data = _stored()
    return {
        "configured": True,
        "connected": bool(data.get("token")),
        "token_hint": data.get("token_hint"),
        "portal_id": data.get("portal_id"),
        "account": data.get("account"),
        "domain": data.get("domain"),
        "connected_at": data.get("connected_at"),
        "connected_by": data.get("connected_by"),
        "scopes": SCOPES,
        "last_error": data.get("last_error"),
        "sync_error": data.get("sync_error"),
    }


def disconnect() -> None:
    """Forget the portal here. The customer should also delete the private app
    inside HubSpot, under Settings, Integrations, Private apps, and that is the
    one that really counts: a token this app has forgotten still works."""
    _save({})


# ------------------------------------------------------------------ tokens ---

def access_token() -> str:
    data = _stored()
    token = data.get("token")
    if not token:
        raise HubSpotError("No HubSpot account is connected.")
    return token


def _account(token: str) -> dict:
    """Who we are connected to, for the screen."""
    try:
        response = httpx.get(ACCOUNT_URL, timeout=20.0,
                             headers={"Authorization": "Bearer " + token})
    except httpx.HTTPError as error:
        raise HubSpotError("HubSpot could not be reached: " + type(error).__name__)
    if response.status_code in (401, 403):
        raise HubSpotError("HubSpot refused this token. Check that it was "
                           "copied in full and that the private app still "
                           "exists.")
    if response.status_code >= 400:
        raise HubSpotError("HubSpot answered " + str(response.status_code)
                           + " when asked which account this token belongs to.")
    try:
        payload = response.json()
    except ValueError:
        raise HubSpotError("HubSpot's answer could not be read.")
    return {
        "portal_id": payload.get("portalId"),
        "account": payload.get("companyName") or payload.get("uiDomain"),
        "domain": payload.get("uiDomain"),
    }


def save_token(token: str, user_name: str = "") -> dict:
    """Store the customer's token, but only once HubSpot has accepted it.

    A token that is stored and does not work is worse than no token: every
    screen says connected and nothing arrives. So the round trip happens here,
    before anything is written, and a token HubSpot refuses is not kept.
    """
    token = (token or "").strip()
    if not token:
        raise HubSpotError("Paste the token from your private app first.")
    if " " in token or "\n" in token:
        raise HubSpotError("That looks like more than just the token. Paste "
                           "only the token itself.")
    if not token.startswith(TOKEN_PREFIXES) or len(token) < TOKEN_MIN_LENGTH:
        raise HubSpotError("That is not a HubSpot private app token. A token "
                           "starts with pat- and is copied from Settings, "
                           "Integrations, Private apps inside HubSpot.")

    account = _account(token)
    _save({
        "token": token,
        "token_hint": _fingerprint(token),
        "connected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "connected_by": user_name,
        **account,
    })
    return status()


def check() -> dict:
    """Ask HubSpot who we are, with the stored token. The button that proves a
    connection is alive rather than merely stored: a customer can delete the
    private app from their own side, and until somebody asks, both screens look
    identical."""
    token = access_token()
    try:
        account = _account(token)
    except HubSpotError as error:
        broken = dict(_stored())
        broken["last_error"] = str(error)[:200]
        _save(broken)
        raise
    data = _stored()
    data.update(account)
    data.pop("last_error", None)
    _save(data)
    return status()
