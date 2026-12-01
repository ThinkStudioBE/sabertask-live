"""Sending a cold mail from the mailbox of the person who pressed Send.

A prospect who gets a first mail from Lucas should get it from Lucas: his
address, his provider's servers, a copy in his Sent folder, and the reply
landing with him. A relay cannot do that. It sends from somebody else's
servers, the customer's domain tells receivers to quarantine exactly that, and
the relays that could be used forbid unsolicited mail in their terms.

So each user connects their own Google Workspace mailbox, once, and the
platform sends through it. The permission asked for is `gmail.send`: this code
can send as the user and can read nothing.

What is kept is the user's refresh token, encrypted with a key derived from
the session secret. It never leaves this module: the rest of the app only
learns that a mailbox is connected and which address it is.
"""
import base64
import hashlib
import hmac
import re
import secrets
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr
from typing import Optional
from urllib.parse import urlencode

import httpx
from sqlmodel import Session

from . import config
from .models import Mailbox, User

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
# Who they are, and permission to send. Not to read, not to label, not to
# delete: a sales tool has no business in anybody's inbox.
SCOPES = "openid email https://www.googleapis.com/auth/gmail.send"
STATE_MAX_AGE = 600
ADDRESS = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[A-Za-z]{2,}$")
# The name a contact gets when the company published a mailbox and no person.
# It is not a name, so it does not go in front of the address.
NOT_A_NAME = ("main contact",)


class MailboxError(Exception):
    """Something a person can act on, in words meant for that person."""

    def __init__(self, message: str, code: str = "failed"):
        super().__init__(message)
        self.code = code


def configured() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


def redirect_uri() -> str:
    return config.PUBLIC_URL.rstrip("/") + "/api/mailbox/callback"


# ----------------------------------------------------------- the secret ---

