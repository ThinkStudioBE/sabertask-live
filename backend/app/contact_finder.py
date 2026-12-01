"""Who to write to, read off the company's own website.

A lead from the map or a register carries a mailbox, not a person: info@,
kontakt@, post@. A mail to info@ is a mail to a hallway. Most of these
companies publish the person anyway, on a contact or a team page, with their
role next to their address, because they want to be reachable.

So this reads that page. Nothing is guessed and nothing is bought: it fetches
the site the lead already carries, follows at most a few links that look like a
contact page, and keeps what is written there with the page it came from. If a
company publishes nobody, it finds nobody and the role mailbox stays, which is
the honest outcome rather than a name somebody made up.

Bounded on purpose. It runs while a rep waits for a lead to land in the
pipeline, so it has a few seconds in total, not a crawl.
"""

import re
import time
from html import unescape
from typing import List, Optional
from urllib.parse import urljoin, urlparse

import httpx

# Words in a link that mean "the people are here", in the languages this floor
# actually sells into. Danish and Norwegian first, because that is where most
# of the leads are.
PAGE_WORDS = (
    "kontakt", "contact", "om-os", "om_os", "omos", "about", "team",
    "medarbejder", "personale", "ansatte", "menneske", "people", "staff",
    "over-ons", "overons", "equipe", "yhteystiedot", "henkilosto", "henkilöstö",
    "om-oss", "omoss", "vart-team", "vårt-team", "wie-zijn-wij", "organisation",
)
# Roles worth writing to about field service software, best first. The exact
# words companies use for them, not the English job title.
ROLE_WORDS = (
    "driftschef", "driftsleder", "driftsjef", "driftansvarlig", "operations",
    "operasjon", "serviceleder", "servicechef", "produktionschef",
    "bedrijfsleider", "operationeel", "vestigingsmanager", "planlegger",
    "planlægger", "koordinator", "coordinator", "teamleder", "teamleider",
    "formand", "arbeidsleder", "werfleider",
    "direktor", "direktør", "direkteur", "directeur", "indehaver", "ejer",
    "eier", "owner", "ceo", "managing director", "zaakvoerder", "gerant",
    "toimitusjohtaja", "yrittaja", "yrittäjä",
    "manager", "chef", "leder", "head of", "afdelingsleder",
)
# A mailbox that belongs to the building rather than to a person.
DESK_LOCAL = ("info", "kontakt", "contact", "post", "mail", "office", "firma",
              "admin", "sales", "salg", "service", "support", "hello", "hej",
              "booking", "tilbud", "offerte", "faktura", "regnskab")
# Words that mean the capitalised pair is a company, not a person.
NOT_A_NAME = ("aps", "a/s", "as", "ab", "oy", "bv", "nv", "gmbh", "ltd", "llc",
              "inc", "group", "gruppen", "service", "rengoring", "rengøring",
              "renhold", "clean", "siivous", "schoonmaak", "facility")

MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
TAGS = re.compile(r"<[^>]+>")
# Two or three capitalised words in a row: a name as a page writes it. Accents
# included, because Søren and Kjær are not edge cases here.
NAME = re.compile(
    r"\b([A-ZÆØÅÄÖÜÉÈÁ][a-zæøåäöüéèáç'\-]{1,20}"
    r"(?:\s+[A-ZÆØÅÄÖÜÉÈÁ][a-zæøåäöüéèáç'\-]{1,20}){1,2})\b")

TIMEOUT = 2.0          # per page
BUDGET_PAGES = 3       # home page plus two that look like contact pages
# A hard ceiling for the whole thing. Somebody is watching a lead land in the
# pipeline while this runs, and four pages that each take their full timeout
# plus DNS is a button that looks broken.
BUDGET_SECONDS = 6.0
AGENT = "sabertask-sales/1.0 (+https://sabertask-live.think-studio.com)"


def _get(url: str) -> Optional[str]:
    try:
        response = httpx.get(url, timeout=TIMEOUT, follow_redirects=True,
                             headers={"User-Agent": AGENT,
                                      "Accept": "text/html,*/*"})
    except httpx.HTTPError:
        return None
    if response.status_code >= 400:
        return None
    kind = response.headers.get("content-type", "")
    if "html" not in kind and "text" not in kind:
        return None
    # A team page with photos can be a megabyte of markup; the part with the
    # addresses in it is never at the end.
    return response.text[:400000]


