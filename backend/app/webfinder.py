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
    if number and kind not in ("node", "way", "relation"):
        lines.append("Registration number: " + number)
    if lead["website"]:
        lines.append("Website already known: " + lead["website"]
                     + " (find the contact address)")
    return "\n".join(lines)


def _ask(client, model: str, lead: dict) -> dict:
    """One search, one answer. Returns what to store, never raises."""
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": 1}
    if lead["country"] and re.fullmatch(r"[A-Z]{2}", lead["country"]):
        tool["user_location"] = {"type": "approximate", "country": lead["country"]}
    row = {"lead_id": lead["id"], "model": model, "answer": None, "results": None,
           "error": None, "searches": 0, "input_tokens": 0, "output_tokens": 0,
           "fatal": False}
    try:
        response = client.messages.create(
            model=model, max_tokens=1000, system=SYSTEM, tools=[tool],
            messages=[{"role": "user", "content": _facts(lead)}])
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
    row["results"] = json.dumps(urls[:10])
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        answer = json.loads(match.group(0)) if match else None
    except ValueError:
        answer = None
    if isinstance(answer, dict):
        row["answer"] = json.dumps({key: answer.get(key) for key in
                                    ("website", "email", "email_source")})
    else:
        row["error"] = "no JSON in the answer: " + text[:200]
    return row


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
    failures = 0
    while True:
        now = _read(ORDER_KEY)
        if now.get("state") != "run":
            return "stopped"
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
            rows = list(pool.map(lambda lead: _ask(client, model, lead), leads))
        fatal = None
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
                session.merge(LeadWebSearch(**row))
            session.commit()
        if fatal:
            return "blocked: " + fatal
        if failures >= GIVE_UP_AFTER:
            return "blocked: " + str(failures) + " calls failed in a row, last: " \
                   + str(rows[-1]["error"])
        _say("running", model=model, budget_usd=budget)
        if failures:
            time.sleep(20)


def _loop() -> None:
    last = None
    while True:
        try:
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
    """One quiet thread. It reads one row every half minute and does nothing
    else until that row says run."""
    if os.getenv("WEBSEARCH_WORKER", "1") == "0":
        return None
    thread = threading.Thread(target=_loop, name="websearch", daemon=True)
    thread.start()
    return thread
