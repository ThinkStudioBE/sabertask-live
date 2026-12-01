"""Which rep gets a lead.

This floor is run by region. A regional manager covers a country, everything
in it, and anything that creates a company or a deal without naming an owner
routes through here, so a lead can never arrive unassigned.

It used to be split by industry, one rep per segment, and that was wrong about
how Sabertask works: a whole industry is never one person's, it is worked by
several people across several regions. The industries stay on the user, but as
a second signal rather than the first. When two people cover the same country
the one whose industries include the lead's decides it, which is better than
the first row the database happens to return.

`User.regions` is a comma-separated list of country codes, the same shape as
`segments`, and the same reason: a list on the row reads at a glance on the
team screen, and a join table would be a table nobody ever looks at.
"""

from typing import List, Optional

from sqlmodel import Session, select

from . import config
from .models import User


def rep_segments(user: User) -> List[str]:
    if not user.segments:
        return []
    return [s.strip() for s in user.segments.split(",") if s.strip()]


def rep_regions(user: User) -> List[str]:
    if not user.regions:
        return []
    return [r.strip().upper() for r in user.regions.split(",") if r.strip()]


def owner_for(session: Session, country: Optional[str],
              segment: Optional[str] = None) -> Optional[User]:
    """Whose patch this company sits in.

    Region first, because that is how the floor is cut. Industry second, to
    settle which of two people in the same country takes it. Nobody at all is a
    real answer: it means the caller keeps whoever is adding the lead, which is
    better than silently handing it to a stranger.
    """
    reps = [u for u in session.exec(select(User).where(User.active == True)).all()  # noqa: E712
            if config.on_the_floor(u)]
    reps.sort(key=lambda rep: rep.id or 0)
    code = (country or "").strip().upper()

    if code:
        in_region = [rep for rep in reps if code in rep_regions(rep)]
        if len(in_region) > 1 and segment:
            sharper = [rep for rep in in_region if segment in rep_segments(rep)]
            if sharper:
                return sharper[0]
        if in_region:
            return in_region[0]

    # An installation that has set industries but no regions yet still routes
    # the way it used to, rather than dropping everything on the floor.
    if segment:
        for rep in reps:
            if segment in rep_segments(rep) and not rep_regions(rep):
                return rep
    return None


def owner_for_segment(session: Session, segment: Optional[str]) -> Optional[User]:
    """Kept for callers that only know the industry. Prefer `owner_for`, which
    knows the country as well and therefore knows the answer."""
    return owner_for(session, None, segment)


def region_desk(session: Session):
    """[{code, label, flag, owner, people}] - the region-to-rep map the chrome
    shows, so everybody can see at a glance whose patch a country is and which
    countries nobody covers."""
    from . import settings_store
    from .serializers import user_dict

    reps = [rep for rep in session.exec(select(User)).all() if config.on_the_floor(rep)]
    reps.sort(key=lambda rep: rep.id or 0)
    desk = []
    place = {code: index for index, code in enumerate(config.REGION_ORDER)}
    # `sorted` keeps what it cannot place in the order it already had.
    codes = sorted(settings_store.country_codes(),
                   key=lambda code: place.get(code, len(place)))
    for code in codes:
        covering = [rep for rep in reps if code in rep_regions(rep)]
        desk.append({
            "code": code,
            "label": settings_store.country_label(code, code),
            "flag": settings_store.country_flag(code),
            "owner": user_dict(covering[0]) if covering else None,
            "people": len(covering),
        })
    return desk


def segment_desk(session: Session):
    """[{segment, label, short, color, owner}] - the industry-to-rep map, still
    used by the team screen to show which industries sit on whose desk."""
    reps = [u for u in session.exec(select(User).where(User.active == True)).all()  # noqa: E712
            if config.on_the_floor(u)]
    owner_by_segment = {}
    for rep in reps:
        for key in rep_segments(rep):
            owner_by_segment.setdefault(key, rep)

    from .serializers import user_dict

    desk = []
    for seg in config.SEGMENTS:
        owner = owner_by_segment.get(seg["key"])
        desk.append({
            "segment": seg["key"],
            "label": seg["label"],
            "short": seg["short"],
            "color": seg["color"],
            "owner": user_dict(owner),
        })
    return desk
