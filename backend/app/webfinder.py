"""Asks the open web where a company lives, for leads with no way in.

A register knows a company exists and how many people it employs. It does not
know its website, and the map only knows the companies somebody drew on it. So
a few thousand leads sit on the list with a name and a town and nothing to
write to. One web search per lead finds most of their websites.

This costs money, a cent a search plus a little reading, so it never runs by
itself. It runs when the row `websearch` in the settings table says so, up to
the budget written in that row, and it says what it is doing in the row
`websearch_status`. Nobody can start it from the app.

What comes back is a claim. This module stores it and touches nothing else:
no lead gets a website or an address from here. That is the job of the check,
which fetches the pages and keeps only what is standing on them.
"""
import json
import os
import re
import threading
import time
from concurrent import futures
from datetime import datetime
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, select

from . import config, settings_store
from .db import engine
from .models import AppSetting, Lead, LeadWebSearch

ORDER_KEY = "websearch"
STATUS_KEY = "websearch_status"
POLL_SECONDS = 30
BATCH = 12
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_BUDGET = 25.0
DEFAULT_WORKERS = 4
SEARCH_PRICE = 0.01                 # dollars per search, every model
# Dollars per million tokens in and out. A model that is not in here is
# counted at the dearest rate, so the budget errs towards stopping early.
TOKEN_PRICE = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
}
# After this many failures in a row something is wrong that waiting does not
# fix: no key, no credit, a model name that does not exist.
GIVE_UP_AFTER = 15

SYSTEM = (
    "You look up one company. Search the web once for it, then answer with "
    "one JSON object and nothing else:\n"
    '{"website": "https://...", "email": "...", "email_source": "https://..."}\n'
    "website: the company's own website. Not a directory, a register, a map, "
    "a review site or a social media page. null when the results do not show "
    "one that clearly belongs to this company in this town.\n"
    "email: a general contact address of the company that appears literally "
    "in the search results. Never build one from a domain and never guess. "
    "null when none appears.\n"
    "email_source: the address of the page where that e-mail address stands. "
    "null when email is null.\n"
    "A company with the same name in another country or town is a different "
    "company: answer null rather than naming it."
)


# A deeper look, for the leads a single search found nothing for. Several
# searches, in the country's own language, and the directories that list the
# company are allowed as a way to its own site, never as the answer.
DEEP_SYSTEM = (
    "You look up one company in depth. You may search up to {searches} times. "
    "Search in the language of the company's country as well as in English. "
    "When a registration number is given, search for it too: national company "
    "directories (in Finland finder.fi, asiakastieto.fi, kauppalehti.fi, "
    "yritystele.fi, fonecta.fi) list it beside the company's own website and "
    "phone number. Use a directory to find the company's own website, but never "
    "answer a directory, a register, a map, a review site or a social media "
    "page as the website.\n"
    "Then answer with one JSON object and nothing else:\n"
    '{{"website": "https://...", "email": "...", "email_source": "https://...", '
    '"phone": "...", "phone_source": "https://..."}}\n'
    "website: the company's own website, or null.\n"
    "email: a general contact address of the company (info@, toimisto@, "
    "asiakaspalvelu@, myynti@, or the one the company publishes as its contact) "
    "that appears literally in the search results. Never build one from a "
    "domain and never guess. null when none appears.\n"
    "phone: the company's phone number as written in the results, or null.\n"
    "email_source and phone_source: the address of the page where each one "
    "stands, or null.\n"
    "A company with the same name in another town, or with another registration "
    "number, is a different company: answer null for it."
)


def _read(key: str) -> dict:
    """Straight from the table, because the row is written from outside and a
    cached copy would never see it change."""
    with Session(engine) as session:
        row = session.get(AppSetting, key)
        if row is None or not row.value:
            return {}
        try:
            value = json.loads(row.value)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}


def _write(key: str, value: dict) -> None:
    with Session(engine) as session:
        row = session.get(AppSetting, key) or AppSetting(key=key)
        row.value = json.dumps(value)
        row.updated_at = datetime.utcnow()
        session.add(row)
        session.commit()


