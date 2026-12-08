"""SQLModel tables for Sabertask Sales.

Deliberately plain: every column is an int, str, float, bool, date or datetime
and the relations are foreign keys that the API joins in Python. That keeps the
module readable on Python 3.9, where `from __future__ import annotations`
together with SQLModel relationships is a known trap.
"""

from datetime import date, datetime
from typing import Optional

from sqlmodel import Field, SQLModel


def utcnow():
    return datetime.utcnow()


class User(SQLModel, table=True):
    """A Sabertask sales rep. Deals have an owner, reports break down per rep."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    email: str = Field(index=True, unique=True)
    password_hash: str
    title: Optional[str] = None
    role: str = Field(default="rep")  # rep | manager
    initials: Optional[str] = None
    color: str = Field(default="#4a5cb8")
    # What this person reads amounts in. Display only: every figure is
    # stored in the base currency, so two people can read one pipeline in
    # different money without either of them changing it.
    currency: str = Field(default="DKK")
    # Which industries this rep owns, as a comma-separated list of SEGMENTS keys.
    # The sales floor is split by industry, so this is what decides where a new
    # lead is routed. A manager leaves it empty and sees everything.
    segments: Optional[str] = None
    # Which countries this person covers, comma separated. This floor is run by
    # region, so this is what decides where a lead goes; `segments` only
    # settles which of two people in the same country takes it.
    regions: Optional[str] = None
    active: bool = Field(default=True)
    # This person's own booking page (a Google appointment schedule, Calendly,
    # anything with https). The "Book a discovery call" button in the mail they
    # send opens it, so a prospect who wants to talk lands in the calendar of
    # the person who wrote to them.
    booking_url: Optional[str] = None
    # An invited colleague holds a password nobody has until they set their own,
    # so these two are how a screen tells "waiting on them" from "signed in at
    # least once". Without them an account that never accepted looks identical
    # to one that did, and somebody keeps re-sending invitations into the void.
    invited_at: Optional[datetime] = None
    accepted_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class Company(SQLModel, table=True):
    """A prospect organisation. The field-service specifics (how many people in
    the field, how many sites they serve) are what the seat count is argued from."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    website: Optional[str] = None
    segment: Optional[str] = None       # a SEGMENTS key
    country: Optional[str] = None       # a COUNTRIES key
    city: Optional[str] = None
    size_band: Optional[str] = None     # a SIZE_BANDS key
    field_staff: Optional[int] = None   # people who would carry the mobile app
    sites: Optional[int] = None         # buildings / routes / sites serviced
    language: Optional[str] = None
    source_channel: Optional[str] = None
    current_tool: Optional[str] = None  # what they run today, the thing we displace
    notes: Optional[str] = None
    owner_id: Optional[int] = Field(default=None, foreign_key="user.id")
    # The same organisation in the customer's own CRM. Stored rather than
    # looked up every time, because it is what keeps a second sync from
    # creating a second company beside the one it made last week.
    hubspot_id: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Contact(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    name: str
    role_title: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    is_primary: bool = Field(default=False)
    hubspot_id: Optional[str] = Field(default=None, index=True)
    notes: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class Deal(SQLModel, table=True):
    """A subscription opportunity.

    Value is never a one-off number: seats on each role tier times that tier's
    rate gives MRR, and everything else (ACV, weighted forecast) is derived from
    it. The rates are stored on the deal so a discount survives a price change.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    primary_contact_id: Optional[int] = Field(default=None, foreign_key="contact.id")
    title: str

    plan: str = Field(default="standard")          # derived: enterprise seats -> enterprise
    worker_seats: int = Field(default=0)
    planner_seats: int = Field(default=0)
    admin_seats: int = Field(default=0)
    enterprise_seats: int = Field(default=0)
    worker_rate: float = Field(default=69.0)
    planner_rate: float = Field(default=139.0)
    admin_rate: float = Field(default=279.0)
    enterprise_rate: float = Field(default=0.0)    # "Custom" on their price list
    # Whether the seat count is arithmetic on a known headcount or the starter
    # figure. A forecast built on a number nobody checked is worse than one
    # that says which of the two it is, so every screen that shows the money
    # can show this beside it.
    seats_estimated: bool = Field(default=False)
    contract_months: int = Field(default=12)
    onboarding_fee: float = Field(default=0.0)

    hubspot_id: Optional[str] = Field(default=None, index=True)
    stage: str = Field(default="lead", index=True)
    probability: Optional[int] = None              # override; else the stage default
    channel: str = Field(default="outbound_mail")
    owner_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)

    next_action: Optional[str] = None
    next_action_date: Optional[date] = Field(default=None, index=True)
    last_touch_at: Optional[datetime] = None
    touch_count: int = Field(default=0)

    trial_started_on: Optional[date] = None
    expected_close_date: Optional[date] = None
    lost_reason: Optional[str] = None
    lost_reason_note: Optional[str] = None
    notes: Optional[str] = None

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    stage_changed_at: datetime = Field(default_factory=utcnow)
    won_at: Optional[datetime] = None
    lost_at: Optional[datetime] = None


class StageEvent(SQLModel, table=True):
    """Every stage move, so the funnel report can count deals that ever reached a
    stage rather than only the ones sitting in it right now."""

    id: Optional[int] = Field(default=None, primary_key=True)
    deal_id: int = Field(foreign_key="deal.id", index=True)
    from_stage: Optional[str] = None
    to_stage: str
    mrr: float = Field(default=0.0)
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=utcnow)


class Note(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    deal_id: int = Field(foreign_key="deal.id", index=True)
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    kind: str = Field(default="note")
    body: str
    created_at: datetime = Field(default_factory=utcnow)


class Task(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    title: str
    kind: str = Field(default="todo")
    priority: str = Field(default="normal")
    due_date: Optional[date] = Field(default=None, index=True)
    owner_id: Optional[int] = Field(default=None, foreign_key="user.id", index=True)
    deal_id: Optional[int] = Field(default=None, foreign_key="deal.id", index=True)
    company_id: Optional[int] = Field(default=None, foreign_key="company.id")
    client_id: Optional[int] = Field(default=None, foreign_key="client.id", index=True)
    notes: Optional[str] = None
    done: bool = Field(default=False, index=True)
    done_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class Quote(SQLModel, table=True):
    """An immutable snapshot of a deal's commercials at the moment it was sent.

    Editing the deal afterwards must never rewrite a document a customer is
    holding, so every figure is copied in rather than looked up.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    deal_id: int = Field(foreign_key="deal.id", index=True)
    number: str = Field(index=True, unique=True)
    plan: str
    worker_seats: int
    planner_seats: int
    admin_seats: int
    enterprise_seats: int = Field(default=0)
    worker_rate: float
    planner_rate: float
    admin_rate: float
    enterprise_rate: float = Field(default=0.0)
    contract_months: int
    onboarding_fee: float = Field(default=0.0)
    mrr: float
    acv: float
    company_name: str
    contact_name: Optional[str] = None
    contact_email: Optional[str] = None
    valid_until: date
    status: str = Field(default="draft")  # draft | sent | accepted | declined
    intro: Optional[str] = None
    terms: Optional[str] = None
    sent_at: Optional[datetime] = None
    decided_at: Optional[datetime] = None
    created_by: Optional[int] = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=utcnow)


