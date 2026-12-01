"""What still has to be set up, as tasks on the Today screen.

Connecting the CRM, switching on sending from people's own mailboxes and
inviting the colleagues are each done once, by somebody at the customer, on
the Settings screen. Nobody goes looking for a Settings screen on their first
morning, so these stand at the top of Today until they are done.

They are not stored. Each one is worked out from the state it is about, every
time Today is read, so it is gone the moment the thing is done, by whoever did
it, and back if it comes undone: a HubSpot token that is withdrawn, a mailbox
that is disconnected.
"""
from typing import List

from sqlmodel import Session, select

from . import config, hubspot, invites, mailbox, settings_store
from .auth import is_admin
from .models import Mailbox, User
from .routing import rep_regions


def for_user(session: Session, user: User) -> List[dict]:
    admin = is_admin(user)
    out = []

    if admin and not hubspot.connected():
        out.append({
            "key": "hubspot", "who": "admins", "panel": "hubspot",
            "title": "Connect HubSpot",
            "why": "New prospects and every change of stage then go into your "
                   "own CRM by themselves. A private app token from your "
                   "HubSpot, pasted once.",
        })

    if admin and not mailbox.configured():
        out.append({
            "key": "google_client", "who": "admins", "panel": "mailbox",
            "title": "Switch on sending from your own mailbox",
            "why": "One sign-in client, made once in your Google Workspace. "
                   "Then everybody sends first mails from their own address.",
        })

    # Personal: everybody connects their own mailbox, once it can be done.
    # Only for an address on the company's own domain: the developer's
    # account has nothing to connect, and would be told to forever.
    own_domain = (user.email or "").lower().rsplit("@", 1)[-1] in config.MAILBOX_DOMAINS
    if (mailbox.configured() and session.get(Mailbox, user.id) is None
            and own_domain):
        out.append({
            "key": "mailbox", "who": "you", "link": "/api/mailbox/connect",
            "title": "Connect your mailbox",
            "why": "So a first mail you send leaves from " + user.email
                   + ", and the reply comes back to you.",
        })

    if admin:
        waiting = [u for u in session.exec(select(User)).all()
                   if u.active and u.id != user.id and not u.accepted_at
                   and not u.invited_at and invites.domain_allowed(u.email)]
        if waiting:
            names = ", ".join(u.name.split(" ")[0] for u in waiting)
            out.append({
                "key": "invite", "who": "admins", "panel": "team",
                "title": "Invite " + names,
                "why": "Their accounts are ready. Each chooses a password from "
                       "the invitation mail.",
            })

        people = [u for u in session.exec(select(User)).all() if config.on_the_floor(u)]
        covered = {code for u in people for code in rep_regions(u)}
        open_countries = [settings_store.country_label(code, code)
                          for code in settings_store.country_codes()
                          if code not in covered]
        if open_countries:
            out.append({
                "key": "regions", "who": "admins", "panel": "team",
                "title": "Give " + ", ".join(open_countries) + " a rep",
                "why": "A new lead goes to whoever covers its country. Nobody "
                       "covers these, so their leads land on nobody's desk.",
            })
    return out