def _say(state: str, **more) -> None:
    status = _totals()
    status.update({"state": state, "at": datetime.utcnow().isoformat() + "Z"})
    status.update(more)
    try:
        _write(STATUS_KEY, status)
    except Exception as error:      # noqa: BLE001 - reporting must not kill the run
        print("[websearch] could not write the status: " + type(error).__name__)


def _totals() -> dict:
    """What has been spent so far, counted from the rows and not from memory,
    so a restart in the middle of the night does not reset the bill."""
    asked = searches = tokens_in = tokens_out = named = 0
    cost = 0.0
    with Session(engine) as session:
        for model, count, searched, read, wrote in session.exec(
                select(LeadWebSearch.model, func.count(),
                       func.sum(LeadWebSearch.searches),
                       func.sum(LeadWebSearch.input_tokens),
                       func.sum(LeadWebSearch.output_tokens))
                .group_by(LeadWebSearch.model)).all():
            rate_in, rate_out = TOKEN_PRICE.get(model, (4.0, 20.0))
            asked += count
            searches += searched or 0
            tokens_in += read or 0
            tokens_out += wrote or 0
            cost += ((searched or 0) * SEARCH_PRICE + (read or 0) * rate_in / 1e6
                     + (wrote or 0) * rate_out / 1e6)
        named = session.exec(
            select(func.count()).select_from(LeadWebSearch)
            .where(LeadWebSearch.answer.like('%"website": "%'))).one()
    return {"asked": asked, "named_a_site": named, "searches": searches,
            "input_tokens": tokens_in, "output_tokens": tokens_out,
            "spent_usd": round(cost, 2)}


def _next_leads(limit: int) -> list:
    """The best leads first, so that if the budget runs out it ran out on the
    ones that mattered least."""
    with Session(engine) as session:
        done = select(LeadWebSearch.lead_id)
        rows = session.exec(
            select(Lead)
            .where(Lead.status == "new")
            .where((Lead.email == None) | (Lead.email == ""))   # noqa: E711
            .where(Lead.id.notin_(done))
            .order_by(Lead.score.desc(), Lead.id)
            .limit(limit)).all()
        return [{"id": lead.id, "name": lead.name, "city": lead.city,
                 "street": lead.street, "country": lead.country,
                 "segment": lead.segment, "website": lead.website,
                 "osm_id": lead.osm_id} for lead in rows]


def _named_leads(ids: list, started_at: str, limit: int) -> list:
    """The leads an order names, that this order has not asked yet. A lead
    asked by an earlier, shallower pass is asked again: that is the point."""
    since = datetime.fromisoformat(started_at.rstrip("Z"))
    with Session(engine) as session:
        asked = {row.lead_id: row.asked_at for row in session.exec(
            select(LeadWebSearch).where(LeadWebSearch.lead_id.in_(ids))).all()}
        wanted = [i for i in ids if i not in asked or asked[i] < since][:limit]
        rows = session.exec(select(Lead).where(Lead.id.in_(wanted))).all() if wanted else []
        by_id = {lead.id: lead for lead in rows}
        return [{"id": lead.id, "name": lead.name, "city": lead.city,
                 "street": lead.street, "country": lead.country,
                 "segment": lead.segment, "website": lead.website,
                 "osm_id": lead.osm_id}
                for lead in (by_id.get(i) for i in wanted) if lead is not None]


def _cost(row: dict) -> float:
    rate_in, rate_out = TOKEN_PRICE.get(row.get("model"), (4.0, 20.0))
    return (row.get("searches", 0) * SEARCH_PRICE
            + row.get("input_tokens", 0) * rate_in / 1e6
            + row.get("output_tokens", 0) * rate_out / 1e6)