class Client(SQLModel, table=True):
    """A won deal, after the handover. Opened automatically the moment a deal
    reaches `won`, so nothing has to be re-keyed."""

    id: Optional[int] = Field(default=None, primary_key=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    deal_id: Optional[int] = Field(default=None, foreign_key="deal.id", index=True)
    mrr: float = Field(default=0.0)
    seats: int = Field(default=0)
    started_on: Optional[date] = None
    go_live_on: Optional[date] = None
    next_meeting_date: Optional[date] = Field(default=None, index=True)
    last_meeting_on: Optional[date] = None
    health: str = Field(default="green")
    owner_id: Optional[int] = Field(default=None, foreign_key="user.id")
    status: str = Field(default="active", index=True)  # active | churned
    churned_on: Optional[date] = None
    churn_reason: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Meeting(SQLModel, table=True):
    """A logged post-sale check-in. Writing one rolls the client's next meeting
    date forward a month and restates their health."""

    id: Optional[int] = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="client.id", index=True)
    held_on: date
    summary: Optional[str] = None
    actions: Optional[str] = None
    health: Optional[str] = None
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=utcnow)


class MailDraft(SQLModel, table=True):
    """A cold mail for one deal: drafted here, sent by a person, logged on the way back.

    One row per deal, rewritten when a rep asks for a new draft. The body a rep
    edited is theirs, so a redraft only overwrites it when they ask for one.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    deal_id: int = Field(foreign_key="deal.id", index=True, unique=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    to_name: Optional[str] = None
    to_email: Optional[str] = None
    subject: str = Field(default="")
    body: str = Field(default="")
    written_by: str = Field(default="template")   # template | claude | rep
    status: str = Field(default="draft", index=True)  # draft | sent | skipped
    # 0 is the first mail, 1 and 2 the follow-ups. Once a mail goes and a
    # follow-up is due, this same row becomes that follow-up; what went is kept
    # in SentMail. `due_on` is the day the follow-up is planned for.
    step: int = Field(default=0)
    due_on: Optional[date] = None
    edited: bool = Field(default=False)
    sent_at: Optional[datetime] = None
    # Filled when the platform sent it itself: whose mailbox it left from and
    # the provider's id for it. Empty when a rep sent it by hand and logged it.
    sent_from: Optional[str] = None
    sent_by_id: Optional[int] = None
    message_id: Optional[str] = None
    skipped_reason: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class SentMail(SQLModel, table=True):
    """Every mail that left for a deal: the first one and each follow-up.

    The draft row is the mail being worked on; this is what actually went, so
    the Mail tab can show the whole thread and a follow-up can answer in it.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    deal_id: int = Field(foreign_key="deal.id", index=True)
    step: int = Field(default=0)
    to_email: Optional[str] = None
    subject: str = Field(default="")
    body: str = Field(default="")
    sent_at: datetime = Field(default_factory=utcnow)
    sent_from: Optional[str] = None
    sent_by_id: Optional[int] = None
    provider_id: Optional[str] = None   # Gmail's id for the message
    thread_id: Optional[str] = None     # Gmail's thread, which a follow-up joins
    header_id: Optional[str] = None     # the Message-ID we gave it


