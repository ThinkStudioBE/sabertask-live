"""Accounts, from the command line.

There is no screen for this. The accounts that ship are desks rather than
people, and when a customer goes live their own colleagues have to replace
them, which is a handful of commands once rather than a page nobody opens
twice. It runs against whatever DATABASE_URL points at, so the same command
works on a laptop and on the live database.

    python -m app.manage_users list
    python -m app.manage_users add --name "Ida Berg" --email ida@example.com \
        --segments cleaning,window --password 'something-they-can-change'
    python -m app.manage_users set --email ida@example.com --segments cleaning
    python -m app.manage_users set --email green@sabertask.local --inactive
    python -m app.manage_users check

The thing to get right is `--segments`. The floor is split by industry and
`routing.py` gives a lead to the FIRST active user who claims its industry, so
two people claiming one industry is not a shared desk, it is a coin toss that
always lands the same way. `check` says when that has happened, and when an
industry has nobody at all, in which case its leads arrive unassigned.

Passwords are stored as a hash, like everywhere else, and are never printed
back. The four seeded desks are the only accounts whose password the server
resets on boot to match SABERTASK_PASSWORD, so a person added here keeps the
one they were given.
"""

import argparse
import sys

from sqlmodel import Session, select

from . import config
from .auth import hash_password
from .db import engine, init_db
from .models import User
from .routing import rep_segments

SEGMENT_KEYS = [s["key"] for s in config.SEGMENTS]
# Enough contrast between people that two avatars are never the same dot.
COLORS = ["#4f7aa0", "#7d6c9c", "#5d8a5a", "#a9864e", "#ab5f58", "#4a5cb8",
          "#3f7f7a", "#8a5f7d"]


def initials_for(name: str) -> str:
    parts = [p for p in name.replace("-", " ").split() if p]
    if not parts:
        return "??"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def parse_segments(raw: str):
    """Industry keys, checked against the catalogue rather than trusted.

    A typo here is silent otherwise: the user is created, claims an industry
    that does not exist, and never receives a lead.
    """
    if raw is None:
        return None
    keys = [k.strip().lower() for k in raw.split(",") if k.strip()]
    wrong = [k for k in keys if k not in SEGMENT_KEYS]
    if wrong:
        raise SystemExit("Not an industry: " + ", ".join(wrong)
                         + "\nPick from: " + ", ".join(SEGMENT_KEYS))
    return ",".join(keys)


def show(session: Session) -> None:
    users = session.exec(select(User).order_by(User.id)).all()
    print("%-4s %-22s %-34s %-8s %-7s %s"
          % ("id", "name", "email", "role", "active", "industries"))
    for user in users:
        print("%-4s %-22s %-34s %-8s %-7s %s"
              % (user.id, user.name[:22], user.email[:34], user.role,
                 "yes" if user.active else "no",
                 ", ".join(rep_segments(user)) or "-"))


def check(session: Session) -> int:
    """Every industry wants exactly one active owner."""
    users = [u for u in session.exec(select(User)).all() if u.active]
    claims = {}
    for user in users:
        for key in rep_segments(user):
            claims.setdefault(key, []).append(user.name)
    problems = 0
    for key in SEGMENT_KEYS:
        who = claims.get(key, [])
        if len(who) == 1:
            print("  ok       %-12s %s" % (key, who[0]))
        elif not who:
            print("  NOBODY   %-12s leads in this industry arrive unassigned" % key)
            problems += 1
        else:
            print("  TWICE    %-12s %s (the first one gets every lead)"
                  % (key, ", ".join(who)))
            problems += 1
    managers = [u.name for u in users if u.role in ("manager", "admin")]
    admins = [u.name for u in users if u.role == "admin"]
    print("  managers: " + (", ".join(managers) or "NONE, nobody sees the whole floor"))
    print("  admins:   " + (", ".join(admins) or "none by role; see ADMIN_EMAILS"))
    if not managers:
        problems += 1
    return problems


def add(session: Session, args) -> None:
    email = args.email.strip().lower()
    if session.exec(select(User).where(User.email == email)).first():
        raise SystemExit("That email already has an account. Use `set` to change it.")
    count = len(session.exec(select(User)).all())
    user = User(
        name=args.name.strip(),
        email=email,
        password_hash=hash_password(args.password),
        title=args.title or None,
        role=args.role,
        segments=parse_segments(args.segments),
        initials=(args.initials or initials_for(args.name))[:3].upper(),
        color=args.color or COLORS[count % len(COLORS)],
        currency=args.currency,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    print("added #%s %s <%s> as %s, industries: %s"
          % (user.id, user.name, user.email, user.role,
             ", ".join(rep_segments(user)) or "none"))


def update(session: Session, args) -> None:
    email = args.email.strip().lower()
    user = session.exec(select(User).where(User.email == email)).first()
    if user is None:
        raise SystemExit("No account with that email. Use `list` to see them.")
    if args.name:
        user.name = args.name.strip()
        if not args.initials:
            user.initials = initials_for(user.name)
    if args.new_email:
        user.email = args.new_email.strip().lower()
    if args.title:
        user.title = args.title
    if args.role:
        user.role = args.role
    if args.segments is not None:
        user.segments = parse_segments(args.segments) or None
    if args.password:
        user.password_hash = hash_password(args.password)
    if args.initials:
        user.initials = args.initials[:3].upper()
    if args.color:
        user.color = args.color
    if args.currency:
        user.currency = args.currency
    if args.active:
        user.active = True
    if args.inactive:
        # Deactivated rather than deleted: their name is on deals, activities
        # and quotes, and a report that silently loses a rep is a report
        # nobody can reconcile.
        user.active = False
    session.add(user)
    session.commit()
    print("updated %s <%s>, industries: %s, active: %s"
          % (user.name, user.email, ", ".join(rep_segments(user)) or "none",
             "yes" if user.active else "no"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    subs = parser.add_subparsers(dest="command", required=True)

    subs.add_parser("list", help="every account")
    subs.add_parser("check", help="one owner per industry, and a manager")

    def shared(p, required_name):
        p.add_argument("--name", required=required_name)
        p.add_argument("--email", required=True)
        p.add_argument("--title")
        p.add_argument("--segments",
                       help="comma separated: " + ", ".join(SEGMENT_KEYS))
        p.add_argument("--initials")
        p.add_argument("--color")
        p.add_argument("--currency", default="DKK",
                       choices=["DKK", "EUR", "USD"])

    p_add = subs.add_parser("add", help="a new account")
    shared(p_add, True)
    p_add.add_argument("--password", required=True,
                       help="what they sign in with the first time")
    p_add.add_argument("--role", default="rep", choices=["rep", "manager"])

    p_set = subs.add_parser("set", help="change an account")
    shared(p_set, False)
    p_set.add_argument("--new-email")
    p_set.add_argument("--password")
    p_set.add_argument("--role", choices=["rep", "manager", "admin"])
    p_set.add_argument("--active", action="store_true")
    p_set.add_argument("--inactive", action="store_true")
    p_set.set_defaults(currency=None)

    args = parser.parse_args(argv)
    init_db()
    with Session(engine) as session:
        if args.command == "list":
            show(session)
            return 0
        if args.command == "check":
            problems = check(session)
            return 1 if problems else 0
        if args.command == "add":
            add(session, args)
        else:
            update(session, args)
        print()
        show(session)
        print()
        check(session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
