"""Inviting a colleague, and the mail that does it.

Nobody is handed a password here. A manager adds a name and an address, and
what goes out is a link that lets that person set their own password once. The
password they choose is the first and only one this app ever stores for them,
and nobody else, this app included, ever sees it in the clear.

Two rules decide whether an invitation can go out at all:

* The address is on a company domain. An invitation is a login to the
  customer's own prospects and their own clients, so it goes to colleagues and
  nowhere else. `config.INVITE_DOMAINS` holds the list, sabertask.com by
  default, and it is enforced here rather than in the browser.
* The server can actually send mail. An invitation nobody receives is worse
  than a refusal, because the account exists and looks ready.

The link carries no secret of its own and is not stored anywhere. It is the
user's id and a timestamp, signed with the session secret AND with the password
hash the link is about to replace. That last part is what makes it single use:
the moment somebody sets a password, every link that was signed against the old
hash stops verifying. An expired or re-used link cannot be told apart from a
forged one, which is exactly what should be said to whoever is holding it.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import List, Optional, Tuple

from sqlmodel import Session, select

from . import config, mailer
from .auth import hash_password
from .models import User


class InviteError(Exception):
    """Something a person should read, not a stack trace."""


# ------------------------------------------------------------- addresses ---

def normalise(email: str) -> str:
    return (email or "").strip().lower()


def domains() -> List[str]:
    return config.INVITE_DOMAINS


def domain_allowed(email: str) -> bool:
    email = normalise(email)
    if email.count("@") != 1:
        return False
    return email.rsplit("@", 1)[1] in domains()


def check_address(email: str) -> str:
    """The address, or a refusal in words."""
    email = normalise(email)
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        raise InviteError("That is not an email address.")
    if not domain_allowed(email):
        raise InviteError(
            "Only " + " and ".join("@" + d for d in domains())
            + " addresses can be invited. This is a login to your own "
              "pipeline, so it goes to colleagues only.")
    return email


def unusable_password() -> str:
    """What a freshly invited account holds until they choose one.

    Not an empty string and not a known value: a hash of something nobody has,
    so the account cannot be signed into until the invitation is accepted.
    """
    return hash_password(secrets.token_urlsafe(32))


# ----------------------------------------------------------------- links ---

def _sign(payload: str, password_hash: str) -> str:
    key = (config.SESSION_SECRET + "|" + (password_hash or "")).encode()
    return base64.urlsafe_b64encode(
        hmac.new(key, payload.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")


def make_token(user: User) -> str:
    body = json.dumps({"uid": user.id, "ts": int(time.time())},
                      separators=(",", ":"))
    encoded = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return encoded + "." + _sign(encoded, user.password_hash)


def read_token(session: Session, raw: Optional[str]) -> Optional[User]:
    """The user this link is for, or None. None covers forged, expired and
    already used, deliberately: telling them apart out loud only helps whoever
    is guessing."""
    if not raw or "." not in raw:
        return None
    encoded, signature = raw.rsplit(".", 1)
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode())
    except (ValueError, TypeError):
        return None
    user = session.get(User, data.get("uid"))
    if user is None or not user.active:
        return None
    if not hmac.compare_digest(_sign(encoded, user.password_hash), signature):
        return None
    if int(time.time()) - int(data.get("ts") or 0) > config.INVITE_MAX_AGE:
        return None
    return user


def invite_url(token: str) -> str:
    return config.PUBLIC_URL.rstrip("/") + "/invite?token=" + token


# ------------------------------------------------------------------ mail ---

def _desks(user: User) -> str:
    keys = [s.strip() for s in (user.segments or "").split(",") if s.strip()]
    labels = [config.SEGMENT_SHORT.get(k, k) for k in keys]
    if not labels:
        return "the whole floor"
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def _frame(title: str, inner: str, footnote: str) -> str:
    """The card every mail from here sits in.

    Tables and inline styles, because that is what mail clients render, and one
    frame rather than two so the test mail cannot drift away from the real one.
    The logo is served from this installation, which is reachable without
    signing in, so it loads wherever images are allowed; every mail also reads
    on its own for the clients that block them.
    """
    return """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title></head>
<body style="margin:0;padding:0;background:#f9fafb;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:#f9fafb;padding:32px 16px;">
  <tr><td align="center">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
           style="max-width:520px;background:#ffffff;border:1px solid #d5dae2;
                  border-radius:14px;overflow:hidden;">
      <tr><td style="padding:30px 34px 0;">
        <img src="__BASE__/assets/sabertask-logo.png" alt="Sabertask"
             width="150" height="36"
             style="display:block;border:0;width:150px;height:36px;">
      </td></tr>
