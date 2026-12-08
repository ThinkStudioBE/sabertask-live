"""Sending a cold mail from the mailbox of the person who pressed Send.

A prospect who gets a first mail from Lucas should get it from Lucas: his
address, his provider's servers, a copy in his Sent folder, and the reply
landing with him. A relay cannot do that. It sends from somebody else's
servers, the customer's domain tells receivers to quarantine exactly that, and
the relays that could be used forbid unsolicited mail in their terms.

So each user connects their own Google Workspace mailbox, once, and the
platform sends through it. The permissions asked for are `gmail.send` and
`gmail.metadata`: this code can send as the user, and can see who a mail is
from and its subject, so it can tell that a prospect answered before a
follow-up goes. It can never read the text of a mail.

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
from email.utils import formataddr, make_msgid
from typing import Optional
from urllib.parse import urlencode

import httpx
from sqlmodel import Session, select

from . import config, settings_store
from .models import Mailbox, User

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
# Who they are, permission to send, and permission to see the headers of a
# mail (from, to, subject, date), so a reply from a prospect can be noticed.
# Not the text, not to label, not to delete: a sales tool has no business
# reading anybody's mail. Asked for since 2026-12-08, for automatic follow-ups
# later (docs/automatic-follow-ups.md).
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
READ_SCOPE = "https://www.googleapis.com/auth/gmail.metadata"
SCOPES = "openid email " + SEND_SCOPE + " " + READ_SCOPE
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


# ------------------------------------------------- the customer's client ---
# Connecting a mailbox goes through an OAuth client, and that client belongs
# to the customer: made in their own Google Cloud, so the consent screen is
# theirs and only their people can use it. An admin of theirs pastes its two
# values on the Settings screen, the way they paste a HubSpot token. Nobody at
# Think Studio handles them: the secret is stored encrypted, and no endpoint
# and no screen ever gives either value back.
#
# The same two values may instead be set on the server (GOOGLE_CLIENT_ID and
# GOOGLE_CLIENT_SECRET). Those win, and the Settings screen then says so.
SETUP_KEY = "google_client"
ID_ENDING = ".apps.googleusercontent.com"


def _stored_client() -> dict:
    value = settings_store.get(SETUP_KEY, {})
    return value if isinstance(value, dict) else {}


def client_id() -> str:
    return config.GOOGLE_CLIENT_ID or str(_stored_client().get("client_id") or "")


def client_secret() -> str:
    if config.GOOGLE_CLIENT_SECRET:
        return config.GOOGLE_CLIENT_SECRET
    sealed = _stored_client().get("secret")
    if not sealed:
        return ""
    try:
        return _open(sealed)
    except MailboxError:
        # The session secret changed since it was stored. It has to be pasted
        # again; until then this is the same as not being set up.
        return ""


def configured() -> bool:
    return bool(client_id() and client_secret())


def setup_status() -> dict:
    """Who set the client up and when. Never the values."""
    if config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET:
        return {"source": "server", "set_by": None, "set_at": None}
    stored = _stored_client()
    if stored.get("client_id") and client_secret():
        return {"source": "settings", "set_by": stored.get("set_by"),
                "set_at": stored.get("set_at")}
    return {"source": None, "set_by": None, "set_at": None}


def _check_client(the_id: str, the_secret: str) -> None:
    """Asks Google whether these two belong together, by offering it a code
    that cannot be real. A real pair is told the code is bad; a wrong pair is
    told the client is. So a bad paste says so now, not when the first
    colleague presses Connect and lands on a Google error page."""
    response = _post(TOKEN_URL, {
        "code": "not-a-real-code", "client_id": the_id,
        "client_secret": the_secret, "redirect_uri": redirect_uri(),
        "grant_type": "authorization_code"})
    try:
        error = response.json().get("error", "")
    except ValueError:
        error = ""
    if error in ("invalid_client", "unauthorized_client", "deleted_client",
                 "disabled_client"):
        raise MailboxError("Google does not know this client ID and secret as "
                           "a pair. Copy both again from the same OAuth "
                           "client.", "bad_client")
    if error == "redirect_uri_mismatch":
        raise MailboxError("The client exists, but this address is not among "
                           "its authorised redirect URIs: " + redirect_uri(),
                           "bad_redirect")


def save_client(session: Session, the_id: str, the_secret: str,
                user_name: str = "") -> dict:
    """Stores the customer's OAuth client, once Google has recognised it."""
    the_id = (the_id or "").strip()
    the_secret = (the_secret or "").strip()
    if not the_id or not the_secret:
        raise MailboxError("Paste both the client ID and the client secret.")
    if any(c.isspace() for c in the_id + the_secret):
        raise MailboxError("That looks like more than just the two values. "
                           "Paste only the client ID and only the secret.")
    if not the_id.endswith(ID_ENDING):
        raise MailboxError("That is not a Google client ID. It ends in "
                           + ID_ENDING + ".")
    if len(the_secret) < 16:
        raise MailboxError("That is too short to be a client secret.")
    if config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET:
        raise MailboxError("The client is set on the server itself, and that "
                           "one is used. Remove it there first.")
    _check_client(the_id, the_secret)

    # Mailboxes connected through another client cannot be used with this
    # one: their permission was given to that client. They are let go, and
    # their owners connect again.
    previous = _stored_client().get("client_id")
    if previous and previous != the_id:
        for box in session.exec(select(Mailbox)).all():
            session.delete(box)
        session.commit()
    settings_store.put(SETUP_KEY, {
        "client_id": the_id, "secret": _seal(the_secret),
        "set_by": user_name,
        "set_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    return setup_status()


def remove_client(session: Session) -> dict:
    """Forgets the client and every mailbox connected through it."""
    for box in session.exec(select(Mailbox)).all():
        try:
            _revoke(_open(box.refresh_token))
        except MailboxError:
            pass
        session.delete(box)
    session.commit()
    settings_store.put(SETUP_KEY, {})
    return setup_status()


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
        "client_id": client_id(),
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
        "code": code, "client_id": client_id(),
        "client_secret": client_secret(),
        "redirect_uri": redirect_uri(), "grant_type": "authorization_code"})
    if response.status_code >= 400:
        raise MailboxError("Google did not accept the connection.")
    tokens = response.json()
    refresh, access = tokens.get("refresh_token"), tokens.get("access_token")
    if not refresh or not access:
        raise MailboxError("Google gave no lasting permission. Try again and "
                           "allow sending when it asks.", "no_permission")
    granted = (tokens.get("scope") or "").split()
    if SEND_SCOPE not in granted:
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
    # Seeing replies may be left unticked: sending still works, and Settings
    # asks to connect again.
    box.scopes = " ".join(granted)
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


