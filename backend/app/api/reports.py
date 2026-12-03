"""Reports. Every aggregation is done in Python: no raw SQL, no dialect traps."""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from .. import config, settings_store, visibility
from ..auth import current_user
from ..db import get_session
from ..models import Client, Company, Deal, StageEvent, User
from ..routing import rep_segments
from ..serializers import deal_acv, deal_mrr, deal_weighted, user_dict

router = APIRouter(prefix="/api", tags=["reports"])


@router.get("/reports")
def reports(session: Session = Depends(get_session), user: User = Depends(current_user)):
    deals = session.exec(select(Deal)).all()
    companies = {c.id: c for c in session.exec(select(Company)).all()}
    users = [u for u in session.exec(select(User).where(User.active == True)).all()  # noqa: E712
             if config.on_the_floor(u)]
    events = session.exec(select(StageEvent)).all()
    clients = session.exec(select(Client)).all()
    if not visibility.sees_all(user):
        # A rep's report is their own numbers: their deals, their clients,
        # and only their own row where the floor is split per person.
        deals = [d for d in deals if d.owner_id == user.id]
        mine = {d.id for d in deals}
        events = [e for e in events if e.deal_id in mine]
        clients = [c for c in clients if c.owner_id == user.id]
        users = [u for u in users if u.id == user.id]

    open_deals = [d for d in deals if d.stage not in {"won", "lost"}]
    won = [d for d in deals if d.stage == "won"]
    lost = [d for d in deals if d.stage == "lost"]

    # ------------------------------------------------------------- funnel ---
    ever_reached = {}
    for event in events:
        ever_reached.setdefault(event.to_stage, set()).add(event.deal_id)
    funnel = []
    for stage in config.STAGES:
        here = [d for d in deals if d.stage == stage["key"]]
        reached = len(ever_reached.get(stage["key"], set()))
        funnel.append({
            "stage": stage["key"],
            "label": stage["label"],
            "count": len(here),
            "mrr": sum(deal_mrr(d) for d in here),
            "ever_reached": reached,
        })
    first = funnel[0]["ever_reached"] or 1
    previous = None
    for row in funnel:
        row["conversion"] = round(100.0 * row["ever_reached"] / first)
        # And the step on its own. Conversion from the top of the funnel tells
        # you the pipeline is leaking; this tells you where. It is the reason
        # Engaged exists as a stage: of the people who came as far as the
        # website, how many of them booked anything. That number is invisible
        # in a percentage measured against Lead.
        row["step_conversion"] = (
            None if previous is None or not previous["ever_reached"]
            else round(100.0 * row["ever_reached"] / previous["ever_reached"]))
        previous = row

    # ---------------------------------------------- the industry breakdown ---
    # Per industry, which is the cut everybody asks for. What it deliberately
    # does NOT do any more is name one owner per industry. This floor is run by
    # regional managers: a whole industry is never one person's, it is worked
    # by several people across several regions, and a column claiming otherwise
    # was answering a question nobody here asks. Who is doing the work shows up
    # per person in the team table and per region below it.
    worked_by = {}
    for deal in deals:
        company = companies.get(deal.company_id)
        if company is None or not company.segment or deal.owner_id is None:
            continue
        worked_by.setdefault(company.segment, set()).add(deal.owner_id)

    by_segment = []
    for seg in config.SEGMENTS:
        seg_deals = [d for d in deals if (companies.get(d.company_id) or Company(name="")).segment == seg["key"]]
        seg_open = [d for d in seg_deals if d.stage not in {"won", "lost"}]
        seg_won = [d for d in seg_deals if d.stage == "won"]
        seg_lost = [d for d in seg_deals if d.stage == "lost"]
        decided = len(seg_won) + len(seg_lost)
        by_segment.append({
            "segment": seg["key"],
            "label": seg["label"],
            "short": seg["short"],
            "color": seg["color"],
            # How many people have a deal in this industry, rather than who
            # owns it: an industry spans regions and so spans people.
            "people": len(worked_by.get(seg["key"], ())),
            "open_count": len(seg_open),
            "open_mrr": sum(deal_mrr(d) for d in seg_open),
            "weighted": sum(deal_weighted(d) for d in seg_open),
            "won_count": len(seg_won),
            "won_mrr": sum(deal_mrr(d) for d in seg_won),
            "lost_count": len(seg_lost),
            "win_rate": round(100.0 * len(seg_won) / decided) if decided else None,
        })
    by_segment.sort(key=lambda r: -r["open_mrr"])

    # ------------------------------------------------------------ regions ---
    # The cut a regional manager reads first: their own patch. Country for now,
    # because that is the region this app actually knows; a finer split would
    # need the provinces to be stored on the company rather than guessed from
    # the town.
    by_country = []
    codes = {}
    for deal in deals:
        company = companies.get(deal.company_id)
        code = (company.country if company else None) or "??"
        codes.setdefault(code, []).append(deal)
    for code, own in codes.items():
        c_open = [d for d in own if d.stage not in {"won", "lost"}]
        c_won = [d for d in own if d.stage == "won"]
        c_lost = [d for d in own if d.stage == "lost"]
        decided = len(c_won) + len(c_lost)
        people = {d.owner_id for d in own if d.owner_id is not None}
        by_country.append({
            "country": code,
            "label": settings_store.country_label(code, code),
            "flag": settings_store.country_flag(code),
            "open_count": len(c_open),
            "open_mrr": sum(deal_mrr(d) for d in c_open),
            "weighted": sum(deal_weighted(d) for d in c_open),
            "won_count": len(c_won),
            "won_mrr": sum(deal_mrr(d) for d in c_won),
            "win_rate": round(100.0 * len(c_won) / decided) if decided else None,
            "people": len(people),
        })
    by_country.sort(key=lambda r: -r["open_mrr"])

    # --------------------------------------------------------------- team ---
    team = []
    for rep in users:
        own = [d for d in deals if d.owner_id == rep.id]
        rep_open = [d for d in own if d.stage not in {"won", "lost"}]
        rep_won = [d for d in own if d.stage == "won"]
        rep_lost = [d for d in own if d.stage == "lost"]
        decided = len(rep_won) + len(rep_lost)
        team.append({
            "user": user_dict(rep),
            "segments": [
                {"short": config.SEGMENT_SHORT.get(k, k), "color": config.SEGMENT_COLOR.get(k, "#94a3b8")}
                for k in rep_segments(rep)
            ],
            "open_count": len(rep_open),
            "open_mrr": sum(deal_mrr(d) for d in rep_open),
            "weighted": sum(deal_weighted(d) for d in rep_open),
            "won_count": len(rep_won),
            "won_mrr": sum(deal_mrr(d) for d in rep_won),
            "win_rate": round(100.0 * len(rep_won) / decided) if decided else None,
        })
    team.sort(key=lambda r: -r["won_mrr"])

    # ------------------------------------------------------------ channel ---
    channels = []
    for channel in config.CHANNELS:
        own = [d for d in deals if d.channel == channel["key"]]
        if not own:
            continue
        ch_won = [d for d in own if d.stage == "won"]
        ch_lost = [d for d in own if d.stage == "lost"]
        decided = len(ch_won) + len(ch_lost)
        engaged = [d for d in own
                   if d.stage not in set(config.PRE_ENGAGEMENT_STAGES) | {"lost"}]
        channels.append({
            "channel": channel["key"],
            "label": channel["label"],
            "count": len(own),
            "engage_rate": round(100.0 * len(engaged) / len(own)),
            "win_rate": round(100.0 * len(ch_won) / decided) if decided else None,
            "won_mrr": sum(deal_mrr(d) for d in ch_won),
        })
    channels.sort(key=lambda r: -r["won_mrr"])

    # ----------------------------------------------------------- why lost ---
    reasons = {}
    for deal in lost:
        key = deal.lost_reason or "no_decision"
        bucket = reasons.setdefault(key, {
            "reason": key,
            "label": config.LOST_REASON_LABEL.get(key, key),
            "count": 0, "mrr": 0.0, "notes": [],
        })
        bucket["count"] += 1
        bucket["mrr"] += deal_mrr(deal)
        if deal.lost_reason_note:
            company = companies.get(deal.company_id)
            bucket["notes"].append({
                "company": company.name if company else "",
                "note": deal.lost_reason_note,
            })
    lost_rows = sorted(reasons.values(), key=lambda r: -r["count"])

    # -------------------------------------------------------- new MRR 12m ---
    today = date.today()
    months = []
    for back in range(11, -1, -1):
        month = today.month - back
        year = today.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        start = datetime(year, month, 1)
        end = datetime(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
        landed = [d for d in won if d.won_at and start <= d.won_at < end]
        months.append({
            "label": start.strftime("%b"),
            "year": year,
            "count": len(landed),
            "mrr": sum(deal_mrr(d) for d in landed),
        })

    # ------------------------------------------------------- days to win ---
    spans = [
        (d.won_at.date() - d.created_at.date()).days
        for d in won if d.won_at and d.created_at
    ]
    avg_days = round(sum(spans) / len(spans)) if spans else None

    decided_all = len(won) + len(lost)
    active_clients = [c for c in clients if c.status == "active"]

    return {
        "headline": {
            "open_count": len(open_deals),
            "open_mrr": sum(deal_mrr(d) for d in open_deals),
            "weighted": sum(deal_weighted(d) for d in open_deals),
            "pipeline_acv": sum(deal_acv(d) for d in open_deals),
            "won_count": len(won),
            "won_mrr": sum(deal_mrr(d) for d in won),
            "live_mrr": sum(c.mrr for c in active_clients),
            "win_rate": round(100.0 * len(won) / decided_all) if decided_all else None,
            "avg_days_to_win": avg_days,
        },
        "funnel": funnel,
        "by_segment": by_segment,
        "by_country": by_country,
        "team": team,
        "channels": channels,
        "lost": lost_rows,
        "months": months,
    }
