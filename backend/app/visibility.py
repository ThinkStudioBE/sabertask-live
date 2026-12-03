"""Who sees what.

A sales rep works their own patch and sees only that: the leads that would
land on their desk, the deals they own, the companies those deals are with,
their own clients, their own day. Managers and admins see the whole floor,
because running the floor is their job.

One module, so every screen answers the question the same way. Before this
the lists showed everybody everything and a rep in Belgium scrolled past the
North American pipeline to find their own.

Which leads are whose follows the router to the letter (`routing.owner_for`):
the country decides, and where two people cover one country the industry
settles it. A lead a rep can see is a lead that would become their deal.
"""

from typing import Dict, Optional, Set

from fastapi import HTTPException
from sqlmodel import Session, select

from . import config
from .auth import is_admin
from .models import Client, Company, Deal, User
from .routing import rep_regions, rep_segments

# A lead with no industry on it. Kept apart from the real keys so a set of
# industries can say "and the ones without one" without a None in it.
NO_SEGMENT = ""


def sees_all(user: Optional[User]) -> bool:
    """Managers and admins see the whole floor; a rep sees their own."""
    if user is None:
        return False
    return is_admin(user) or (user.role or "").lower() in ("admin", "manager")


def own_deal(user: User, deal: Optional[Deal]) -> bool:
    return deal is not None and (sees_all(user) or deal.owner_id == user.id)


def own_client(user: User, client: Optional[Client]) -> bool:
    return client is not None and (sees_all(user) or client.owner_id == user.id)


def own_company(session: Session, user: User, company: Optional[Company]) -> bool:
    """A company is a rep's when it sits on their desk or when one of its deals
    does: a company can be handed on while a deal with it stays put."""
    if company is None:
        return False
    if sees_all(user) or company.owner_id == user.id:
        return True
    return session.exec(
        select(Deal.id).where(Deal.company_id == company.id,
                              Deal.owner_id == user.id).limit(1)
    ).first() is not None


def own_company_ids(session: Session, user: User) -> Optional[Set[int]]:
    """The companies a rep may see, or None for everybody's."""
    if sees_all(user):
        return None
    ids = set(session.exec(
        select(Company.id).where(Company.owner_id == user.id)).all())
    ids.update(session.exec(
        select(Deal.company_id).where(Deal.owner_id == user.id)).all())
    return ids


def not_yours(what: str = "deal") -> HTTPException:
    """Said the same way everywhere. 404 rather than 403: whether somebody
    else has a deal with a company is itself not a rep's business."""
    return HTTPException(status_code=404, detail="No such " + what)


def lead_scope(session: Session, user: User) -> Optional[Dict[str, Optional[Set[str]]]]:
    """Which leads would land on this rep's desk.

    None means everything (a manager or an admin). Otherwise a map of country
    code to the industries in it that are theirs, where None stands for every
    industry, which is the usual case: one person per country.
    """
    if sees_all(user):
        return None
    floor = [u for u in session.exec(select(User).where(User.active == True)).all()  # noqa: E712
             if config.on_the_floor(u)]
    floor.sort(key=lambda rep: rep.id or 0)
    keys = [seg["key"] for seg in config.SEGMENTS]
    scope: Dict[str, Optional[Set[str]]] = {}
    for code in rep_regions(user):
        in_region = [rep for rep in floor if code in rep_regions(rep)]
        if len(in_region) <= 1:
            scope[code] = None
            continue
        mine = set()
        for key in keys:
            sharper = [rep for rep in in_region if key in rep_segments(rep)]
            if (sharper[0] if sharper else in_region[0]).id == user.id:
                mine.add(key)
        if in_region[0].id == user.id:
            mine.add(NO_SEGMENT)
        scope[code] = mine
    return scope


def in_scope(scope: Optional[Dict[str, Optional[Set[str]]]],
             country: Optional[str], segment: Optional[str]) -> bool:
    if scope is None:
        return True
    code = (country or "").upper()
    if code not in scope:
        return False
    industries = scope[code]
    return industries is None or (segment or NO_SEGMENT) in industries


def lead_in_scope(scope: Optional[Dict[str, Optional[Set[str]]]], lead) -> bool:
    return in_scope(scope, lead.country, lead.segment)
