"""Companies and their contacts."""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from .. import config, contact_finder, visibility
from ..auth import current_user
from ..db import get_session
from ..models import Client, Company, Contact, Deal, User
from ..routing import owner_for
from ..leadfinder import site_url
from ..serializers import company_dict, contact_dict, deal_dict, deal_mrr

router = APIRouter(prefix="/api", tags=["companies"])


# Stages where somebody is actively working the deal. A company sitting in one
# of these belongs on the board, not on the follow-up-later list.
BUSY_STAGES = {s["key"] for s in config.STAGES if s["key"] != "won"}


def _nurture_reason(own, client) -> Optional[str]:
    """Why this company is on the follow-up list, or None if it is not.

    Three ways in, and they are the three the floor actually means by "come
    back to this later": a deal somebody parked, a deal that was lost, and a
    client who left. Anything still being worked belongs on the board, and a
    paying client belongs under Clients.
    """
    if any(d.stage in BUSY_STAGES for d in own):
        return None
    if client is not None and client.status == "active":
        return None
    if any(d.stage == "nurture" for d in own):
        return "parked"
    if client is not None and client.status == "churned":
        return "churned"
    if any(d.stage == "lost" for d in own):
        return "lost"
    return None


@router.get("/companies")
def list_companies(segment: str = "", country: str = "", owner_id: Optional[int] = None,
                   q: str = "", scope: str = "",
                   session: Session = Depends(get_session),
                   user: User = Depends(current_user)):
    companies = session.exec(select(Company)).all()
    deals = session.exec(select(Deal)).all()
    users = {u.id: u for u in session.exec(select(User)).all()}
    clients = {c.company_id: c for c in session.exec(select(Client)).all()}
    contacts = session.exec(select(Contact)).all()

    deals_by_company = {}
    for deal in deals:
        deals_by_company.setdefault(deal.company_id, []).append(deal)
    primary_by_company = {}
    for contact in contacts:
        if contact.is_primary:
            primary_by_company[contact.company_id] = contact
        primary_by_company.setdefault(contact.company_id, contact)

    segments = {s for s in segment.split(",") if s}
    countries = {c for c in country.split(",") if c}
    needle = q.strip().lower()

    # A rep's list is the companies on their desk or with a deal of theirs.
    mine = visibility.own_company_ids(session, user)

    rows = []
    for company in companies:
        if mine is not None and company.id not in mine:
            continue
        if segments and company.segment not in segments:
            continue
        if countries and company.country not in countries:
            continue
        if owner_id and company.owner_id != owner_id:
            continue
        if needle and needle not in " ".join(filter(None, [
            company.name, company.city or "", company.website or "",
        ])).lower():
            continue

        own = deals_by_company.get(company.id, [])
        open_deals = [d for d in own if d.stage not in {"won", "lost"}]
        client = clients.get(company.id)
        contact = primary_by_company.get(company.id)
        reason = _nurture_reason(own, client)
        if scope == "nurture" and reason is None:
            continue
        rows.append(company_dict(company, users.get(company.owner_id), {
            "why": reason,
            "deal_count": len(own),
            "open_count": len(open_deals),
            "open_mrr": sum(deal_mrr(d) for d in open_deals),
            "stage": open_deals[0].stage if open_deals else (own[0].stage if own else None),
            "stage_label": config.STAGE_LABEL.get(
                open_deals[0].stage if open_deals else (own[0].stage if own else ""), ""),
            "is_client": client is not None and client.status == "active",
            "contact": contact_dict(contact) if contact else None,
        }))

    rows.sort(key=lambda r: (-(r["open_mrr"] or 0), r["name"]))

    by_segment = []
    for seg in config.SEGMENTS:
        picked = [r for r in rows if r["segment"] == seg["key"]]
        by_segment.append({
            "segment": seg["key"], "label": seg["label"], "short": seg["short"],
            "color": seg["color"], "count": len(picked),
            "mrr": sum(r["open_mrr"] or 0 for r in picked),
        })
    return {"companies": rows, "by_segment": by_segment, "count": len(rows)}


