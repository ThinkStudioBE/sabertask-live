"""When a written mail can go out: one rule, for the board's "mail waiting"
marker today and for an automatic follow-up run later (see
docs/automatic-follow-ups.md), so the two can never disagree."""
from datetime import date
from typing import Optional

from . import config
from .models import MailDraft


def waiting(draft: Optional[MailDraft], stage: str,
            today: Optional[date] = None) -> bool:
    """A first mail can go as soon as it is written. A follow-up counts from
    its planned day on, and only while the deal has not moved past Contacted:
    a mail for next week is not waiting today, and somebody who answered or
    booked gets no follow-up at all."""
    if draft is None or draft.status != "draft" or not draft.subject:
        return False
    if not draft.step:
        return True
    today = today or date.today()
    return (stage in config.PRE_ENGAGEMENT_STAGES
            and (draft.due_on is None or draft.due_on <= today))
