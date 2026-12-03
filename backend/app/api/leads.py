"""Find leads: search, review, then push the good ones into the pipeline."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from .. import after_push, config, settings_store, visibility, webfinder
from ..auth import current_user
from ..db import get_session
from .. import hubspot_sync
from ..leadfinder import SearchFailed, search
from ..models import Company, Contact, Deal, Lead, LeadSearch, User
from ..routing import owner_for
from .deals import apply_standard_step, log_stage_event

router = APIRouter(prefix="/api", tags=["leads"])

# What a brand new prospect is worth until somebody asks them. Small on purpose:
# a forecast should not move because a search ran.
# A first guess so a fresh lead is not worth nothing: Enterprise is left at 0
# because that tier is a negotiation, never an assumption.
STARTER_SEATS = {"worker": 20, "planner": 3, "admin": 1, "enterprise": 0}


def _row(lead: Lead) -> dict:
    return {
        "id": lead.id,
        "name": lead.name,
        "segment": lead.segment,
        "segment_short": config.SEGMENT_SHORT.get(lead.segment or "", ""),
        "segment_color": config.SEGMENT_COLOR.get(lead.segment or "", "#94a3b8"),
        "country": lead.country,
        "flag": settings_store.country_flag(lead.country or ""),
        "city": lead.city,
        "street": lead.street,
        "website": lead.website,
        "phone": lead.phone,
        "email": lead.email,
        "field_staff": lead.field_staff,
        "contact_name": lead.contact_name,
        "contact_role": lead.contact_role,
        "contact_email": lead.contact_email,
        "contact_source": lead.contact_source,
        "score": lead.score,
        "status": lead.status,
        "company_id": lead.company_id,
        "search_id": lead.search_id,
    }


def _known(session: Session) -> set:
    """Names already in the pipeline, so a search cannot re-offer them."""
    return {(c.name or "").strip().lower()
            for c in session.exec(select(Company)).all()}


class BriefIn(BaseModel):
    brief: str


@router.post("/leads/search")
def run_search(payload: BriefIn, session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    brief = (payload.brief or "").strip()
    if len(brief) < 4:
        raise HTTPException(status_code=400, detail="Say what you are looking for")

    # A search that cannot reach the map says so. There is nothing to stand in
    # with: every row on this list is a company somebody can ring up, and the
    # moment that stops being true the list is worth nothing.
    try:
        criteria, found = search(brief)
    except SearchFailed as error:
        raise HTTPException(status_code=502, detail=str(error))
    from_map = len(found)

    known = _known(session)
    existing = session.exec(select(Lead)).all()
    seen = {lead.osm_id for lead in existing}
    fresh = [row for row in found
             if row["osm_id"] not in seen and row["name"].strip().lower() not in known]
    # The second clamp, per country, because that is how the cap is written:
    # fifty from each country in the search, counted over every industry in it
    # together. The Overpass query already asks for no more than this, so
    # reaching it here means a mirror ignored the limit, which is exactly the
    # case a cap written in one place only does not cover.
    per_country = {}
    rows = []
    for row in fresh:
        code = row.get("country") or "??"
        if per_country.get(code, 0) >= config.LEAD_CAP_PER_COUNTRY:
            continue
        per_country[code] = per_country.get(code, 0) + 1
        rows.append(row)

    record = LeadSearch(
        brief=brief, summary=criteria.get("summary") or None,
        segments=",".join(criteria.get("segments") or []),
        cities=",".join(criteria.get("searched") or criteria.get("cities") or []),
        found=from_map, user_id=user.id,
    )
    session.add(record)
    session.commit()
    session.refresh(record)

    landed = 0
    scope = visibility.lead_scope(session, user)
    yours = 0
    for row in rows:
        if row["osm_id"] in seen:
            continue
        seen.add(row["osm_id"])
        landed += 1
        lead = Lead(
            osm_id=row["osm_id"], name=row["name"], segment=row["segment"],
            country=row["country"], city=row["city"], street=row["street"],
            website=row["website"], phone=row["phone"], email=row["email"],
            score=row["score"], brief=brief, search_id=record.id,
            field_staff=row.get("field_staff"),
            contact_name=row.get("contact_name"),
            contact_role=row.get("contact_role"),
            contact_email=row.get("contact_email"),
            contact_source=row.get("contact_source"),
        )
        session.add(lead)
        if visibility.lead_in_scope(scope, lead):
            yours += 1
    record.kept = landed
    session.commit()

    return {
        "search_id": record.id,
        "found": from_map,
        # What lands on this person's own list. A rep who searches outside
        # their regions still finds companies for the team, but only sees
        # their own, so the count says both rather than promising rows that
        # are not on their screen.
        "shown": yours,
        "elsewhere": landed - yours,
        "already_known": max(0, from_map - len(fresh)),
        "limit": config.LEAD_CAP_PER_COUNTRY,
        "cap_per_country": config.LEAD_CAP_PER_COUNTRY,
        "countries": criteria.get("countries_searched", []),
        "skipped": [settings_store.country_label(c)
                    for c in criteria.get("skipped_countries", [])],
        "capped": any(n >= config.LEAD_CAP_PER_COUNTRY for n in per_country.values()),
        # Which source answered for each country. A country with an official
        # register is searched there; the rest come off the map. Worth showing,
        # because the two do not find the same companies and a rep comparing
        # two searches should be able to see which one they are reading.
        "sources": [{"country": settings_store.country_label(code),
                     "source": name}
                    for code, name in sorted(
                        (criteria.get("sources") or {}).items())],
        "criteria": {
            "segments": [config.SEGMENT_SHORT.get(s, s) for s in criteria["segments"]],
            "cities": criteria.get("searched", []) or criteria.get("cities", []),
            "summary": criteria.get("summary", ""),
        },
    }


@router.get("/leads/searches")
def list_searches(session: Session = Depends(get_session),
                  user: User = Depends(current_user)):
    """What has already been looked for and found something, newest first.

    A search that put nothing on the list is left out. It is offered here as
    a filter, and a filter that shows an empty list is a wasted click: after a
    night of searching every province for six industries, the twelve newest
    were all zeros and the searches that had found anything were pushed out
    of sight.
    """
    records = session.exec(
        select(LeadSearch).where(LeadSearch.kept > 0)).all()
    users = {u.id: u for u in session.exec(select(User)).all()}

    # Only the ids, and only of what went into the pipeline: this runs on
    # every visit to the Leads screen, and reading the whole list for a count
    # was eight thousand rows to answer a question about a dozen.
    added = {}
    scope = visibility.lead_scope(session, user)
    if scope is None:
        for search_id in session.exec(
                select(Lead.search_id).where(Lead.status == "added")).all():
            if search_id:
                added[search_id] = added.get(search_id, 0) + 1
    else:
        # A rep sees a search for what it found on their own patch: the
        # count of their leads in it, and no search that found them nothing.
        kept = {}
        for search_id, country, segment, status in session.exec(
                select(Lead.search_id, Lead.country, Lead.segment, Lead.status)
                .where(Lead.search_id != None)).all():  # noqa: E711
            if not visibility.in_scope(scope, country, segment):
                continue
            kept[search_id] = kept.get(search_id, 0) + 1
            if status == "added":
                added[search_id] = added.get(search_id, 0) + 1
        records = [r for r in records if kept.get(r.id)]
    shown = kept if scope is not None else {}

    rows = []
    for record in sorted(records, key=lambda r: r.created_at, reverse=True)[:12]:
        keys = [k for k in (record.segments or "").split(",") if k]
        owner = users.get(record.user_id)
        rows.append({
            "id": record.id,
            "brief": record.brief,
            "cities": [c for c in (record.cities or "").split(",") if c],
            "segments": [{"key": k,
                          "short": config.SEGMENT_SHORT.get(k, k),
                          "color": config.SEGMENT_COLOR.get(k, "#94a3b8")}
                         for k in keys],
            "kept": shown.get(record.id, record.kept),
            "added": added.get(record.id, 0),
            "by": owner.name.split(" ")[0] if owner else None,
            "when": record.created_at.isoformat(),
        })
    return {"searches": rows}


def _in_band(lead: Lead, key: str) -> bool:
    """Whether a lead sits in one of the size bands.

    "Not known" is a band rather than a catch-all: four thousand of the leads
    on this list carry no headcount at all, so a size filter that silently
    treated them as small would be inventing the one number a rep is filtering
    on.
    """
    band = config.LEAD_SIZE_BAND.get(key)
    if band is None:
        return True
    if key == "unknown":
        return lead.field_staff is None
    if lead.field_staff is None:
        return False
    if band["min"] is not None and lead.field_staff < band["min"]:
        return False
    if band["max"] is not None and lead.field_staff > band["max"]:
        return False
    return True


def _reachable(lead: Lead, want: str) -> bool:
    site = bool((lead.website or "").strip())
    reach = bool((lead.phone or "").strip() or (lead.email or "").strip())
    if want == "site":
        return site
    if want == "reach":
        return reach
    if want == "both":
        return site and reach
    if want == "none":
        return not site and not reach
    return True


def _matches(lead: Lead, segments, countries, size, contact, needle) -> bool:
    """The filters the screen is showing, in one place.

    The list and Add all have to agree on this to the letter. They did not: Add
    all honoured the industry and the search but not the country, the size or
    the text, so filtering to Denmark and pressing it would have added every
    lead in the database.
    """
    if segments and lead.segment not in segments:
        return False
    if countries and (lead.country or "").upper() not in countries:
        return False
    if size and not _in_band(lead, size):
        return False
    if contact and not _reachable(lead, contact):
        return False
    if needle and needle not in " ".join(filter(None, [
            lead.name, lead.city or "", lead.street or "",
            lead.website or ""])).lower():
        return False
    return True


@router.get("/leads")
def list_leads(status: str = "new", segment: str = "", search_id: Optional[int] = None,
               country: str = "", size: str = "", contact: str = "", q: str = "",
               session: Session = Depends(get_session),
               user: User = Depends(current_user)):
    scope = visibility.lead_scope(session, user)
    leads = session.exec(select(Lead)).all()
    if scope is not None:
        # A rep's list is the leads that would land on their desk, and the
        # tallies above it count those, not the floor's.
        leads = [lead for lead in leads if visibility.lead_in_scope(scope, lead)]
    segments = {s for s in segment.split(",") if s}
    countries = {c.strip().upper() for c in country.split(",") if c.strip()}
    needle = q.strip().lower()

    counts = {"new": 0, "added": 0, "dismissed": 0}
    # What is on offer in this status, before the other filters narrow it: a
    # dropdown that only lists the countries still standing after you picked
    # one is a dropdown you cannot change your mind in.
    offer = {}
    rows = []
    for lead in leads:
        counts[lead.status] = counts.get(lead.status, 0) + 1
        if status and lead.status != status:
            continue
        if search_id and lead.search_id != search_id:
            continue
        code = (lead.country or "").upper()
        if code:
            offer[code] = offer.get(code, 0) + 1
        if not _matches(lead, segments, countries, size, contact, needle):
            continue
        rows.append(_row(lead))
    rows.sort(key=lambda row: -row["score"])
    # Best fit first, then the browser gets a page of it. Everything below
    # counts over the whole set: the tallies, the country list and Add all.
    gevonden = len(rows)
    rows = rows[:config.LEAD_PAGE]

    by_segment = {}
    for row in rows:
        by_segment[row["segment_short"]] = by_segment.get(row["segment_short"], 0) + 1
    return {
        "rows": rows, "counts": counts, "by_segment": by_segment,
        # What the filters match, against what is on screen. Without both
        # numbers "Add all 300" would be a lie on a list of seven thousand.
        "matching": gevonden,
        "page": config.LEAD_PAGE,
        "cap_per_country": config.LEAD_CAP_PER_COUNTRY,
        "countries": [{"key": code,
                       "label": settings_store.country_label(code, code),
                       "flag": settings_store.country_flag(code),
                       "count": offer[code]}
                      for code in sorted(offer, key=lambda c: -offer[c])],
        "size_bands": config.LEAD_SIZE_BANDS,
        # A rep sees their own patch only. Said, so an empty list on a rep
        # with no region reads as that and not as an empty database.
        "own_only": scope is not None,
        "no_region": scope is not None and not scope,
        # How many of the rows on screen actually carry a headcount. Without
        # this the size filter looks broken rather than unfed: most sources
        # publish no size at all, and a rep should be able to see that before
        # concluding there are no big companies in Belgium.
        "sized": sum(1 for row in rows if row["field_staff"]),
    }


@router.post("/leads/{lead_id}/add")
def add_to_pipeline(lead_id: int, session: Session = Depends(get_session),
                    user: User = Depends(current_user)):
    """Becomes a company and a deal at once, on the desk that covers it.

    The headcount, the customer's CRM and the first mail follow in the
    background (`after_push`). A rep who judged a lead worth having wants the
    next one, not twenty seconds of a button: the mail is in the deal by the
    time they open it.

    Only a single push gets the mail. `Add all` deliberately does not: three
    hundred drafts is three hundred model calls, and the board has a button
    for writing them in bulk when somebody wants that.
    """
    lead = session.get(Lead, lead_id)
    if lead is None or not visibility.lead_in_scope(
            visibility.lead_scope(session, user), lead):
        raise HTTPException(status_code=404, detail="No such lead")
    if lead.status == "added":
        raise HTTPException(status_code=400, detail="Already in the pipeline")

    # Only what decides that the lead is in the pipeline happens here: the
    # company, the contact, the deal. The headcount, the CRM and the first mail
    # each wait on somebody else's computer, so they follow in the background
    # and the rep gets the list back at once.
    owner = _push(session, lead, user, defer=True)
    preparing = False
    if lead.company_id:
        deal = session.exec(
            select(Deal).where(Deal.company_id == lead.company_id)).first()
        if deal is not None:
            after_push.schedule(deal.id, user.id, lead.score, lead.street,
                                lead.osm_id)
            preparing = True
    return {"lead": _row(lead), "company_id": lead.company_id,
            "owner": owner.name if owner else None, "preparing": preparing}


def _found_in(lead: Lead) -> str:
    """Where a lead came from, in the words the company record keeps."""
    kind = (lead.osm_id or "").split("/", 1)[0]
    return {
        "kbo": "Found in the Belgian register (KBO)",
        "brreg": "Found in the Norwegian register",
        "prh": "Found in the Finnish register",
        "cvr": "Found in the Danish register",
        "ovt": "Found in Overture Maps (open data, CDLA-Permissive-2.0)",
    }.get(kind, "Found on OpenStreetMap")


def _push(session: Session, lead: Lead, user: User,
          defer: bool = False) -> Optional[User]:
    """The work of turning one lead into a company and a deal.

    Its own function because the floor adds leads one at a time and in bulk, and
    the two must put the same thing in the pipeline: same contact, same routing,
    same opening stage.
    """
    company = session.exec(
        select(Company).where(Company.name == lead.name)).first()
    if company is None:
        company = Company(
            name=lead.name, segment=lead.segment, country=lead.country,
            city=lead.city, website=lead.website, field_staff=lead.field_staff,
            source_channel="outbound_mail",
            # What a first mail to them is written in. Stored rather than
            # derived every time, so it can be corrected on the record when the
            # country is right and the language is not.
            language=config.language_for(lead.country, lead.city),
            notes=_found_in(lead) + ": " + " ".join(
                part for part in [lead.street, lead.city] if part),
        )
        session.add(company)
        session.commit()
        session.refresh(company)

    # The mailbox came with the lead, so carry it across. Without a contact the
    # company lands in the pipeline unreachable, and the cold mail tab would have
    # nowhere to write to.
    contact = None
    if lead.email or lead.phone or lead.contact_email:
        contact = session.exec(
            select(Contact).where(Contact.company_id == company.id)).first()
        if contact is None:
            # A person if the search read one off their own site, a desk if it
            # did not. Never invented either way: what is written here was
            # published by the company, and where it was read from goes in the
            # notes so it can be answered for.
            if lead.contact_name and lead.contact_email:
                contact = Contact(
                    company_id=company.id,
                    name=lead.contact_name,
                    role_title=(lead.contact_role
                                or "Published on their website"),
                    email=lead.contact_email, phone=lead.phone,
                    notes=("Read off " + lead.contact_source
                           if lead.contact_source else None),
                    is_primary=True,
                )
            else:
                contact = Contact(
                    company_id=company.id,
                    name="Main contact",
                    role_title="Published contact details, no named person",
                    email=lead.email, phone=lead.phone, is_primary=True,
                )
            session.add(contact)
            session.commit()
            session.refresh(contact)
            # The mailbox the lead carried is worth keeping beside the person:
            # a cold mail goes to one of the two and a reply can come back to
            # either.
            if (lead.contact_email and lead.email
                    and lead.email.lower() != lead.contact_email.lower()):
                session.add(Contact(
                    company_id=company.id, name="Main contact",
                    role_title="Published contact details, no named person",
                    email=lead.email, phone=lead.phone, is_primary=False))
                session.commit()

    routed = owner_for(session, company.country, company.segment)
    owner_id = routed.id if routed else user.id
    if company.owner_id is None:
        company.owner_id = owner_id
        session.add(company)

    # Seats from the crew size when it is known, the starter figure when it is
    # not, and the deal says which. Twenty-four users on every prospect in the
    # pipeline is not a forecast, it is the same guess repeated.
    seats = (config.seats_for(company.field_staff, company.segment)
             or STARTER_SEATS)
    deal = Deal(
        company_id=company.id,
        primary_contact_id=contact.id if contact else None,
        seats_estimated=not config.seats_counted(company.field_staff,
                                                   company.segment),
        title=company.name + " - Sabertask rollout",
        worker_seats=seats["worker"],
        planner_seats=seats["planner"],
        admin_seats=seats["admin"],
        worker_rate=config.SEAT_RATE["worker"],
        planner_rate=config.SEAT_RATE["planner"],
        admin_rate=config.SEAT_RATE["admin"],
        enterprise_rate=config.SEAT_RATE["enterprise"],
        stage="lead", channel="outbound_mail", owner_id=owner_id,
        notes="Found with a lead search, not spoken to yet.",
    )
    apply_standard_step(deal, "lead", {})
    session.add(deal)
    session.commit()
    session.refresh(deal)
    log_stage_event(session, deal, None, "lead", user.id)

    lead.status = "added"
    lead.company_id = company.id
    session.commit()

    # Straight into the customer's own CRM, if they connected one. Their reps
    # live in HubSpot, so a prospect that only exists here is a prospect their
    # floor will never see. It cannot fail this call: adding a lead works
    # whether or not HubSpot answers, and a failure is kept on the connection.
    # On a single push this follows in the background with the headcount, so
    # the CRM is told the counted seats and not the starter figure.
    if not defer:
        hubspot_sync.push_quietly(session, deal, lead.score)
    return session.get(User, owner_id)


class AddAllIn(BaseModel):
    segment: str = ""
    search_id: Optional[int] = None
    country: str = ""
    size: str = ""
    contact: str = ""
    q: str = ""


@router.post("/leads/add-all")
def add_all(payload: AddAllIn, session: Session = Depends(get_session),
            user: User = Depends(current_user)):
    """Everything still waiting on the review list, in one go.

    Scoped by whatever the rep is looking at, not by everything ever found: a
    button that quietly also adds the leads behind a filter is a button nobody
    trusts twice.
    """
    segments = {s for s in payload.segment.split(",") if s}
    countries = {c.strip().upper() for c in payload.country.split(",") if c.strip()}
    needle = payload.q.strip().lower()
    leads = session.exec(select(Lead).where(Lead.status == "new")).all()
    scope = visibility.lead_scope(session, user)
    if scope is not None:
        leads = [lead for lead in leads if visibility.lead_in_scope(scope, lead)]

    owners = {}
    added = 0
    uncounted = []
    for lead in sorted(leads, key=lambda row: -row.score):
        if payload.search_id and lead.search_id != payload.search_id:
            continue
        if not _matches(lead, segments, countries, payload.size,
                        payload.contact, needle):
            continue
        owner = _push(session, lead, user)
        if owner:
            owners[owner.name.split(" ")[0]] = owners.get(owner.name.split(" ")[0], 0) + 1
        added += 1
        if lead.company_id and not lead.field_staff and len(uncounted) < 40:
            uncounted.append(lead.company_id)

    # The headcounts follow in the background, the best forty: the deals are
    # on the board at once and their seats settle over the next minutes.
    webfinder.count_later(uncounted)
    return {"added": added, "owners": owners}


@router.post("/leads/{lead_id}/dismiss")
def dismiss(lead_id: int, session: Session = Depends(get_session),
            user: User = Depends(current_user)):
    lead = session.get(Lead, lead_id)
    if lead is None or not visibility.lead_in_scope(
            visibility.lead_scope(session, user), lead):
        raise HTTPException(status_code=404, detail="No such lead")
    lead.status = "dismissed"
    session.commit()
    return _row(lead)
