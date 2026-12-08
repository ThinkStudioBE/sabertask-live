"""Cold mail drafting.

A rep opens a prospect and gets a first mail that already knows who it is
talking to: the industry, the crew size, the number of sites and the tool they
run today are all in the record, so none of that should have to be retyped.

Two drafters live here. The template one is always available and costs nothing;
it reads from the same facts a rep would use. The Claude one writes the mail
properly and is used when a key is configured. Both go through `draft_for`,
which falls back rather than failing: a screen that shows an error where the
mail should be is worse than one that shows a slightly plainer mail.
"""

import os
import re
from typing import Optional, Tuple

from . import config, settings_store
from .serializers import total_seats

# What the mail leans on per industry: the one thing that sector loses sleep
# over, written the way a rep would say it rather than as a feature.
INDUSTRY_ANGLE = {
    "cleaning": (
        "For cleaning that usually shows up as the same argument every month: the "
        "client says a site was skipped, and nobody can prove otherwise."
    ),
    "window": (
        "For window cleaning it is the route: who did which facade, in what order, "
        "and what the invoice can actually stand behind."
    ),
    "landscaping": (
        "In green maintenance it is the rounds: which plots were done this week, "
        "what the crew found there, and what the client sees of it."
    ),
    "facility": (
        "In facility management it is the contract: work orders spread over "
        "buildings, and an SLA you can only report on after the fact."
    ),
    "winter": (
        "In winter services it is proof: a salt run logged on paper arrives days "
        "later, and that is exactly the paperwork you get held to."
    ),
    "municipal": (
        "For a public service it is the file: every district works slightly "
        "differently, and the audit trail has to hold up long after the job."
    ),
}

SUBJECTS = [
    "{company}: proof of the work, not the paperwork",
    "{field_staff} people, {sites} sites, one app",
    "A question about how {company} plans its week",
]
# The one that needs numbers is only usable when we have them.
SUBJECTS_NO_NUMBERS = [s for s in SUBJECTS if "{field_staff}" not in s]


def _greeting(contact_name: Optional[str]) -> str:
    """A role title is not a person, so it never gets a first name."""
    if not contact_name:
        return "there"
    name = contact_name.strip()
    if not name:
        return "there"
    # "Manager Wegendistricten" is a role, "Anne Mikkelsen" is a person. Two
    # capitalised words with no lowercase function word is the usable signal we
    # have; when in doubt the whole string is used, which always reads correctly.
    lowered = name.lower()
    # A placeholder is not a person and must never be greeted as one.
    if any(word in lowered for word in config.DESK_WORDS):
        return "there"
    first = name.split()[0]
    if first.lower() in ("manager", "director", "head", "ict-projectleider", "ict"):
        return name
    return first


def facts_for(company, deal, contact, rep) -> dict:
    """Everything either drafter is allowed to use. Nothing is invented here."""
    seats = total_seats(deal)
    facts = {
        "company": company.name,
        "city": company.city or "",
        "country": settings_store.country_label(company.country or "", company.country or ""),
        "segment": company.segment,
        "segment_label": config.SEGMENT_LABEL.get(company.segment, company.segment),
        "field_staff": company.field_staff or 0,
        "sites": company.sites or 0,
        # Left empty rather than guessed. A first mail that tells a company what
        # it runs today, wrongly, is worse than one that does not mention it.
        "current_tool": company.current_tool or None,
        "contact_name": contact.name if contact else None,
        "greeting": _greeting(contact.name if contact else None),
        "seats": seats,
        "trial_days": config.TRIAL_DAYS,
        "rep_name": rep.name if rep else "Sabertask",
        "rep_title": rep.title if rep else "Sales",
        # What to write in. Stored on the company when somebody has set it,
        # otherwise read off the country, and the city decides the two that are
        # not one language.
        "language": (company.language
                     or config.language_for(company.country, company.city)),
        "angle": INDUSTRY_ANGLE.get(company.segment, ""),
    }
    # The button under the mail, in the mail's own language: the text points
    # at it by name, so the two have to say the same thing.
    facts["book_label"] = config.CTA_LABELS.get(
        facts["language"], config.CTA_LABELS["English"])[0]
    return facts


# ------------------------------------------------------------- the template ---