__INNER__
    </table>
    <p style="max-width:520px;margin:16px auto 0;font-family:-apple-system,
              BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
              font-size:11.5px;line-height:1.6;color:#94a3b8;text-align:center;">
      Sent by Sabertask Sales. __FOOT__
    </p>
  </td></tr>
</table>
</body></html>""".replace("__TITLE__", title).replace(
        "__INNER__", inner).replace("__FOOT__", footnote)


SANS = ("font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,"
        "Helvetica,Arial,sans-serif;")


def compose(user: User, inviter: Optional[User], url: str) -> Tuple[str, str, str]:
    """(subject, plain text, html). Both bodies say the same thing: a mail
    client that refuses HTML, and there are still a few, should not leave
    somebody holding an invitation with no link in it."""
    base = config.PUBLIC_URL.rstrip("/")
    who = (inviter.name if inviter else "Sabertask")
    desks = _desks(user)
    first = user.name.split()[0] if user.name.split() else "there"

    subject = "Your Sabertask Sales account"

    text = "\n".join([
        "Hi " + first + ",",
        "",
        who + " has set up an account for you on Sabertask Sales, the pipeline "
        "for the field service side of the business.",
        "",
        "Pick a password here, and that is you signed in:",
        url,
        "",
        "You sign in with " + user.email + ".",
        "Your desk: " + desks + ".",
        "",
        "The link works once and expires in seven days. If it has run out, ask "
        + who + " to send another one.",
        "",
        base,
    ])

    inner = """      <tr><td style="padding:24px 34px 0;__SANS__">
        <h1 style="margin:0 0 14px;font-size:21px;line-height:1.3;color:#0a0f18;
                   font-weight:700;">Your account is ready, __FIRST__</h1>
        <p style="margin:0 0 16px;font-size:15px;line-height:1.65;color:#3f4a5a;">
          __WHO__ has set up an account for you on <strong>Sabertask Sales</strong>,
          the pipeline for the field service side of the business.
        </p>
        <p style="margin:0 0 24px;font-size:15px;line-height:1.65;color:#3f4a5a;">
          Pick a password and that is you signed in.
        </p>
      </td></tr>
      <tr><td style="padding:0 34px;">
        <table role="presentation" cellpadding="0" cellspacing="0" border="0">
          <tr><td style="background:#4462f8;border-radius:9px;">
            <a href="__URL__"
               style="display:inline-block;padding:13px 26px;__SANS__
                      font-size:15px;font-weight:600;color:#ffffff;
                      text-decoration:none;">Choose your password</a>
          </td></tr>
        </table>
      </td></tr>
      <tr><td style="padding:26px 34px 0;__SANS__">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
               style="background:#f9fafb;border-radius:10px;">
          <tr><td style="padding:14px 16px;font-size:13.5px;line-height:1.7;color:#3f4a5a;">
            You sign in with <strong style="color:#0a0f18;">__EMAIL__</strong><br>
            Your desk: <strong style="color:#0a0f18;">__DESKS__</strong>
          </td></tr>
        </table>
      </td></tr>
      <tr><td style="padding:20px 34px 30px;__SANS__">
        <p style="margin:0;font-size:12.5px;line-height:1.65;color:#64748b;">
          The link works once and runs out after seven days. If it has expired,
          ask __WHO__ to send another one. If the button does nothing, paste
          this into your browser:<br>
          <span style="color:#4462f8;word-break:break-all;">__URL__</span>
        </p>
      </td></tr>"""

    html = _frame(subject, inner,
                  "If you were not expecting this, ignore it: the account "
                  "cannot be signed into until somebody sets a password on it.")
    for zoek, waarde in (("__SANS__", SANS), ("__BASE__", base),
                         ("__FIRST__", first), ("__WHO__", who),
                         ("__URL__", url), ("__EMAIL__", user.email),
                         ("__DESKS__", desks)):
        html = html.replace(zoek, waarde)
    return subject, text, html


def compose_test(asked_by: User, to: str) -> Tuple[str, str, str]:
    """A mail that proves mail works.

    Worth having its own button: a deployment with no key, a wrong key or an
    unverified sending domain looks exactly like a working one right up to the
    moment somebody invites a colleague who then never appears. This answers
    that in one click, before anybody's first day depends on it.

    It names who asked for it, because the address can be one somebody typed:
    whoever receives it should be able to see why, without having to guess.
    """
    base = config.PUBLIC_URL.rstrip("/")
    first = asked_by.name.split()[0] if asked_by.name.split() else "there"
    subject = "Sabertask Sales can send mail"

    text = "\n".join([
        "Hi,",
        "",
        "This is a test, sent to " + to + " because " + asked_by.name
        + " pressed the test button on the Team screen. It means invitations "
          "will reach their colleagues: the key is right, the sending domain "
          "is accepted and the mail left the server.",
        "",
        "Sent from: " + mailer.sender(),
        "Invitations go to: "
        + " and ".join("@" + d for d in domains()) + " addresses only.",
        "",
        base,
    ])

    inner = """      <tr><td style="padding:24px 34px 30px;__SANS__">
        <h1 style="margin:0 0 14px;font-size:21px;line-height:1.3;color:#0a0f18;
                   font-weight:700;">Mail works</h1>
        <p style="margin:0 0 16px;font-size:15px;line-height:1.65;color:#3f4a5a;">
          <strong style="color:#0a0f18;">__WHO__</strong> pressed the test
          button on the Team screen and asked for this to go to
          <strong style="color:#0a0f18;">__TO__</strong>. It arrived, so
          invitations will reach their colleagues too: the key is right, the
          sending domain is accepted, and the mail left the server.
        </p>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
               style="background:#f9fafb;border-radius:10px;">
          <tr><td style="padding:14px 16px;font-size:13.5px;line-height:1.7;color:#3f4a5a;">
            Sent from <strong style="color:#0a0f18;">__FROM__</strong><br>
            Invitations go to <strong style="color:#0a0f18;">__DOMAINS__</strong>
            addresses only
          </td></tr>
        </table>
      </td></tr>"""

    html = _frame(subject, inner,
                  "Somebody signed in to this installation asked for this "
                  "test. Nothing was created and no account was changed.")
    for zoek, waarde in (("__SANS__", SANS), ("__BASE__", base),
                         ("__FIRST__", first), ("__WHO__", asked_by.name),
                         ("__TO__", to), ("__FROM__", mailer.sender()),
                         ("__DOMAINS__",
                          " and ".join("@" + d for d in domains()))):
        html = html.replace(zoek, waarde)
    return subject, text, html


def send(session: Session, user: User, inviter: Optional[User]) -> str:
    """Make a link and mail it. Returns the address it went to."""
    if not mailer.configured():
        raise InviteError(
            "This server cannot send mail yet, so the invitation would never "
            "arrive. Set RESEND_API_KEY and try again.")
    url = invite_url(make_token(user))
    subject, text, html = compose(user, inviter, url)
    try:
        mailer.deliver(user.email, subject, text, html=html,
                       reply_to=(inviter.email if inviter else None))
    except mailer.MailError as error:
        raise InviteError(str(error))
    return user.email


# A signed-in screen that will mail anybody is a spam cannon with a login, so
# the test is kept deliberately dull: it carries no link that grants anything,
# it names who asked for it, and it cannot be fired in a stream. One every
# half minute is plenty for somebody checking whether their key works.
TEST_EVERY = 30
_last_test = {"at": 0.0}


def send_test(asked_by: User, to: str = "") -> str:
    """The test mail. Defaults to the address of whoever pressed the button; a
    typed address is allowed, because the person checking a deployment is not
    always reading the mailbox they signed in with."""
    if not mailer.configured():
        raise InviteError("This server cannot send mail yet: RESEND_API_KEY is "
                          "not set.")
    to = normalise(to) or asked_by.email
    if to.count("@") != 1 or to.startswith("@") or to.endswith("@") \
            or " " in to or "." not in to.rsplit("@", 1)[1]:
        raise InviteError("That is not an email address.")
    waited = time.time() - _last_test["at"]
    if waited < TEST_EVERY:
        raise InviteError("A test went out " + str(int(waited))
                          + " seconds ago. Give it "
                          + str(TEST_EVERY - int(waited)) + " more.")
    subject, text, html = compose_test(asked_by, to)
    try:
        mailer.deliver(to, subject, text, html=html, reply_to=asked_by.email)
    except mailer.MailError as error:
        raise InviteError(str(error))
    _last_test["at"] = time.time()
    return to