def _facts(lead: dict) -> str:
    country = settings_store.country_label(lead["country"] or "",
                                           lead["country"] or "")
    lines = ["Company: " + lead["name"]]
    if lead["street"]:
        lines.append("Street: " + lead["street"])
    if lead["city"]:
        lines.append("Town: " + lead["city"])
    if country:
        lines.append("Country: " + country)
    lines.append("Line of work: " + config.SEGMENT_LABEL.get(lead["segment"],
                                                             lead["segment"]))
    # A register lead carries its registration number, which a company's own
    # site often prints in the footer and a namesake's never does.
    kind, _, number = (lead["osm_id"] or "").partition("/")
    if number and kind not in ("node", "way", "relation", "ovt"):
        lines.append("Registration number: " + number)
    if lead["website"]:
        lines.append("Website already known: " + lead["website"]
                     + " (find the contact address)")
    return "\n".join(lines)


def _ask(client, model: str, lead: dict, deep: int = 0) -> dict:
    """One answer, from one search or, when `deep` is a number, up to that many.
    Returns what to store, never raises."""
    tool = {"type": "web_search_20250305", "name": "web_search",
            "max_uses": max(1, deep) if deep else 1}
    if lead["country"] and re.fullmatch(r"[A-Z]{2}", lead["country"]):
        tool["user_location"] = {"type": "approximate", "country": lead["country"]}
    row = {"lead_id": lead["id"], "model": model, "answer": None, "results": None,
           "error": None, "searches": 0, "input_tokens": 0, "output_tokens": 0,
           "fatal": False}
    try:
        response = client.messages.create(
            model=model, max_tokens=2000 if deep else 1000,
            system=DEEP_SYSTEM.format(searches=deep) if deep else SYSTEM,
            tools=[tool], messages=[{"role": "user", "content": _facts(lead)}])
    except Exception as error:      # noqa: BLE001 - the caller counts these
        name = type(error).__name__
        row["error"] = (name + ": " + str(error))[:300]
        # No key, no permission, no credit, no such model: asking again for
        # the next lead gets the same answer and should stop the run.
        row["fatal"] = name in ("AuthenticationError", "PermissionDeniedError",
                                "NotFoundError", "BadRequestError")
        return row

    usage = getattr(response, "usage", None)
    row["input_tokens"] = getattr(usage, "input_tokens", 0) or 0
    row["output_tokens"] = getattr(usage, "output_tokens", 0) or 0
    tools_used = getattr(usage, "server_tool_use", None)
    row["searches"] = getattr(tools_used, "web_search_requests", 0) or 0

    text, urls = "", []
    for block in response.content:
        kind = getattr(block, "type", "")
        if kind == "text":
            text += block.text
        elif kind == "web_search_tool_result":
            content = getattr(block, "content", None)
            if isinstance(content, list):
                for hit in content:
                    url = getattr(hit, "url", None)
                    if url:
                        urls.append({"url": url,
                                     "title": (getattr(hit, "title", "") or "")[:160]})
    row["results"] = json.dumps(urls[:20])
    # The last object in the answer: a model that thinks aloud first can put
    # an earlier brace in the text.
    match = None
    for found in re.finditer(r"\{[^{}]*\}", text, re.DOTALL):
        match = found
    try:
        answer = json.loads(match.group(0)) if match else None
    except ValueError:
        answer = None
    if isinstance(answer, dict):
        row["answer"] = json.dumps({key: answer.get(key) for key in
                                    ("website", "email", "email_source",
                                     "phone", "phone_source")})
    else:
        row["error"] = "no JSON in the answer: " + text[:200]
    return row


