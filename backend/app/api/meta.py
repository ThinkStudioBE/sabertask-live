"""One call that hands the SPA every catalogue it needs to render labels."""

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from .. import config, settings_store, hubspot, mailbox, tracking, visibility
from ..auth import current_user, is_admin
from ..db import get_session
from ..models import User
from ..routing import region_desk, rep_regions, segment_desk
from ..serializers import user_dict

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/meta")
def meta(session: Session = Depends(get_session), user: User = Depends(current_user)):
    # The floor: the people who sell. The builders' account is left out of
    # every list a rep picks from; it is managed on the Team screen only.
    team = [u for u in session.exec(select(User).where(User.active == True)).all()  # noqa: E712
            if config.on_the_floor(u)]
    _hubspot_status = hubspot.status()
    return {
        "app": {
            "name": config.APP_NAME,
            "brand": config.BRAND,
            "tagline": config.TAGLINE,
            "trial_days": config.TRIAL_DAYS,
            "lead_cap_per_country": config.LEAD_CAP_PER_COUNTRY,
        },
        # Enough to build a link into their CRM, and nothing more: the
        # tokens live behind /api/hubspot and never travel with meta.
        "hubspot": {"connected": _hubspot_status.get("connected"),
                    "portal_id": _hubspot_status.get("portal_id")},
        # Amounts travel in the base currency and are converted where they are
        # drawn, so this block is everything the frontend needs to render money.
        "currency": {
            "current": (user.currency or config.BASE_CURRENCY),
            "symbol": config.CURRENCY_BY_KEY.get(
                user.currency or config.BASE_CURRENCY,
                config.CURRENCY_BY_KEY[config.BASE_CURRENCY])["symbol"],
            "per_base": config.CURRENCY_BY_KEY.get(
                user.currency or config.BASE_CURRENCY,
                config.CURRENCY_BY_KEY[config.BASE_CURRENCY])["per_base"],
            "base": config.BASE_CURRENCY,
            "as_of": config.FX_DATE,
            "options": config.CURRENCIES,
        },
        # Who is reading this, plus whether they hold the keys to the
        # installation. A manager sees the whole floor; an admin decides what
        # there is to see, and only the screens that change things ask.
        "me": dict(user_dict(user), is_admin=is_admin(user),
                   sees_all=visibility.sees_all(user),
                   # Whether a mail of theirs carries the booking button: their
                   # own page or the house one. Send waits for it.
                   can_book=bool(tracking.booking_page(user))),
        # Whether this user can send from their own mailbox, and as whom. The
        # mail tab reads it to decide which button to show.
        "mailbox": dict(mailbox.status(session, user), can_setup=is_admin(user)),
        "team": [user_dict(u) for u in team],
        # Whether the export button belongs on the screen at all. The
        # endpoint refuses regardless; this only keeps a button off a screen
        # that would answer it with a refusal.
        "export_enabled": config.EXPORT_ENABLED,
        "stages": config.STAGES,
        "extra_stages": config.EXTRA_STAGES,
        "board_stages": config.BOARD_STAGES,
        "stage_steps": config.STAGE_NEXT_STEP,
        "segments": config.SEGMENTS,
        # Who the client itself says it wins, shown above the industry
        # profiles on an empty Leads tab.
        "ideal_client": config.IDEAL_CLIENT,
        "segment_desk": segment_desk(session),
        # Whose patch each country is. The chrome shows this rather than
        # the industry desks, because the floor is cut by region.
        # A rep's strip is their own countries: a pill for somebody else's
        # region would only filter their screen down to nothing.
        "region_desk": [row for row in region_desk(session)
                        if visibility.sees_all(user)
                        or row["code"] in rep_regions(user)],
        "countries": settings_store.countries(),
        "size_bands": config.SIZE_BANDS,
        "channels": config.CHANNELS,
        "note_kinds": config.NOTE_KINDS,
        "task_kinds": config.TASK_KINDS,
        "priorities": config.PRIORITIES,
        "lost_reasons": config.LOST_REASONS,
        "health_states": config.HEALTH_STATES,
        "seat_tiers": config.SEAT_TIERS,
        "plans": config.PLANS,
    }