def template_draft(facts: dict) -> Tuple[str, str]:
    pool = SUBJECTS if (facts["field_staff"] and facts["sites"]) else SUBJECTS_NO_NUMBERS
    subject = pool[(facts["field_staff"] + len(facts["company"])) % len(pool)]
    subject = subject.format(
        company=facts["company"], field_staff=facts["field_staff"], sites=facts["sites"],
    )

    size = ""
    if facts["field_staff"] and facts["sites"]:
        size = ("You have about " + str(facts["field_staff"]) + " people out on "
                + str(facts["sites"]) + " sites every week, ")
    elif facts["field_staff"]:
        size = "You have about " + str(facts["field_staff"]) + " people in the field, "

    body = (
        "Hi " + facts["greeting"] + ",\n\n"
        + (size + "and from here the planning runs on " + facts["current_tool"]
           + ". That usually means the office hears what happened the day after "
             "it happened.\n\n"
           if facts["current_tool"] else
           size.rstrip(", ") + (" and the office" if size else "The office")
           + " usually hears what happened the day after it happened.\n\n")
        + (facts["angle"] + "\n\n" if facts["angle"] else "")
        + "Sabertask puts the job in the hands of the crew: clock in and out with "
        "GPS, the day's task list on the phone, photos of the work as it is done. "
        "The office sees it live and invoices from the same data, so nothing is "
        "re-keyed on a Friday afternoon.\n\n"
        "Teams your size usually start on one branch, around " + str(facts["seats"])
        + " users, with a " + str(facts["trial_days"]) + "-day trial on the full "
        "product. Worth twenty minutes? Pick a moment that suits you with the \""
        + facts["book_label"] + "\" button below.\n\n"
        + facts["rep_name"] + "\n" + facts["rep_title"] + " | " + config.BRAND
    )
    return subject, body


# ---------------------------------------------------------------- via Claude ---

# Dries, 2026-12-08: a prospect books the call through the button, always. A
# mail that says "reply with a day and an hour" starts a round of mails about
# diaries, which is the work the booking page is there to take away.
BOOKING_RULE = (
    "How a meeting gets made. Under the mail sits a button, its label given in "
    "the facts, that opens the sender's calendar: the prospect picks a time "
    "there themselves. That button is the only way to a meeting. So when you "
    "ask for the twenty minutes, point at that button: name it by its label, "
    "in quotes, exactly as given, and say it is below the mail. Never ask them "
    "to reply with a day, a time, a week or when it suits them, never offer to "
    "send an invite or to propose times, never ask whether you may call them, "
    "and never write a link or a web address yourself."
)

SYSTEM = (
    "You write first-contact sales emails for Sabertask, which sells field "
    "service management software to companies whose people work on sites rather "
    "than at desks: cleaning, window cleaning, landscaping, facility management, "
    "winter services and public works.\n\n"
    "Sabertask is a mobile app for the crew (clock in and out with GPS, the day's "
    "tasks, photo documentation) and a web dashboard for the office (planning, "
    "shifts, quality reports, invoicing from the same data). It is sold per user "
    "per month on three role tiers and starts with a 30-day trial of everything.\n\n"
    "Rules. Write the whole mail, subject line included, in the language named "
    "in the facts, and in the register a Danish or Dutch company writes to "
    "another company in: plain, direct, no marketing voice. Nothing in English "
    "unless the facts say English, product names aside. Keep it under 160 "
    "words. Use the reader's name exactly as "
    "you are given it, with no Mr, Ms or any title you would have to guess at. "
    "When the facts say you are writing to a shared mailbox rather than to a "
    "person, open with 'Hello,' on its own line and nothing more: name the "
    "company in the first sentence instead. Never invent an addressee, a job "
    "title or a department to greet, and never write 'To the operations lead' "
    "or 'To whoever runs'. Open with "
    "something true about their operation from the facts you are given, never "
    "with a compliment or a question about their day. Name the one thing their "
    "sector loses time or money on, then what changes. No bullet lists, no bold, "
    "no exclamation marks, no 'I hope this finds you well', no 'revolutionise', "
    "no 'solution'. Ask for twenty minutes, not for a yes. Invent nothing: if a "
    "number is not in the facts, leave it out.\n\n"
    + BOOKING_RULE + "\n\n"
    "The subject line: under eight words, and never built on the headcount. Do "
    "not begin it with a figure, and avoid the 'N cleaners, one record of the "
    "work' shape: every company on this desk has a crew and a city, so those "
    "subjects all come out looking like one mail merge. Point at something only "
    "this company would recognise: where they work, the kind of building they "
    "keep, or the argument they are having with a client today.\n\n"
    "Answer with the subject on the first line as 'Subject: ...', then a blank "
    "line, then the mail, ending with the sender's name and title."
)