@router.get("/companies/{company_id}")
def get_company(company_id: int, session: Session = Depends(get_session),
                user: User = Depends(current_user)):
    company = session.get(Company, company_id)
    if not visibility.own_company(session, user, company):
        raise visibility.not_yours("company")
    users = {u.id: u for u in session.exec(select(User)).all()}
    deals = session.exec(select(Deal).where(Deal.company_id == company_id)).all()
    contacts = session.exec(select(Contact).where(Contact.company_id == company_id)).all()
    client = session.exec(select(Client).where(Client.company_id == company_id)).first()
    return {
        "company": company_dict(company, users.get(company.owner_id)),
        "deals": [deal_dict(d, company, users.get(d.owner_id)) for d in deals
                  if visibility.own_deal(user, d)],
        "contacts": [contact_dict(c) for c in contacts],
        "client_id": client.id if client else None,
    }


class CompanyIn(BaseModel):
    name: str
    website: Optional[str] = None
    segment: Optional[str] = None
    country: Optional[str] = None
    city: Optional[str] = None
    size_band: Optional[str] = None
    field_staff: Optional[int] = None
    sites: Optional[int] = None
    current_tool: Optional[str] = None
    source_channel: Optional[str] = None
    owner_id: Optional[int] = None
    notes: Optional[str] = None


@router.post("/companies")
def create_company(payload: CompanyIn, session: Session = Depends(get_session),
                   user: User = Depends(current_user)):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="A name is required")
    company = Company(**payload.dict())
    company.name = name
    # Typed by hand, so it arrives as "www.foo.be" as often as not, and an
    # address without a scheme is a link that points back at us.
    company.website = site_url(company.website)
    if company.owner_id is None:
        routed = owner_for(session, company.country, company.segment)
        company.owner_id = routed.id if routed else user.id
    session.add(company)
    session.commit()
    session.refresh(company)
    users = {u.id: u for u in session.exec(select(User)).all()}
    return company_dict(company, users.get(company.owner_id))


class CompanyPatch(BaseModel):
    name: Optional[str] = None
    website: Optional[str] = None
    segment: Optional[str] = None
    country: Optional[str] = None
    city: Optional[str] = None
    size_band: Optional[str] = None
    field_staff: Optional[int] = None
    sites: Optional[int] = None
    current_tool: Optional[str] = None
    source_channel: Optional[str] = None
    owner_id: Optional[int] = None
    notes: Optional[str] = None
    reroute: Optional[bool] = None


@router.patch("/companies/{company_id}")
def patch_company(company_id: int, payload: CompanyPatch,
                  session: Session = Depends(get_session),
                  user: User = Depends(current_user)):
    company = session.get(Company, company_id)
    if not visibility.own_company(session, user, company):
        raise visibility.not_yours("company")
    explicit = payload.dict(exclude_unset=True)
    reroute = explicit.pop("reroute", False)
    for field, value in explicit.items():
        setattr(company, field, value)
    if "website" in explicit:
        company.website = site_url(company.website)

    # Moving a company to another industry moves it to that industry's rep,
    # unless the caller named an owner in the same breath.
    if reroute and "owner_id" not in explicit:
        routed = owner_for(session, company.country, company.segment)
        if routed:
            company.owner_id = routed.id
            for deal in session.exec(select(Deal).where(Deal.company_id == company_id)).all():
                if deal.stage not in {"won", "lost"}:
                    deal.owner_id = routed.id
                    session.add(deal)

    company.updated_at = datetime.utcnow()
    session.add(company)
    session.commit()
    session.refresh(company)
    users = {u.id: u for u in session.exec(select(User)).all()}
    return company_dict(company, users.get(company.owner_id))


class ContactIn(BaseModel):
    name: str
    role_title: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    is_primary: bool = False
    notes: Optional[str] = None