def _links(html: str, base: str) -> List[str]:
    """The handful of links on this page that look like they lead to people."""
    found = []
    for href, text in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.{0,120}?)</a>',
                                 html, re.IGNORECASE | re.DOTALL):
        haystack = (href + " " + TAGS.sub(" ", text)).lower()
        if any(word in haystack for word in PAGE_WORDS):
            url = urljoin(base, unescape(href).split("#")[0])
            if urlparse(url).netloc == urlparse(base).netloc and url not in found:
                found.append(url)
    return found


# Words a page puts around a name that are not part of it: the heading above
# it, the menu item before it.
CHROME_WORDS = PAGE_WORDS + ("om", "os", "oss", "ons", "over", "wij", "vi",
                             "hjem", "home", "menu", "nyheder", "news", "start",
                             "forside", "praesentation", "hilsen", "velkommen",
                             "welkom", "valkommen", "ring", "tlf", "telefon",
                             "mobil", "email", "mail", "adresse")


def _trim(name: str) -> str:
    """'Kontakt Soren Kjaer Driftschef' is a heading, a name and a job title
    stuck together.

    A page writes those on three lines and the markup is gone by the time we
    read it, so the words at either end get checked against what we know a
    heading and a title look like.
    """
    words = name.split()
    while len(words) > 2 and words[-1].lower() in ROLE_WORDS:
        words.pop()
    if len(words) > 2 and words[-1].lower() in ROLE_WORDS:
        words.pop()
    while len(words) > 2 and words[0].lower().strip(":") in CHROME_WORDS:
        words.pop(0)
    return " ".join(words)


def _is_person(name: str) -> bool:
    lowered = name.lower()
    if any(word in lowered.split() for word in NOT_A_NAME):
        return False
    return not any(lowered.endswith(" " + word) for word in NOT_A_NAME)


def _role_in(text: str) -> Optional[str]:
    """The job title in this slice, as the page wrote it.

    Returns the matched word rather than a window around it: a window picks up
    the heading above and the name beside it, and "Kontakt os Soren Kjaer
    Drif" is not a job title.
    """
    lowered = text.lower()
    for word in ROLE_WORDS:
        at = lowered.find(word)
        if at >= 0:
            return text[at:at + len(word)].strip(" ,;:|/-") or word
    return None


def _people_on(html: str, url: str, desks=None) -> List[dict]:
    """Everybody this page publishes an address for, with their role if it says.

    The text around a mail address is where the name and the role sit, in every
    layout this has been pointed at: a card, a table row, a line of prose. So
    the window around the address is what gets read, rather than a guess about
    the markup.
    """
    plain = unescape(TAGS.sub(" ", html))
    plain = re.sub(r"\s+", " ", plain)
    out = []
    desks = desks if desks is not None else []
    for match in MAIL.finditer(plain):
        address = match.group(0).strip(".,;:")
        local = address.split("@")[0].lower()
        # A desk mailbox gets no name attached. The nearest name in front of
        # info@ is whoever happens to be listed last, and putting that name on
        # the hallway address is worse than having no name at all. It is still
        # worth keeping as an address: for a lead that arrived without one, the
        # hallway is the way in.
        if any(local.startswith(word) for word in DESK_LOCAL):
            if address.lower() not in desks:
                desks.append(address.lower())
            continue
        # Only what stands IN FRONT of the address, because that is where a
        # page puts the person: name, then role, then how to reach them. Text
        # after it belongs to the next person on the list.
        before = plain[max(0, match.start() - 220):match.start()]
        names = [n for n in NAME.findall(before) if _is_person(n)]
        if not names:
            continue
        raw = names[-1]             # the nearest one, not the first on the page
        name = _trim(raw)
        if len(name.split()) < 2:
            continue                # a single word is a heading, not a person
        # Only what stands between this name and this address. Reaching further
        # back puts the previous person's job title on this one.
        # From the end of the trimmed name, so a title that was stuck to it is
        # still in the slice we read the role out of.
        after_name = before[before.rfind(raw) + len(name):]
        out.append({
            "name": name,
            "role": _role_in(after_name),
            "email": address,
            "source": url,
            "personal": True,
        })
    return out