# Why the last draft came out of the template instead of Claude. The log says
# it too, but a hosted service's log is not where somebody debugging a live
# deployment can get at it quickly, and "the mails all read the same" is not a
# diagnosis. GET /api/mail/selftest reads this.
_last_fallback = None


def last_fallback() -> Optional[str]:
    return _last_fallback


def _complain(reason: str) -> None:
    """Failures belong in the server log, not on the screen. A rep looking at a
    prospect should never be reading about our plumbing."""
    global _last_fallback
    _last_fallback = reason
    print("[mail] falling back to the plain drafter: " + reason)


def _ask(system: str, prompt: str) -> Optional[str]:
    """One mail from Claude, as text. None on any failure, so the caller can
    fall back quietly to the template."""
    if not config.MAIL_AI_ENABLED:
        return None
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        _complain("no ANTHROPIC_API_KEY set")
        return None
    try:
        import anthropic
    except ImportError:
        _complain("the anthropic package is not installed")
        return None
    try:
        client = anthropic.Anthropic(api_key=key)
        response = client.messages.create(
            model=config.MAIL_MODEL,
            # The mail is short, but the model thinks before it writes and that
            # thinking comes out of the same budget. Too small a ceiling does not
            # produce a shorter mail, it produces a mail that stops mid-sentence.
            max_tokens=8000,
            # The mail is short but it is the first thing a prospect reads,
            # so this is not the place to economise on thinking.
            output_config={"effort": "medium"},
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        stop = getattr(response, "stop_reason", None)
        if stop == "refusal":
            _complain("the request was declined")
            return None
        if stop == "max_tokens":
            # Half a mail is worse than a plain one: it would sit there looking
            # finished and go out mid-sentence.
            _complain("the answer ran into the token ceiling")
            return None
        text = "".join(
            block.text for block in response.content
            if getattr(block, "type", "") == "text"
        ).strip()
    except Exception as error:
        _complain(type(error).__name__ + ": " + str(error)[:200])
        return None
    if not text:
        _complain("an empty answer came back")
        return None
    return text


def _fact_lines(facts: dict) -> list:
    return [
        # First line, because it decides every other one.
        "Write in: " + facts["language"],
        "Company: " + facts["company"],
        "Industry: " + (facts["segment_label"] or "not known, do not guess"),
        "Where: " + (facts["city"] + ", " if facts["city"] else "") + facts["country"],
        "People in the field: " + str(facts["field_staff"]),
        "Sites served: " + str(facts["sites"]),
        "What they run today: " + (facts["current_tool"] or "not known, do not guess"),
        # `greeting` is "there" exactly when the addressee is a desk rather
        # than a person, which is what an info@ or sales@ mailbox is. Naming
        # it as a mailbox stops the model inventing somebody to greet.
        "Writing to: " + (facts["contact_name"]
                          if facts["contact_name"] and facts["greeting"] != "there"
                          else "a shared mailbox, not a person"),
        "Seats we would start with: " + str(facts["seats"]),
        "Sender: " + facts["rep_name"] + ", " + facts["rep_title"],
        "Booking button under the mail: \"" + facts["book_label"] + "\"",
    ]


def claude_draft(facts: dict) -> Optional[Tuple[str, str]]:
    """Returns None on any failure, so the caller can fall back quietly."""
    text = _ask(SYSTEM, "\n".join(_fact_lines(facts)))
    if text is None:
        return None
    match = re.match(r"\s*subject\s*:\s*(.+?)\n(.*)", text, re.IGNORECASE | re.DOTALL)
    if not match:
        _complain("the answer had no subject line")
        return None
    subject = match.group(1).strip()
    body = match.group(2).strip()
    if not subject or not body:
        return None
    return subject, body


def draft_for(company, deal, contact, rep) -> Tuple[str, str, str]:
    """(subject, body, who wrote it). Claude when it can, the template otherwise.

    The template only speaks English. That is worth knowing rather than hiding:
    a Danish company should not be sent an English mail by accident, so when
    the floor writes for a company that reads something else, it says so in
    `written_by` and the screen shows it.
    """
    facts = facts_for(company, deal, contact, rep)
    written = claude_draft(facts)
    if written is not None:
        return written[0], written[1], "claude"
    subject, body = template_draft(facts)
    if facts["language"] != "English":
        return subject, body, "template-en"
    return subject, body, "template"


# ------------------------------------------------------------ follow-ups ---
# Two short mails after the first one, while nobody has answered. Each goes as
# a reply in the same thread, so it carries no subject of its own: it is
# "Re:" and the first mail's subject.

FOLLOW_UP_SYSTEM = (
    "You write a follow-up to a first-contact sales email for Sabertask, which "
    "sells field service management software: a mobile app for the crew (clock "
    "in and out with GPS, the day's tasks, photo documentation) and a web "
    "dashboard for the office (planning, shifts, quality reports, invoicing from "
    "the same data), per user per month, starting with a 30-day trial.\n\n"
    "The prospect has not answered. You are given the facts and the mails "
    "already sent. Write only the text of the next mail: it goes as a reply in "
    "the same thread, so no subject line.\n\n"
    "Rules. Write in the language named in the facts, in the same plain, direct "
    "register as the mails before it. Do not repeat or summarise the earlier "
    "mails, and never write 'just following up', 'bumping this', 'circling "
    "back', 'did you see my mail' or anything like it. Use the reader's name "
    "exactly as given; when the facts say a shared mailbox, open with 'Hello,' "
    "on its own line. No bullet lists, no bold, no exclamation marks. Invent "
    "nothing: no figures, customers or results that are not in the facts. End "
    "with the sender's first and last name only.\n\n"
    + BOOKING_RULE + "\n\n"
    "Follow-up 1: under 80 words. Add one new, concrete thing the first mail did "
    "not say, true of every company in their sector (for example what the "
    "office sees the same afternoon, or the invoice made from the work as it was "
    "logged), and ask again for twenty minutes, booked with the button.\n"
    "Follow-up 2, the last one: under 60 words. Say plainly that this is the "
    "last mail for now: if it is not for this year, no answer is needed, and "
    "if it is, the button below is all it takes. Leave the door open without "
    "pressure."
)


def template_follow_up(facts: dict, step: int) -> str:
    if step <= 1:
        middle = (
            "One thing I left out of my earlier mail. With Sabertask the office "
            "sees the day's work the same afternoon, photos and times included, "
            "and the invoice is made from exactly that, so nothing is typed "
            "twice and a client who disputes a visit gets the proof straight "
            "away.\n\n"
            "Twenty minutes on one of your own sites would show it best. Pick "
            "a moment that suits you with the \"" + facts["book_label"]
            + "\" button below."
        )
    else:
        middle = (
            "I have written twice, so this is my last mail for now. If planning "
            "and proof of work for your crews is not on the agenda this year, no "
            "answer is needed. If it is, the \"" + facts["book_label"]
            + "\" button below opens my calendar."
        )
    return "Hi " + facts["greeting"] + ",\n\n" + middle + "\n\n" + facts["rep_name"]


def follow_up_subject(first_subject: str) -> str:
    subject = (first_subject or "").strip()
    while re.match(r"(?i)^re\s*:\s*", subject):
        subject = re.sub(r"(?i)^re\s*:\s*", "", subject, count=1)
    return "Re: " + subject if subject else ""


def follow_up_for(company, deal, contact, rep, step: int,
                  earlier: list) -> Tuple[str, str, str]:
    """(subject, body, who wrote it) for follow-up `step` (1 or 2), argued from
    the mails in `earlier`: (step, subject, body) of what already went."""
    facts = facts_for(company, deal, contact, rep)
    first_subject = earlier[0][1] if earlier else ""
    subject = follow_up_subject(first_subject)
    lines = _fact_lines(facts) + [
        "",
        "This is follow-up " + str(step) + " of " + str(len(config.FOLLOW_UP_DAYS))
        + (" (the last one)" if step >= len(config.FOLLOW_UP_DAYS) else "") + ".",
    ]
    for sent_step, sent_subject, sent_body in earlier:
        lines += ["", ("First mail" if sent_step == 0 else "Follow-up " + str(sent_step))
                  + ", already sent. Subject: " + sent_subject, sent_body]
    body = _ask(FOLLOW_UP_SYSTEM, "\n".join(lines))
    if body:
        # A subject line the model added anyway does not belong in a reply.
        body = re.sub(r"(?i)^\s*subject\s*:.*\n+", "", body).strip()
    if body:
        return subject, body, "claude"
    body = template_follow_up(facts, step)
    return subject, body, ("template-en" if facts["language"] != "English" else "template")