# ------------------------------------------------------------ headcount ---
# How many people a company employs, looked up when it enters the pipeline.
# Without it every deal starts on the same starter figure, and a forecast made
# of the same guess repeated is not a forecast.
# What every headcount answer looks like, one search or several.
_STAFF_ANSWER = (
    "Then answer with one JSON object and nothing else:\n"
    '{"employees": 22, "source": "https://...", "quote": "..."}\n'
    "employees: an exact figure for this company itself, taken from a "
    "business register, its annual accounts or its own website. null when "
    "the results give no such figure.\n"
    "source: the address of the page the figure stands on.\n"
    "quote: the words on that page that the figure stands in, copied.\n"
    "Answer null for employees when all you find is a range such as 10-49, "
    "an estimate by a data broker, or the figure of a parent group or a "
    "franchise network that this company is one branch of. A company with "
    "the same name in another town or country is a different company: "
    "answer null rather than using its figure."
)
STAFF_SYSTEM = (
    "You look up how many people one company employs. Search the web for "
    "the company's name and town together with the words for number of "
    "employees in the language of its country (antal anställda, antall "
    "ansatte, antal ansatte, henkilöstö, aantal medewerkers, number of "
    "employees). " + _STAFF_ANSWER
)
# The deeper look a single push gets. A rep who picked this one lead wants its
# seats counted, and one search found a figure for about one company in nine:
# the figure is usually there, on a register site the first search did not
# reach. So the model gets several searches and is told where each country
# writes its headcounts down, starting from the registration number.
STAFF_DEEP_SYSTEM = (
    "You look up how many people one company employs, in depth. You may "
    "search up to {searches} times; stop as soon as you have the figure. "
    "When a registration number is given, search for it first: register "
    "sites list the company under it, and a namesake never has the same "
    "number. Then search for the name and town together with the words for "
    "number of employees in the language of its country (antal anställda, "
    "antall ansatte, antal ansatte, henkilöstö, aantal medewerkers, nombre "
    "de travailleurs, number of employees). Where this country writes it "
    "down: {where}. A directory that copies the figure from the register or "
    "from the annual accounts counts as the register. When the accounts give "
    "an average in full-time equivalents such as 12,4, answer the whole "
    "number in front of the decimal sign. "
)
STAFF_WHERE = {
    "BE": "companyweb.be and trends.be, which copy the annual accounts filed "
          "at the National Bank (the social balance sheet: gemiddeld aantal "
          "werknemers, nombre moyen de travailleurs); search them with the "
          "enterprise number",
    "NL": "the company's own website (over ons, ons team, vacatures) and Dutch "
          "company directories that quote the trade register (werkzame "
          "personen)",
    "DK": "proff.dk and the annual report (gennemsnitligt antal "
          "beskæftigede, antal ansatte)",
    "NO": "proff.no, purehelp.no and the Enhetsregisteret at brreg.no "
          "(antall ansatte)",
    "SE": "allabolag.se, proff.se and ratsit.se (antal anställda)",
    "FI": "finder.fi, asiakastieto.fi, kauppalehti.fi and yritystele.fi "
          "(henkilöstö, henkilökunta)",
    "US": "the company's own website (about us, our team, careers), local "
          "news and press releases about the company",
    "CA": "the company's own website (about us, our team, careers), local "
          "news and press releases about the company",
}
STAFF_WHERE_ELSEWHERE = ("the company's own website and the business "
                         "register of its country")
# Sites that sell modelled figures. Their number looks exact and is a guess.
BROKERS = (
    "zoominfo.", "rocketreach.", "owler.", "apollo.io", "lusha.",
    "signalhire.", "datanyze.", "growjo.", "crunchbase.", "linkedin.",
    "neverbounce.", "themanifest.", "clutch.co", "dnb.com", "glassdoor.",
    "indeed.", "kompass.", "funnelfeedr.", "leadiq.", "seamless.ai",
    "cbinsights.", "pitchbook.", "craft.co", "comparably.", "facebook.",
    "starofservice.", "yelp.", "bbb.org",
)
HEADCOUNT_MODEL = os.getenv("HEADCOUNT_MODEL", DEFAULT_MODEL)
HEADCOUNT_SEARCHES = int(os.getenv("HEADCOUNT_SEARCHES", "1"))
# A single push looks deeper than a bulk one: forty leads at four searches each
# is money nobody asked to spend, one lead a rep chose is not.
HEADCOUNT_DEEP_SEARCHES = int(os.getenv("HEADCOUNT_DEEP_SEARCHES", "4"))


def headcount_enabled() -> bool:
    return (os.getenv("HEADCOUNT_LOOKUP", "1") != "0"
            and bool((os.getenv("ANTHROPIC_API_KEY") or "").strip()))