class Mailbox(SQLModel, table=True):
    """One user's own mailbox, connected so the platform can send as them.

    The permissions asked for are sending, and seeing who a mail is from and
    its subject (`gmail.metadata`), so the platform can tell a prospect has
    answered. Never the text of a mail. The token is stored encrypted and is
    never returned by any endpoint: the screens only ever learn that a mailbox
    is connected, which address it is, and whether replies can be seen.
    """

    user_id: int = Field(primary_key=True)
    provider: str = Field(default="google")
    email: str
    refresh_token: str                 # encrypted
    connected_at: datetime = Field(default_factory=utcnow)
    last_sent_at: Optional[datetime] = None
    last_error: Optional[str] = None
    # What Google granted, as it said it: space-separated scopes. Empty for a
    # mailbox connected before replies were asked for (2026-12-08).
    scopes: Optional[str] = None


class Lead(SQLModel, table=True):
    """A company found on the map, before anybody decided it is worth a deal.

    Kept apart from `Company` on purpose: a search turns up names nobody has
    looked at yet, and letting those straight into the pipeline would mean the
    floor's numbers include whatever OpenStreetMap happened to hold that day.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    osm_id: str = Field(index=True)
    name: str
    segment: str = Field(default="facility", index=True)
    country: Optional[str] = None
    city: Optional[str] = None
    street: Optional[str] = None
    website: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    field_staff: Optional[int] = None
    # The person behind the mailbox, when the company publishes one on its own
    # site. Read during the search, so a lead arrives knowing who to write to
    # rather than only where to write.
    contact_name: Optional[str] = None
    contact_role: Optional[str] = None
    contact_email: Optional[str] = None
    contact_source: Optional[str] = None
    score: int = Field(default=0, index=True)
    brief: Optional[str] = None
    search_id: Optional[int] = Field(default=None, foreign_key="leadsearch.id", index=True)
    status: str = Field(default="new", index=True)   # new | added | dismissed
    company_id: Optional[int] = Field(default=None, foreign_key="company.id")
    found_at: datetime = Field(default_factory=utcnow)


class LeadSearch(SQLModel, table=True):
    """One search, kept so the floor can see what has already been looked for.

    Two reps asking the same thing a week apart is wasted work, and a lead on
    its own does not say which brief turned it up.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    brief: str
    summary: Optional[str] = None
    segments: Optional[str] = None     # csv of industry keys
    cities: Optional[str] = None       # csv of the places actually searched
    found: int = Field(default=0)      # what the map returned
    kept: int = Field(default=0)       # what ended up on the review list
    user_id: Optional[int] = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=utcnow)