def _cipher():
    from cryptography.fernet import Fernet
    key = hashlib.sha256(("mailbox|" + config.SESSION_SECRET).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _seal(token: str) -> str:
    return _cipher().encrypt(token.encode()).decode()


def _open(sealed: str) -> str:
    try:
        return _cipher().decrypt(sealed.encode()).decode()
    except Exception:           # noqa: BLE001 - a rotated secret, or damage
        raise MailboxError("Your mailbox has to be connected again. Do that "
                           "under Settings.", "reconnect")


# ------------------------------------------------------------ the state ---
# Google sends the browser back with whatever `state` it was given. Signing
# the user into it means a link somebody else started cannot attach their
# mailbox to this user's account.

def make_state(user_id: int) -> str:
    payload = "%d.%d.%s" % (user_id, int(time.time()), secrets.token_urlsafe(8))
    mac = hmac.new((config.SESSION_SECRET + "|mailbox-state").encode(),
                   payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode((payload + "." + mac).encode()).decode()


def read_state(state: str, user_id: int) -> bool:
    try:
        raw = base64.urlsafe_b64decode(state.encode()).decode()
        owner, stamp, nonce, mac = raw.split(".")
    except Exception:           # noqa: BLE001
        return False
    payload = owner + "." + stamp + "." + nonce
    good = hmac.new((config.SESSION_SECRET + "|mailbox-state").encode(),
                    payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, mac):
        return False
    if not owner.isdigit() or int(owner) != user_id or not stamp.isdigit():
        return False
    return time.time() - int(stamp) <= STATE_MAX_AGE


# -------------------------------------------------------------- connect ---

def allowed(address: str, user: User) -> bool:
    """A mailbox on the company's own domain, or the very address the user
    signs in with."""
    address = (address or "").strip().lower()
    if "@" not in address:
        return False
    if address == (user.email or "").strip().lower():
        return True
    return address.rsplit("@", 1)[1] in config.MAILBOX_DOMAINS


def start_url(user: User) -> str:
    if not configured():
        raise MailboxError("Sending from your own mailbox is not set up on "
                           "this server yet.", "unavailable")
    query = {
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": SCOPES,
        # A refresh token, and asked for every time: without `consent` Google
        # hands one out only on the very first connection, and a user who
        # reconnects would come back without it.
        "access_type": "offline",
        "prompt": "consent",
        "state": make_state(user.id),
    }
    # Offer the right account first, when the user's own address is one that
    # may be connected.
    if allowed(user.email, user):
        query["login_hint"] = user.email
    return AUTH_URL + "?" + urlencode(query)


def _post(url: str, data: dict) -> httpx.Response:
    try:
        return httpx.post(url, data=data, timeout=20.0)
    except httpx.HTTPError as error:
        raise MailboxError("Could not reach Google: " + type(error).__name__)


def finish(session: Session, user: User, code: str) -> Mailbox:
    """Turns the code Google sent back into a connected mailbox."""
    if not configured():
        raise MailboxError("Not set up on this server.", "unavailable")
    response = _post(TOKEN_URL, {
        "code": code, "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri(), "grant_type": "authorization_code"})
    if response.status_code >= 400:
        raise MailboxError("Google did not accept the connection.")
    tokens = response.json()
    refresh, access = tokens.get("refresh_token"), tokens.get("access_token")
    if not refresh or not access:
        raise MailboxError("Google gave no lasting permission. Try again and "
                           "allow sending when it asks.", "no_permission")
    if "gmail.send" not in (tokens.get("scope") or ""):
        raise MailboxError("The permission to send was not ticked.",
                           "no_permission")
    try:
        who = httpx.get(USERINFO_URL, timeout=20.0,
                        headers={"Authorization": "Bearer " + access})
    except httpx.HTTPError as error:
        raise MailboxError("Could not reach Google: " + type(error).__name__)
    address = (who.json().get("email") or "").strip().lower() \
        if who.status_code < 400 else ""
    if not address:
        raise MailboxError("Google did not say which mailbox this is.")
    if not allowed(address, user):
        # Let go of what was just granted: it is not going to be used.
        _revoke(refresh)
        raise MailboxError("That is not a company mailbox.", "wrong_domain")

    box = session.get(Mailbox, user.id) or Mailbox(user_id=user.id, email=address,
                                                   refresh_token="")
    box.provider = "google"
    box.email = address
    box.refresh_token = _seal(refresh)
    box.connected_at = datetime.utcnow()
    box.last_error = None
    session.add(box)
    session.commit()
    session.refresh(box)
    return box


def _revoke(token: str) -> None:
    try:
        httpx.post(REVOKE_URL, params={"token": token}, timeout=10.0)
    except httpx.HTTPError:
        pass


def disconnect(session: Session, user: User) -> bool:
    box = session.get(Mailbox, user.id)
    if box is None:
        return False
    try:
        _revoke(_open(box.refresh_token))
    except MailboxError:
        pass
    session.delete(box)
    session.commit()
    return True


def status(session: Session, user: User) -> dict:
    """What the screens may know. Never the token."""
    box = session.get(Mailbox, user.id)
    return {
        "configured": configured(),
        "connected": box is not None,
        "email": box.email if box else None,
        "problem": box.last_error if box else None,
        "domains": config.MAILBOX_DOMAINS,
        # Whether this user's own sign-in address is one they could connect.
        "own_address": allowed(user.email, user),
    }


# ----------------------------------------------------------------- send ---

def _access_token(session: Session, box: Mailbox) -> str:
    response = _post(TOKEN_URL, {
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "refresh_token": _open(box.refresh_token),
        "grant_type": "refresh_token"})
    if response.status_code >= 400:
        try:
            reason = response.json().get("error", "")
        except ValueError:
            reason = ""
        if reason == "invalid_grant":
            # Withdrawn in the Google account, or the password changed.
            box.last_error = "The connection was withdrawn. Connect it again."
            session.add(box)
            session.commit()
            raise MailboxError("Your mailbox is no longer connected. Connect "
                               "it again under Settings.", "reconnect")
        raise MailboxError("Google refused the connection: " + (reason or
                           str(response.status_code)))
    token = response.json().get("access_token")
    if not token:
        raise MailboxError("Google gave no access to send.")
    return token


def compose(sender_name: str, sender: str, to_name: Optional[str], to: str,
            subject: str, body: str) -> str:
    """The message as Gmail wants it: one plain text mail, base64url."""
    message = EmailMessage()
    message["From"] = formataddr((sender_name or "", sender))
    name = (to_name or "").strip()
    message["To"] = formataddr((name, to)) \
        if name and name.lower() not in NOT_A_NAME else to
    message["Subject"] = " ".join((subject or "").split())
    message.set_content((body or "").replace("\r\n", "\n"), charset="utf-8")
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def send(session: Session, user: User, to: str, to_name: Optional[str],
         subject: str, body: str) -> dict:
    """Sends one mail as this user. Returns {"from", "id"}; raises
    MailboxError with a reason the user can read."""
    if not configured():
        raise MailboxError("Sending from your own mailbox is not set up on "
                           "this server yet.", "unavailable")
    box = session.get(Mailbox, user.id)
    if box is None:
        raise MailboxError("Connect your mailbox under Settings first, so "
                           "the mail leaves from your own address.", "connect")
    to = (to or "").strip()
    if not ADDRESS.match(to):
        raise MailboxError("There is no usable address to send this to.")
    if not (subject or "").strip() or not (body or "").strip():
        raise MailboxError("The mail has no subject or no text yet.")

    token = _access_token(session, box)
    raw = compose(user.name, box.email, to_name, to, subject, body)
    try:
        response = httpx.post(SEND_URL, json={"raw": raw}, timeout=30.0,
                              headers={"Authorization": "Bearer " + token})
    except httpx.HTTPError as error:
        # Whether it left is not known. Saying so beats guessing either way.
        raise MailboxError("The connection to Google broke while sending ("
                           + type(error).__name__ + "). Check your Sent "
                           "folder before sending it again.")
    if response.status_code >= 400:
        try:
            reason = response.json().get("error", {}).get("message", "")
        except (ValueError, AttributeError):
            reason = ""
        box.last_error = (reason or "Google refused the mail")[:200]
        session.add(box)
        session.commit()
        if response.status_code in (401, 403):
            raise MailboxError("Google did not let this mailbox send: "
                               + (reason or "permission refused")
                               + ". Connect it again under Settings.", "reconnect")
        raise MailboxError("Google refused the mail: " + (reason or
                           str(response.status_code)))
    box.last_sent_at = datetime.utcnow()
    box.last_error = None
    session.add(box)
    session.commit()
    return {"from": box.email, "id": response.json().get("id")}