def _page_text(url: str) -> Optional[str]:
    try:
        import httpx
        response = httpx.get(url, timeout=5.0, follow_redirects=True,
                             headers={"User-Agent": "sabertask-sales/1.0",
                                      "Accept": "text/html,*/*"})
    except Exception:           # noqa: BLE001 - not being able to read is an answer
        return None
    if response.status_code >= 400:
        return None
    text = re.sub(r"<[^>]+>", " ", response.text[:600000])
    return re.sub(r"\s+", " ", text)


def headcount(company: dict, client=None,
              searches: Optional[int] = None) -> Optional[dict]:
    """{"employees", "source", "quote", "reread"} or None. Never raises.

    One search, about a cent, unless `searches` allows more. The figure is kept only when it is exact, comes
    with the page it stands on and the words around it, and that page is not
    a data broker's. The page is then read back: if it answers and the figure
    is nowhere on it, the figure is dropped.
    """
    return headcount_explained(company, client, searches)["found"]


def headcount_explained(company: dict, client=None,
                        searches: Optional[int] = None) -> dict:
    """The same lookup, with what the model said and why it was or was not
    kept: {"found", "answer", "why"}."""
    searches = max(1, int(searches or HEADCOUNT_SEARCHES))
    deep = searches > 1
    out = {"found": None, "answer": None, "why": "", "searches": searches}
    if client is None:
        if not headcount_enabled():
            out["why"] = "no key, or switched off"
            return out
        try:
            import anthropic
            client = anthropic.Anthropic(
                api_key=os.getenv("ANTHROPIC_API_KEY").strip(),
                max_retries=1, timeout=120.0 if deep else 40.0)
        except Exception as error:       # noqa: BLE001
            out["why"] = type(error).__name__
            return out
    lead = {"id": 0, "name": company.get("name") or "",
            "street": company.get("street"), "city": company.get("city"),
            "country": company.get("country"),
            "segment": company.get("segment") or "",
            "website": company.get("website"),
            "osm_id": company.get("osm_id") or ""}
    tool = {"type": "web_search_20250305", "name": "web_search",
            "max_uses": searches}
    if lead["country"] and re.fullmatch(r"[A-Z]{2}", lead["country"]):
        tool["user_location"] = {"type": "approximate", "country": lead["country"]}
    try:
        facts = _facts(lead).replace(" (find the contact address)", "")
        system = STAFF_SYSTEM
        if deep:
            where = STAFF_WHERE.get(lead["country"] or "", STAFF_WHERE_ELSEWHERE)
            system = (STAFF_DEEP_SYSTEM.format(searches=searches, where=where)
                      + _STAFF_ANSWER)
        response = client.messages.create(
            model=HEADCOUNT_MODEL, max_tokens=2000 if deep else 1200,
            system=system, tools=[tool],
            messages=[{"role": "user", "content": facts}])
        text = "".join(block.text for block in response.content
                       if getattr(block, "type", "") == "text")
        # The last object in the answer: the model sometimes thinks aloud
        # first, and an earlier brace would swallow the real one.
        answer = None
        for match in re.finditer(r"\{[^{}]*\}", text, re.DOTALL):
            try:
                answer = json.loads(match.group(0))
            except ValueError:
                continue
        out["answer"] = answer if answer is not None else text[-300:]
    except Exception as error:      # noqa: BLE001 - a push must not fail on this
        print("[headcount] " + lead["name"] + ": " + type(error).__name__
              + ": " + str(error)[:120])
        out["why"] = type(error).__name__ + ": " + str(error)[:160]
        return out
    if not isinstance(answer, dict):
        out["why"] = "no JSON in the answer"
        return out
    number, source = answer.get("employees"), str(answer.get("source") or "")
    quote = str(answer.get("quote") or "").strip()
    if isinstance(number, bool) or not isinstance(number, int):
        out["why"] = "no exact figure"
        return out
    # Nought is allowed through here only to be checked against the page: the
    # accounts write 0,8 FTE for a one-person firm and the model reads it as 0.
    if not 0 <= number <= 20000 or not source.startswith("http") or not quote:
        out["why"] = "figure without a page or without its words"
        return out
    if any(word in source.lower() for word in BROKERS):
        out["why"] = "a data broker's figure"
        return out
    # The figure has to be in the words it was quoted from, written the way
    # any of these countries writes it: 1650, 1 650, 1.650 or 1,650.
    digits = re.sub(r"(?<=\d)[ .,\u00a0\u202f](?=\d{3})", "", quote)
    if not re.search(r"(?<!\d)" + str(number) + r"(?!\d)", digits):
        out["why"] = "the figure is not in the quoted words"
        return out
    page = _page_text(source)
    reread = False
    if page and len(page) > 500:
        flat = re.sub(r"(?<=\d)[ .,\u00a0\u202f](?=\d{3})", "", page)
        whole = number >= 1 and re.search(
            r"(?<!\d)" + str(number) + r"(?!\d)", flat)
        if not whole:
            # The accounts give an average with a decimal, 172,8 FTE, and the
            # model rounds it to 173 and quotes its own rounding. What is kept
            # then is what the page says, cut to the whole people, with the
            # page's own words as the quote.
            decimal = _fte_on_page(number, flat)
            if decimal is None:
                out["why"] = "the page answers and the figure is not on it"
                return out
            number, quote = decimal
        reread = True
    elif number < 1:
        out["why"] = "figure without a page or without its words"
        return out
    out["found"] = {"employees": number, "source": source, "quote": quote[:200],
                    "reread": reread}
    out["why"] = "kept"
    return out