def sees_replies(box: Optional[Mailbox]) -> bool:
    """Whether this mailbox granted the permission to see that a prospect
    answered. A mailbox connected before it was asked for has not."""
    return bool(box and box.scopes and READ_SCOPE in box.scopes.split())


def status(session: Session, user: User) -> dict:
    """What the screens may know. Never the token."""
    box = session.get(Mailbox, user.id)
    return {
        "configured": configured(),
        # Who set the Google client up, and where it has to send people back
        # to. Not the client itself.
        "setup": setup_status(),
        "redirect_uri": redirect_uri(),
        "connected": box is not None,
        "email": box.email if box else None,
        "problem": box.last_error if box else None,
        "sees_replies": sees_replies(box),
        "domains": config.MAILBOX_DOMAINS,
        # Whether this user's own sign-in address is one they could connect.
        "own_address": allowed(user.email, user),
        # Whether this account can send at all. Mail to prospects leaves from
        # a company mailbox, so an account that signs in from elsewhere (the
        # people who built this, say) is told to sign in as itself instead.
        "can_connect": configured() and _company_address(user.email),
    }


def _company_address(address: str) -> bool:
    address = (address or "").strip().lower()
    if not config.MAILBOX_DOMAINS:
        return "@" in address
    return "@" in address and address.rsplit("@", 1)[1] in config.MAILBOX_DOMAINS


# ----------------------------------------------------------------- send ---

def _access_token(session: Session, box: Mailbox) -> str:
    response = _post(TOKEN_URL, {
        "client_id": client_id(),
        "client_secret": client_secret(),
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
            subject: str, body: str, html: Optional[str] = None,
            header_id: Optional[str] = None,
            reply_to_id: Optional[str] = None) -> str:
    """The message as Gmail wants it, base64url: the plain text, and the
    designed version beside it when there is one, so a mail program that shows
    no HTML still gets the whole letter.

    `reply_to_id` is the Message-ID of the mail this one follows up, so the
    prospect's mail program shows the follow-up under the first mail."""
    message = EmailMessage()
    if header_id:
        message["Message-ID"] = header_id
    if reply_to_id:
        message["In-Reply-To"] = reply_to_id
        message["References"] = reply_to_id
    message["From"] = formataddr((sender_name or "", sender))
    name = (to_name or "").strip()
    message["To"] = formataddr((name, to)) \
        if name and name.lower() not in NOT_A_NAME else to
    message["Subject"] = " ".join((subject or "").split())
    message.set_content((body or "").replace("\r\n", "\n"), charset="utf-8")
    if html:
        message.add_alternative(html, subtype="html", charset="utf-8")
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def send(session: Session, user: User, to: str, to_name: Optional[str],
         subject: str, body: str, html: Optional[str] = None,
         thread_id: Optional[str] = None,
         reply_to_id: Optional[str] = None) -> dict:
    """Sends one mail as this user. Returns {"from", "id", "thread",
    "header_id"}; raises MailboxError with a reason the user can read.

    A follow-up passes the first mail's Gmail thread and Message-ID, so it
    lands in the same conversation in the rep's Sent folder and, as a reply,
    under the first mail at the other end too."""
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
    domain = box.email.rsplit("@", 1)[-1] if "@" in box.email else None
    header_id = make_msgid(domain=domain)
    raw = compose(user.name, box.email, to_name, to, subject, body, html,
                  header_id=header_id, reply_to_id=reply_to_id)
    request = {"raw": raw}
    if thread_id:
        request["threadId"] = thread_id
    try:
        response = httpx.post(SEND_URL, json=request, timeout=30.0,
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
    answer = response.json()
    return {"from": box.email, "id": answer.get("id"),
            "thread": answer.get("threadId"), "header_id": header_id}
