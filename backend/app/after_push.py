"""What still has to happen to a lead once it is in the pipeline.

Adding a lead used to wait for three other computers: a web search for the
headcount, the customer's CRM, and a model writing the first mail. That is
twenty seconds of a rep looking at a button, and it reads as a slow app when
the slow part is not ours. None of the three decides whether the lead is in
the pipeline, so the push now answers as soon as the company and the deal
exist, and these follow behind it:

  1. the headcount, so the seats are counted rather than guessed;
  2. the customer's CRM, after the seats, so it gets the right figure;
  3. the first mail, last, because it is argued from the other two.

Each step fails alone. A lead that could not be looked up still gets its mail.
"""
import threading
from concurrent import futures
from typing import Optional

from sqlmodel import Session, select

from . import hubspot_sync, webfinder
from .db import engine
from .models import Company, Deal, Lead, User

# Three at a time. A rep working down a list adds a lead every few seconds,
# and each one is two model calls: without a ceiling a quick morning's work
# would be thirty calls in flight on a small machine.
_pool = futures.ThreadPoolExecutor(max_workers=3, thread_name_prefix="after-push")
_busy = set()
_lock = threading.Lock()


def preparing(deal_id: Optional[int]) -> bool:
    """True while this deal's headcount and first mail are still on their way.

    Kept in memory on purpose. If the app restarts in the middle, the answer
    becomes "no" and the deal shows its ordinary buttons again, which is the
    truth: nothing is being written any more.
    """
    with _lock:
        return deal_id in _busy


def _step(name: str, company_name: str, work) -> None:
    try:
        work()
    except Exception as error:      # noqa: BLE001 - one step never stops the next
        print("[after-push] " + name + " for " + company_name + ": "
              + type(error).__name__ + ": " + str(error)[:160])


def _work(deal_id: int, user_id: int, fit: Optional[int], street: Optional[str],
          osm_id: Optional[str], draft: bool) -> None:
    try:
        with Session(engine) as session:
            deal = session.get(Deal, deal_id)
            company = session.get(Company, deal.company_id) if deal else None
            user = session.get(User, user_id)
            if deal is None or company is None or user is None:
                return
            name = company.name

            def count():
                found = webfinder.count_company(
                    session, company, street, osm_id,
                    searches=webfinder.HEADCOUNT_DEEP_SEARCHES)
                if found:
                    for lead in session.exec(
                            select(Lead).where(Lead.company_id == company.id)).all():
                        lead.field_staff = found["employees"]
                        session.add(lead)
                    session.commit()

            def crm():
                hubspot_sync.push_quietly(session, deal, fit)

            def mail():
                from .api.mail import _write_draft
                _write_draft(session, deal, company, user, force=False)

            for label, work in (("headcount", count), ("crm", crm)):
                _step(label, name, work)
                session.rollback()      # whatever a failed step left open
            if draft:
                _step("first mail", name, mail)
    except Exception as error:      # noqa: BLE001
        print("[after-push] " + type(error).__name__ + ": " + str(error)[:160])
    finally:
        with _lock:
            _busy.discard(deal_id)


def schedule(deal_id: int, user_id: int, fit: Optional[int] = None,
             street: Optional[str] = None, osm_id: Optional[str] = None,
             draft: bool = True) -> None:
    with _lock:
        _busy.add(deal_id)
    try:
        _pool.submit(_work, deal_id, user_id, fit, street, osm_id, draft)
    except Exception:           # noqa: BLE001 - the pool is shutting down
        with _lock:
            _busy.discard(deal_id)


def _write(deal_id: int, user_id: int) -> None:
    try:
        with Session(engine) as session:
            deal = session.get(Deal, deal_id)
            company = session.get(Company, deal.company_id) if deal else None
            user = session.get(User, user_id)
            if deal is None or company is None or user is None:
                return
            from .api.mail import _write_draft
            _step("follow-up", company.name,
                  lambda: _write_draft(session, deal, company, user, force=False))
    except Exception as error:      # noqa: BLE001
        print("[after-push] " + type(error).__name__ + ": " + str(error)[:160])
    finally:
        with _lock:
            _busy.discard(deal_id)


def write_mail(deal_id: int, user_id: int) -> None:
    """The next follow-up, written behind the Send that made it due. Same pool
    and the same "being written" flag as the first mail after a push."""
    with _lock:
        _busy.add(deal_id)
    try:
        _pool.submit(_write, deal_id, user_id)
    except Exception:           # noqa: BLE001 - the pool is shutting down
        with _lock:
            _busy.discard(deal_id)