# The words a headcount stands beside, in the languages of the markets.
STAFF_WORDS = (r"(?:FTE|VTE|ETP|full[- ]time|werknemers|medewerkers|employees|"
               r"travailleurs|ansatte|anställda|beskæftigede|henkilö)")


def _fte_on_page(number: int, flat: str) -> Optional[tuple]:
    """(whole people, the page's words) when the page writes the figure with a
    decimal, as annual accounts do: 172,8 FTE for an answer of 172 or 173.
    Below one it is one person. Only right in front of a word for staff, so a
    turnover or a percentage of the same digits is never taken for a headcount."""
    for whole in (number, number - 1):
        if whole < 0:
            continue
        match = re.search(r"(?<![\d.,])" + str(whole) + r"[.,]\d(?!\d)"
                          + r"(?=\s{0,3}" + STAFF_WORDS + ")", flat, re.I)
        if match:
            words = flat[max(0, match.start() - 60):match.end() + 60].strip()
            return max(1, whole), words
    return None


def headcount_note(found: dict) -> str:
    return (str(found["employees"]) + " employees, per " + found["source"]
            + ': "' + found["quote"] + '"'
            + ("" if found["reread"] else " (the page could not be read back)"))


def recount_seats(session: Session, company) -> int:
    """Puts the seats of this company's open deals on its headcount. Only the
    deals still sitting on an estimate: seats somebody typed in are theirs."""
    from .models import Deal
    counted = config.seats_for(company.field_staff, company.segment)
    if not counted:
        return 0
    changed = 0
    for deal in session.exec(select(Deal).where(Deal.company_id == company.id)).all():
        if deal.seats_estimated and deal.stage not in ("won", "lost"):
            deal.worker_seats = counted["worker"]
            deal.planner_seats = counted["planner"]
            deal.admin_seats = counted["admin"]
            deal.seats_estimated = not config.seats_counted(
                company.field_staff, company.segment)
            session.add(deal)
            changed += 1
    return changed