# Words that turn up capitalised next to a mailbox and are not anybody's name.
# Every one of these came off a real page during the first night this ran.
NOT_NAME_WORDS = (
    "telefon", "telefoon", "phone", "email", "e-mail", "mail", "name", "navn",
    "naam", "message", "besked", "bericht", "presse", "press", "pers",
    "kommunikation", "communicatie", "communication", "administration",
    "administratie", "bogholderi", "boekhouding", "regnskab", "parking",
    "inquiries", "enquiries", "afdeling", "afdelingen", "department",
    "kommune", "kommunen", "gemeente", "borger", "burger", "wijkhub",
    "åbningstid", "abningstid", "openingstijden", "adresse", "adres",
    "assistant", "assistante", "assistent", "ansprechpartner", "projektleder",
    "projectleider", "skovrider", "har", "er", "og", "en", "ønsker",
)


def _fold(text: str) -> str:
    """Søren writes his address soren@, and Kjær writes kjaer@ or kjar@. The
    comparison has to see through that or it rejects exactly the people this
    floor sells to."""
    text = text.lower()
    for van, naar in (("æ", "ae"), ("ø", "o"), ("å", "a"), ("ä", "a"),
                      ("ö", "o"), ("ü", "u"), ("é", "e"), ("è", "e"),
                      ("á", "a"), ("ç", "c")):
        text = text.replace(van, naar)
    return text


def _certain(person: dict) -> bool:
    """Is this a person, or capitalised words standing next to an address?

    Both signals, not either. The page has to put a job title we recognise
    between the name and the address, AND the address has to be built out of
    the name or its initials. One night on the real list showed what each lets
    through alone: the address rule accepts "Presse Er" for presse@, because a
    department's mailbox matches its own heading perfectly; the title rule
    accepts whatever heading sits above a contact form.

    Together they are strict enough to be worth showing a rep, and still not
    strict enough to mail on unseen. The result is a suggestion.
    """
    if not person["role"]:
        return False
    if any(p.lower() in NOT_NAME_WORDS for p in person["name"].split()):
        return False
    parts = [_fold(p) for p in person["name"].split()]
    local = _fold(person["email"].split("@")[0])
    if any(len(p) > 2 and p in local for p in parts):
        return True
    initials = "".join(p[0] for p in parts)
    return len(initials) > 1 and local.startswith(initials)


# How a company writes down how many people it has, in the languages this floor
# sells into. "Vi er 45 medarbejdere", "ruim 30 medewerkers", "over 100
# anställda".
#
# Only words that mean staff and nothing else. "People" and "mensen" were on
# this list for one night and put two wrong numbers on live deals: "766 Peoples
# Rd" is an address and "a community of 21,581 people" is a town. A word that
# also describes customers, inhabitants and streets cannot carry a headcount.
STAFF_WORDS = (
    "medarbejdere", "medarbejder", "ansatte", "anstallda", "anställda",
    "medewerkers", "werknemers", "employees", "staff members", "team members",
    "tyontekijaa", "työntekijää",
)
# "A team of 12", "et team på 15", "een team van 30": the other way a company
# says it, with the number after the word.
TEAM_PHRASES = (
    r"team of", r"team van", r"team p[åa]", r"team med", r"crew of",
    r"staff of", r"workforce of",
)
QUALIFIER = (r"(?:ca\.?|circa|omkring|over|ruim|meer dan|more than|mer [äa]n|"
             r"mere end|rundt|runt|omtrent|nesten|n[æa]sten|about|zo'n|~)?")
# The number has to stand on its own. A digit, a comma, a point or a digit
# and a space right in front of it means it is the tail of a bigger figure,
# 21,581 or 1.200 or the Swedish 1 650, and the tail of a figure is not one.
STAFF_BEFORE = re.compile(
    r"(?<![\d.,])(?<!\d[ \u00a0\u202f])" + QUALIFIER + r"\s*(\d{1,4})\s*\+?\s+(?:dygtige |faste |"
    r"vaste |skilled |dedicated |full-time |fuldtids)?(?:" +
    "|".join(re.escape(w) for w in STAFF_WORDS) + r")\b", re.IGNORECASE)