@router.post("/companies/{company_id}/find-contact")
def find_contact(company_id: int, session: Session = Depends(get_session),
                 user: User = Depends(current_user)):
    """Who to write to, read off the company's own website.

    A lead arrives with a mailbox, not a person: info@, kontakt@, post@. Most
    companies publish the person somewhere anyway, with their job title beside
    their address, and this reads that page rather than guessing.

    On a button rather than on every push, and the reason is measured: twelve
    real sites off this very list published no person at all, only the mailbox
    the lead already had, while the fetching cost up to eight seconds. Automatic
    it would slow down every push to nearly always add nothing. On a button, a
    rep spends those seconds on the one company they care about.
    """
    company = session.get(Company, company_id)
    if not visibility.own_company(session, user, company):
        raise visibility.not_yours("company")
    known = session.exec(
        select(Contact).where(Contact.company_id == company_id)).all()
    had = {(c.email or "").lower() for c in known if c.email}

    try:
        read = contact_finder.find(company.website, next(iter(had), None))
    except Exception as error:      # noqa: BLE001 - never break a drawer for this
        raise HTTPException(status_code=400,
                            detail="Could not read their site: "
                                   + type(error).__name__)
    found = read["people"]

    # How many people they say they are, when nobody has filled it in yet. The
    # seat count is argued from this number, so it is worth more than the name.
    staff = None
    if read["field_staff"] and not company.field_staff:
        company.field_staff = read["field_staff"]
        session.add(company)
        staff = read["field_staff"]
        # A deal that was sitting on the starter figure can now be counted
        # properly. Only the ones still marked as an estimate: seats somebody
        # typed in by hand are theirs, and a sentence on a website does not
        # get to overrule them.
        counted = config.seats_for(staff, company.segment)
        if counted:
            for deal in session.exec(
                    select(Deal).where(Deal.company_id == company_id)).all():
                if deal.seats_estimated and deal.stage not in ("won", "lost"):
                    deal.worker_seats = counted["worker"]
                    deal.planner_seats = counted["planner"]
                    deal.admin_seats = counted["admin"]
                    deal.seats_estimated = not config.seats_counted(
                        staff, company.segment)
                    session.add(deal)

    added = []
    for person in found:
        if person["email"].lower() in had:
            continue
        contact = Contact(
            company_id=company_id,
            name=person["name"],
            # Where it came from, on the record. A name on a prospect has to be
            # answerable for: this one was published by the company itself, on
            # that page, on the day somebody pressed the button.
            role_title=(person["role"] or "Published on their website"),
            email=person["email"],
            # A suggestion, and said so on the record. The reader is right
            # most of the time behind this button and was badly wrong when it
            # ran unattended, so nothing it finds is used until a rep has
            # looked at it.
            notes=("Suggested by reading " + person["source"]
                   + ". Check the name before writing to them."),
            is_primary=False,
        )
        session.add(contact)
        had.add(person["email"].lower())
        added.append(contact)
    if added:
        session.commit()
        for contact in added:
            session.refresh(contact)

    if staff:
        session.commit()
    return {
        "found": len(found),
        "added": [contact_dict(c) for c in added],
        "field_staff": staff,
        "website": company.website,
        # Said plainly, because "0 found" on a company with no website is a
        # different thing from "0 found" on a company that publishes nobody.
        "reason": ("no website on file" if not company.website
                   else "nobody published" if not found else ""),
    }


@router.post("/companies/{company_id}/contacts")
def add_contact(company_id: int, payload: ContactIn,
                session: Session = Depends(get_session),
                user: User = Depends(current_user)):
    company = session.get(Company, company_id)
    if not visibility.own_company(session, user, company):
        raise visibility.not_yours("company")
    if payload.is_primary:
        for other in session.exec(select(Contact).where(Contact.company_id == company_id)).all():
            other.is_primary = False
            session.add(other)
    contact = Contact(company_id=company_id, **payload.dict())
    session.add(contact)
    session.commit()
    session.refresh(contact)
    return contact_dict(contact)