def count_company(session: Session, company, street: Optional[str] = None,
                  osm_id: Optional[str] = None,
                  searches: Optional[int] = None) -> Optional[dict]:
    """Looks the headcount up, writes it on the company with where it came
    from, and recounts the open deals. Returns what was found, or None."""
    if company.field_staff or company.segment in config.SEAT_SEGMENTS_WITHOUT_CREW:
        return None
    found = headcount({"name": company.name, "city": company.city,
                       "country": company.country, "segment": company.segment,
                       "website": company.website, "street": street,
                       "osm_id": osm_id}, searches=searches)
    if not found:
        return None
    company.field_staff = found["employees"]
    company.notes = ((company.notes + "\n") if company.notes else "") \
        + headcount_note(found)
    session.add(company)
    recount_seats(session, company)
    session.commit()
    return found


def count_later(company_ids: list) -> None:
    """The same lookup for a bulk push, after the answer has gone back: forty
    searches are several minutes and nobody should wait on a button for that."""
    from .models import Company

    def work():
        for company_id in company_ids:
            try:
                with Session(engine) as session:
                    company = session.get(Company, company_id)
                    if company is not None:
                        count_company(session, company)
            except Exception as error:      # noqa: BLE001
                print("[headcount] " + type(error).__name__ + ": " + str(error)[:120])

    if company_ids and headcount_enabled():
        threading.Thread(target=work, name="headcount", daemon=True).start()


PIPELINE_KEY = "headcount_pipeline"


def _pipeline_pass() -> None:
    """Every open deal that still sits on the starter figure, looked up once.
    Ordered through the settings table like the search, and it writes what it
    found for each company into the same row."""
    from .models import Company, Deal
    order = _read(PIPELINE_KEY)
    if order.get("state") != "run":
        return
    if not headcount_enabled():
        _write(PIPELINE_KEY, {"state": "blocked", "why": "no key or switched off"})
        return
    # A dry run on named companies: looks them up and writes down the answer,
    # touching no record. For checking the lookup where the key is.
    searches = int(order.get("searches") or HEADCOUNT_SEARCHES)
    if order.get("probe"):
        tried = [dict(headcount_explained(company, searches=searches),
                      company=company.get("name"))
                 for company in order["probe"][:10] if isinstance(company, dict)]
        _write(PIPELINE_KEY, {"state": "probed", "results": tried})
        return
    results = []
    with Session(engine) as session:
        ids = []
        for deal in session.exec(select(Deal).where(Deal.seats_estimated == True)).all():  # noqa: E712
            if deal.stage not in ("won", "lost") and deal.company_id not in ids:
                ids.append(deal.company_id)
    for company_id in ids[:int(order.get("max") or 80)]:
        with Session(engine) as session:
            company = session.get(Company, company_id)
            if company is None or company.field_staff:
                continue
            name = company.name
            try:
                found = count_company(session, company, searches=searches)
            except Exception as error:      # noqa: BLE001
                found = {"error": type(error).__name__ + ": " + str(error)[:120]}
            results.append({"company": name, "found": found})
    _write(PIPELINE_KEY, {"state": "done", "results": results,
                          "at": datetime.utcnow().isoformat() + "Z"})