TEAM_AFTER = re.compile(
    r"\b(?:" + "|".join(TEAM_PHRASES) + r")\s+" + QUALIFIER +
    r"\s*(\d{1,4})(?![\d.,]\d)(?![ \u00a0\u202f]\d{3}\b)\b", re.IGNORECASE)


# Words that turn a figure into somebody else's: a ceiling, a size class, or
# the day in front of an opening hour.
NOT_THEIR_COUNT = re.compile(
    r"(?:\bop til|\bup to|\btot en met|\btot|\bbis zu|\bmax\.?|\bmaximaal|"
    r"\bh[øo]jst|\bunder|\bfewer than|\bless than|\bf[æa]rre end|"
    r"\bminder dan|\bmindre end|\bf[äa]rre [äa]n|"
    r"mandag|tirsdag|onsdag|torsdag|fredag|l[øo]rdag|s[øo]ndag|"
    r"maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"m[åa]ndag|tisdag|l[öo]rdag|s[öo]ndag|\bkl\.?)\W*(?:\d{1,2}\s*[-–]\s*)?$",
    re.IGNORECASE)


def _headcount(plain: str) -> Optional[int]:
    """How many people this page says the company employs, or None.

    Two shapes only: a free-standing number directly in front of a word that
    means staff, or directly after "a team of". Anything looser reads street
    numbers, populations and founding years, and a seat count built on one of
    those is worse than no seat count at all, because it looks like knowledge.
    """
    found = []
    for pattern in (STAFF_BEFORE, TEAM_AFTER):
        for match in pattern.finditer(plain):
            number = int(match.group(1))
            # A crew of two is a company; four thousand is a group, and both
            # happen. Nineteen hundred is a founding year.
            if not (2 <= number <= 4000) or 1900 <= number <= 2100:
                continue
            # What stands in front decides whether the figure is theirs. "Up
            # to 250 employees" is a size class they serve, and "Friday 10-15"
            # followed by a staff heading is an opening hour.
            before = plain[max(0, match.start() - 40):match.start(1)]
            if NOT_THEIR_COUNT.search(before):
                continue
            found.append(number)
    if not found:
        return None
    # The same figure twice is a company repeating itself. Different figures
    # on one site are a headline and a branch office, or a mistake of ours:
    # either way the page does not say one thing, so we do not either.
    return found[0] if len(set(found)) == 1 else None


def _score(person: dict) -> int:
    points = 0
    if person["role"]:
        lowered = person["role"].lower()
        for index, word in enumerate(ROLE_WORDS):
            if word in lowered:
                # Earlier in the list is closer to whoever decides about this.
                points += max(40 - index, 8)
                break
    if person["personal"]:
        points += 25
    # A name that also appears inside the address is the same person twice over.
    first = person["name"].split()[0].lower()
    if first and first in person["email"].split("@")[0].lower():
        points += 15
    return points


def find(website: Optional[str], known_email: Optional[str] = None) -> dict:
    """What the company publishes about itself: who to write to, and how many
    people they are. Both empty is a real answer."""
    if not website:
        return {"people": [], "mailboxes": [], "field_staff": None}
    deadline = time.time() + BUDGET_SECONDS
    base = website if website.startswith("http") else "https://" + website
    pages = [base]
    people = []
    seen_pages = set()

    staff = [None]              # a list so the loop below can fill it
    desks = []                  # the hallway mailboxes, in the order found
    home = _get(base)
    if home is None:
        return {"people": [], "mailboxes": [], "field_staff": None}
    for url in _links(home, base)[:BUDGET_PAGES - 1]:
        pages.append(url)
    for url in pages:
        if url in seen_pages or time.time() > deadline:
            continue
        seen_pages.add(url)
        html = home if url == base else _get(url)
        if not html:
            continue
        people.extend(_people_on(html, url, desks))
        if staff[0] is None:
            staff[0] = _headcount(re.sub(r"\s+", " ", unescape(TAGS.sub(" ", html))))

    # One row per address, the richest version of it.
    best = {}
    for person in people:
        key = person["email"].lower()
        if key == (known_email or "").lower():
            continue   # that is the mailbox the lead already carried
        if key not in best or _score(person) > _score(best[key]):
            best[key] = person
    ranked = sorted(best.values(), key=_score, reverse=True)
    return {"people": [p for p in ranked if _certain(p)][:5],
            "mailboxes": desks[:3],
            "field_staff": staff[0]}
