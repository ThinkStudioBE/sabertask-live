"""Everybody's own booking page, behind the "Book a discovery call" button.

Each rep makes one in their own calendar (a Google appointment schedule,
Calendly, anything on https) and pastes the link in Settings. Until they do,
the button in their mail opens the house page in BOOKING_URL, or is left off
when there is none.

A rep without a page gets a task saying so, created once for the team that
was there when the buttons arrived (2026-12-07) and once for anybody who
accepts an invitation later. Saving a page ticks the task off.
"""
import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlmodel import Session, select

from . import config
from .models import AppSetting, Task, User

TASK_NOTES = (
    "The \"Book a discovery call\" button under every mail you send opens your "
    "own calendar. Make a booking page once: in Google Calendar, Create > "
    "Appointment schedule, a 30-minute discovery call, then copy its booking "
    "link (Calendly works too). Paste it in Settings under \"Your booking "
    "page\" and this task ticks itself off."
)
ONCE_KEY = "booking_tasks_v1"


def clean(value: Optional[str]) -> Optional[str]:
    """The link as stored, or None to clear it. Only https, because a prospect
    is sent there straight from our mail."""
    link = (value or "").strip()
    if not link:
        return None
    if not link.lower().startswith("https://") or " " in link or len(link) > 500:
        raise HTTPException(status_code=400, detail="A booking link starts with "
                            "https:// and is one address, no spaces.")
    return link


def can_send(user: User) -> bool:
    """Only somebody who can send a cold mail needs a booking page."""
    address = (user.email or "").strip().lower()
    if "@" not in address:
        return False
    domains = config.MAILBOX_DOMAINS
    return not domains or address.rsplit("@", 1)[1] in domains


def give_task(session: Session, user: User) -> bool:
    """One open booking task for this user, unless they have a page already
    or the task is there. Returns whether one was made."""
    if not user.active or (user.booking_url or "").strip() or not can_send(user):
        return False
    open_one = session.exec(select(Task).where(
        Task.owner_id == user.id, Task.title == config.BOOKING_TASK,
        Task.done == False)).first()     # noqa: E712
    if open_one is not None:
        return False
    session.add(Task(title=config.BOOKING_TASK, kind="todo", priority="high",
                     due_date=date.today() + timedelta(days=2), owner_id=user.id,
                     notes=TASK_NOTES))
    return True


def tasks_once(session: Session) -> int:
    """The first round of tasks, for everybody already on the team. Once, so a
    task somebody closed by hand does not come back on every restart."""
    if session.get(AppSetting, ONCE_KEY) is not None:
        return 0
    made = 0
    for user in session.exec(select(User)).all():
        made += give_task(session, user)
    session.add(AppSetting(key=ONCE_KEY, value=json.dumps({"made": made}),
                           updated_at=datetime.utcnow()))
    session.commit()
    if made:
        print("[booking] a booking-page task for %d people" % made)
    return made


def save(session: Session, user: User, value: Optional[str]) -> None:
    """Store the page, and tick off the task that asked for it."""
    user.booking_url = clean(value)
    session.add(user)
    if user.booking_url:
        for task in session.exec(select(Task).where(
                Task.owner_id == user.id, Task.title == config.BOOKING_TASK,
                Task.done == False)).all():     # noqa: E712
            task.done = True
            task.done_at = datetime.utcnow()
            session.add(task)
    session.commit()