def _run(order: dict) -> str:
    """Works until the list is empty, the budget is spent, the order changes or
    something is wrong. Returns the state it ended in."""
    key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
    if not key:
        return "blocked: no ANTHROPIC_API_KEY on this host"
    try:
        import anthropic
    except ImportError:
        return "blocked: the anthropic package is not installed"
    client = anthropic.Anthropic(api_key=key, max_retries=4, timeout=90.0)

    model = str(order.get("model") or DEFAULT_MODEL)
    budget = float(order.get("budget_usd") or DEFAULT_BUDGET)
    workers = max(1, min(int(order.get("workers") or DEFAULT_WORKERS), 8))
    limit = int(order.get("max_leads") or 0)
    # A named order: these leads, asked again, more deeply, with a budget of
    # its own counted from what this order spent and not from the whole bill.
    named = [int(i) for i in (order.get("lead_ids") or []) if str(i).isdigit()]
    deep = max(0, min(int(order.get("deep") or 0), 6))
    if named and not order.get("started_at"):
        order["started_at"] = datetime.utcnow().isoformat() + "Z"
        order["order_spent_usd"] = 0.0
        order["order_asked"] = 0
        _write(ORDER_KEY, order)
    failures = 0
    while True:
        _pipeline_pass()
        now = _read(ORDER_KEY)
        if now.get("state") != "run":
            return "stopped"
        if named:
            if float(now.get("order_spent_usd") or 0) >= budget:
                return "budget reached"
            leads = _named_leads(named, now["started_at"], BATCH)
        else:
            spent = _totals()
            if spent["spent_usd"] >= budget:
                return "budget reached"
            if limit and spent["asked"] >= limit:
                return "lead limit reached"
            room = BATCH if not limit else min(BATCH, limit - spent["asked"])
            leads = _next_leads(room)
        if not leads:
            return "done"
        with futures.ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(lambda lead: _ask(client, model, lead, deep), leads))
        fatal = None
        spent_now = 0.0
        asked_now = 0
        with Session(engine) as session:
            for row in rows:
                if row.pop("fatal"):
                    fatal = row["error"]
                # A call that failed before it searched cost nothing and said
                # nothing, so the lead stays in the queue for another try.
                if row["error"] and not row["searches"] and not row["answer"]:
                    failures += 1
                    continue
                failures = 0
                spent_now += _cost(row)
                asked_now += 1
                # Asked before: the bill so far stays on the row, so the
                # totals keep counting what was spent on this lead in all.
                before = session.get(LeadWebSearch, row["lead_id"])
                if before is not None:
                    row["searches"] += before.searches
                    row["input_tokens"] += before.input_tokens
                    row["output_tokens"] += before.output_tokens
                    row["asked_at"] = datetime.utcnow()
                session.merge(LeadWebSearch(**row))
            session.commit()
        if named:
            now = _read(ORDER_KEY)
            now["order_spent_usd"] = round(float(now.get("order_spent_usd") or 0)
                                           + spent_now, 4)
            now["order_asked"] = int(now.get("order_asked") or 0) + asked_now
            _write(ORDER_KEY, now)
        if fatal:
            return "blocked: " + fatal
        if failures >= GIVE_UP_AFTER:
            return "blocked: " + str(failures) + " calls failed in a row, last: " \
                   + str(rows[-1]["error"])
        _say("running", model=model, budget_usd=budget)
        if failures:
            time.sleep(20)


# When somebody last used the app. The worker only looks at the database
# while that is recent: a row read every half minute through the night keeps
# the database awake, and an awake database is paid for by the hour. An order
# placed while nobody is in the app is picked up by the next visit to any page.
QUIET_AFTER = 15 * 60
_last_seen = time.time()        # the boot itself counts: an order may be waiting


def poke() -> None:
    """Somebody is using the app."""
    global _last_seen
    _last_seen = time.time()


def _awake() -> bool:
    return time.time() - _last_seen < QUIET_AFTER


def _loop() -> None:
    last = None
    while True:
        if not _awake():
            time.sleep(POLL_SECONDS)
            continue
        try:
            _pipeline_pass()
            order = _read(ORDER_KEY)
            if order.get("state") == "run":
                _say("running")
                ended = _run(order)
                print("[websearch] " + ended)
                _say(ended)
                # Anything but a stop from outside means the order is spent.
                # Put it down, or the loop would start the same run again.
                current = _read(ORDER_KEY)
                if current.get("state") == "run":
                    current["state"] = "idle"
                    current["ended"] = ended
                    _write(ORDER_KEY, current)
                last = ended
        except Exception as error:      # noqa: BLE001 - never take the app down
            message = type(error).__name__ + ": " + str(error)[:200]
            if message != last:
                print("[websearch] " + message)
                last = message
        time.sleep(POLL_SECONDS)


def start() -> Optional[threading.Thread]:
    """One quiet thread. While the app is in use it reads one row every half
    minute, and does nothing else until that row says run; while nobody is
    using it, it does not touch the database at all."""
    if os.getenv("WEBSEARCH_WORKER", "1") == "0":
        return None
    thread = threading.Thread(target=_loop, name="websearch", daemon=True)
    thread.start()
    return thread