class RegisterCompany(SQLModel, table=True):
    """One company out of a country's official business register.

    Loaded from a published extract rather than fetched per search, because the
    countries that publish their register as a file do not also offer a query
    API: Belgium's is a four-gigabyte download. Filtered to the six industries
    this app sells into it is about thirty thousand rows, which is small enough
    to keep here and search in milliseconds.

    Countries whose register answers live (Norway, Finland) are not in this
    table at all. They are asked at search time, so their rows are never stale.

    `source` carries which extract this came from and when, because a register
    file is a snapshot: a company that closed last week is still in it, and a
    rep deserves to know how old the list is.
    """

    id: Optional[int] = Field(default=None, primary_key=True)
    country: str = Field(index=True)
    reg_id: str = Field(index=True)          # the official company number
    name: str
    nace: Optional[str] = None               # the register's own activity code
    segment: str = Field(default="facility", index=True)
    zipcode: Optional[str] = None
    city: Optional[str] = Field(default=None, index=True)
    # The state or province, as its postal code (TX, ON). Only North America
    # needs it: a search there is asked per state, and a city name alone does
    # not say which of the fifty Springfields it is.
    region: Optional[str] = None
    street: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    website: Optional[str] = None
    source: Optional[str] = None


class LeadWebSearch(SQLModel, table=True):
    """What one web search said about one lead, kept exactly as it came back.

    The answer is a claim, not a fact: a model read some search results and
    named a website and perhaps an address. Nothing in here is shown to
    anybody. A separate check fetches the pages themselves, and only what it
    finds standing on them is copied onto the lead. Keeping the raw answer
    means a lead is paid for once, and the check can be redone for free.
    """

    lead_id: int = Field(primary_key=True)
    asked_at: datetime = Field(default_factory=utcnow)
    model: str = Field(default="")
    answer: Optional[str] = None       # JSON: website, email, email_source
    results: Optional[str] = None      # JSON: the urls the search returned
    error: Optional[str] = None
    searches: int = Field(default=0)
    input_tokens: int = Field(default=0)
    output_tokens: int = Field(default=0)
    verified_at: Optional[datetime] = None
    outcome: Optional[str] = None      # what the check kept, in a few words


class AppSetting(SQLModel, table=True):
    """Settings somebody edited, kept in the database rather than in a file.

    The host this runs on has an ephemeral filesystem, so a JSON file next to
    the code would quietly reset the country set on every restart. The database
    is the one place that survives, so that is where it goes.
    """

    key: str = Field(primary_key=True)
    value: str = Field(default="")          # JSON
    updated_at: datetime = Field(default_factory=utcnow)
