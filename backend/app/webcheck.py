"""Reads back what a web search claimed, and keeps only what is really there.

`webfinder` asked a model where a company lives and stored the answer. That
answer is a claim. This fetches the pages themselves and copies onto the lead
only what stands on them:

- a website, when the page answers and is recognisably this company's: its
  name is in the address, or its registration number is on the page, or its
  full name and its town are on a page that no other lead was pointed at;
- a mail address, when it is a general mailbox printed on that website, or
  printed on the page the model named and belonging to the company's domain.

Nothing is built from a pattern and no person's name is taken. A lead the
check cannot confirm stays exactly as it was.

    python -m app.webcheck            check everything waiting, then stop
    python -m app.webcheck --watch    keep checking while the search runs
"""
import json
import re
import sys
import time
import unicodedata
from collections import Counter
from concurrent import futures
from datetime import datetime
from html import unescape
from typing import List, Optional
from urllib.parse import urlparse

import httpx
from sqlmodel import Session, select

from . import contact_finder
from .db import engine
from .leadfinder import SECTOR_WORDS, _score
from .models import AppSetting, Lead, LeadWebSearch
from .webfinder import ORDER_KEY

WORKERS = 32
BLOCK = 128
TIMEOUT = 6.0
PER_LEAD = 60.0         # seconds one lead may take before it is left alone
AGENT = contact_finder.AGENT

# Places that list companies rather than being one. The list is a first
# sieve, not the proof: a page nobody has heard of is caught by the rule that
# a site named for many different leads is a directory.
DIRECTORIES = (
    "facebook.", "linkedin.", "instagram.", "twitter.", "youtube.", "tiktok.",
    "google.", "wikipedia.", "proff.", "finder.fi", "gulesider.", "1881.no",
    "kompass.", "yelp.", "yellowpages.", "goudengids.", "krak.dk", "eniro.",
    "hitta.se", "allabolag.", "brreg.no", "ytj.fi", "kvk.nl", "virk.dk",
    "opencorporates.", "dnb.com", "bizzy.", "companyweb.", "trustpilot.",
    "tripadvisor.", "mapquest.", "bbb.org", "indeed.", "glassdoor.",
    "purehelp.", "regnskapstall.", "asiakastieto.", "fonecta.", "kauppalehti.",
    "taloussanomat.", "suomenyritykset.", "largestcompanies.", "merinfo.",
    "ratsit.", "bolagsfakta.", "zoominfo.", "rocketreach.", "crunchbase.",
    "europages.", "cylex", "openingstijden", "telefoonboek.", "detelefoongids.",
    "infobel.", "werkspot.", "homeadvisor.", "angi.com", "houzz.", "nextdoor.",
    "manta.com", "chamberofcommerce.", "buzzfile.", "canpages.", "411.ca",
    "finn.no", "vainu.", "yritystele.", "020202.fi", "bedrift.", "firmania.",
    "cybo.", "hotfrog.", "foursquare.", "apple.com", "bing.com", "waze.",
    "drimble.", "oozo.", "bedrijvenpagina.", "telefoonboek", "kvkcheck",
    "datocapital.", "northdata.", "lursoft.", "tietopalvelu.", "is.fi",
    "paikat.", "yrityshaku.", "nettikatalogi.", "enento.", "roaring.",
    "1881.", "180.no", "bisnode.", "gelbeseiten.", "pagesjaunes.", "x.com",
)
# Legal forms and the words every company in these trades has in its name.
LEGAL = {"as", "asa", "ab", "oy", "oyj", "ky", "tmi", "bv", "nv", "bvba",
         "srl", "sprl", "vof", "aps", "ivs", "ltd", "inc", "llc", "co", "corp",
         "gmbh", "enk", "ans", "da", "hb", "kb", "ek", "sa", "vzw", "cv",
         "cvba", "ag", "the", "and", "og", "en", "ja", "och", "de", "het",
         "van", "i", "af"}
GENERIC = {"cleaning", "clean", "renhold", "rengoring", "stad", "stadning",
           "siivous", "siivouspalvelu", "schoonmaak", "schoonmaakbedrijf",
           "service", "services", "facility", "facilities", "group", "gruppen",
           "holding", "kommune", "kommun", "kunta", "kaupunki", "gemeente",
           "municipality", "city", "town", "county", "hoveniers", "hovenier",
           "tuinen", "garden", "gardens", "landscaping", "anlaeg", "have",
           "eiendom", "ejendom", "fastighet", "kiinteisto", "vastgoed",
           "property", "management", "maintenance", "vaktmester", "drift",
           "palvelu", "palvelut", "tjenester", "norge", "norway", "suomi",
           "finland", "sverige", "danmark", "nederland", "belgie", "company",
           "bedrijf", "firma", "window", "windows", "glazenwasser"}
# A mailbox that belongs to the building. Wider than the site reader's list,
# because town halls answer on postmottak@ and kirjaamo@ and not on info@.
DESK_STARTS = contact_finder.DESK_LOCAL + (
    "kunde", "klant", "asiakas", "toimisto", "myynti", "recepti", "epost",
    "hei", "hallo", "administrati", "secretari", "balie", "gemeente",
    "kommun", "kirjaamo", "servicetorg", "registrat", "enquir", "inquir",
    "general", "kontor", "resepsjon", "reception", "team", "welcome",
    "welkom", "desk", "front", "bestuur", "stadhuis", "raadhus", "radhus")
NOT_AN_ADDRESS = ("png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js")
# Addresses a site builder leaves in its template, and the builders' own.
# Whole domains and domain endings, never loose fragments: "mail.com" as a
# fragment also sits inside gmail.com and hotmail.com, and for a morning this
# list threw away every small firm that has its mail there.
PLACEHOLDER_DOMAINS = {
    "example.com", "example.org", "example.net", "domain.com", "email.com",
    "mail.com", "mysite.com", "yoursite.com", "website.com", "company.com",
    "sitename.com", "test.com", "yourdomain.com", "yourcompany.com",
    "mydomain.com", "voorbeeld.nl", "jouwdomein.nl",
}
VENDOR_ENDINGS = (
    "sentry.io", "wixpress.com", "wix.com", "godaddy.com", "squarespace.com",
    "wordpress.com", "wordpress.org", "shopify.com", "webnode.com", "jimdo.com",
    "one.com", "jouwweb.nl", "consent.studio", "cookiebot.com",
)


def is_placeholder(domain: str) -> bool:
    """A domain no company has its mail on: a template's or a tool's."""
    domain = (domain or "").lower().strip(".")
    if domain in PLACEHOLDER_DOMAINS:
        return True
    if any(domain == end or domain.endswith("." + end) for end in VENDOR_ENDINGS):
        return True
    # "contacts-web@5.0.65" is a package and its version, not an address.
    return not re.search(r"[a-z]", domain.rsplit(".", 1)[-1])


# Where a small company has its mail when it does not run its own.
FREE_MAIL = ("gmail.", "googlemail.", "hotmail.", "outlook.", "live.", "msn.",
             "yahoo.", "icloud.", "me.com", "aol.", "proton", "gmx.",
             "telenet.be", "skynet.be", "proximus.be", "scarlet.be",
             "ziggo.nl", "kpnmail.nl", "planet.nl", "home.nl", "xs4all.nl",
             "hetnet.nl", "online.no", "getmail.no", "broadpark.no",
             "telia.", "comhem.se", "bredband", "mail.dk", "stofanet.dk",
             "elisanet.fi", "kolumbus.fi", "luukku.com", "pp.inet.fi",
             "kymp.net", "kotikone.fi", "netti.fi", "suomi24.fi", "saunalahti.fi",
             "welho.com", "dnainternet.net", "anvianet.fi", "surffi.fi",
             "phnet.fi", "japo.fi", "wippies.fi", "nic.fi", "jippii.fi",
             "rogers.com", "shaw.ca", "telus.net", "bell.net", "sympatico.ca",
             "videotron.ca", "comcast.net", "verizon.net", "att.net",
             "sbcglobal.net", "bellsouth.net", "cox.net", "charter.net")


def _fold(text: str) -> str:
    text = (text or "").lower()
    for odd, plain in (("ø", "o"), ("æ", "ae"), ("å", "a"), ("ß", "ss")):
        text = text.replace(odd, plain)
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def _fetch(url: str) -> Optional[str]:
    try:
        response = httpx.get(url, timeout=TIMEOUT, follow_redirects=True,
                             headers={"User-Agent": AGENT,
                                      "Accept": "text/html,*/*"})
    except (httpx.HTTPError, ValueError, UnicodeError):
        return None
    if response.status_code >= 400:
        return None
    kind = response.headers.get("content-type", "")
    if "html" not in kind and "text" not in kind:
        return None
    return response.text[:600000]


CF_MAIL = re.compile(r'data-cfemail="([0-9a-fA-F]{6,})"')


def _readable(html: str) -> str:
    """The page with its hidden addresses written out. A common shield against
    harvesters stores the address as hex, the first byte being the key; the
    browser decodes it for every visitor, so it is as published as plain text."""
    def decode(match):
        raw = match.group(1)
        try:
            key = int(raw[:2], 16)
            return '>' + "".join(chr(int(raw[i:i + 2], 16) ^ key)
                                 for i in range(2, len(raw) - 1, 2)) + '<'
        except ValueError:
            return match.group(0)
    return unescape(CF_MAIL.sub(decode, html))


def _host(url: str) -> str:
    if not url:
        return ""
    if not url.startswith("http"):
        url = "https://" + url
    host = (urlparse(url).netloc or "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _stem(host: str) -> str:
    """The host without its ending and without dots: what a name can sit in."""
    labels = host.split(".")
    return _fold("".join(labels[:-1])).replace("-", "")


def is_directory(host: str) -> bool:
    return any(word in host for word in DIRECTORIES)


def name_tokens(name: str, city: Optional[str]) -> dict:
    words = [w for w in re.findall(r"[a-z0-9]+", _fold(name)) if w not in LEGAL]
    town = set(re.findall(r"[a-z0-9]+", _fold(city or "")))
    own = [w for w in words if len(w) >= 4 and w not in GENERIC and w not in town]
    return {"all": words, "own": own}


def name_in_host(name: str, city: Optional[str], host: str) -> bool:
    """Whether this address is spelled with this company's name."""
    return bool(_host_match(name, city, host))


def _host_match(name: str, city: Optional[str], host: str) -> str:
    """"strong" when the address spells the name out, "weak" when it only
    shares one short word with it. Malmi is a company and a part of Helsinki,
    so one short word needs the town on the page as well."""
    stem = _stem(host)
    tokens = name_tokens(name, city)
    if not stem or not tokens["all"]:
        return ""
    joined = "".join(tokens["all"])
    if len(joined) >= 6 and joined in stem:
        return "strong"
    own = tokens["own"]
    if not own or own[0] not in stem:
        return ""
    if len(own[0]) >= 7 or (len(own) > 1 and own[1] in stem):
        return "strong"
    return "weak"


def _plain(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(contact_finder.TAGS.sub(" ", html)))


def desk_addresses(html: str) -> List[str]:
    """The general mailboxes printed on this page, in the order they appear."""
    found = []
    for raw in contact_finder.MAIL.findall(_readable(html)):
        address = raw.strip(".,;:").lower()
        local, _, domain = address.partition("@")
        ending = domain.rsplit(".", 1)[-1]
        if (not ending.isalpha() or ending in NOT_AN_ADDRESS
                or not 2 <= len(ending) <= 10 or is_placeholder(domain)):
            continue
        if any(local.startswith(word) for word in DESK_STARTS) and address not in found:
            found.append(address)
    return found


def is_general(local: str, name: str, city: Optional[str]) -> bool:
    """Whether the part in front of the @ is the company's own front door:
    info@, burgercontact@, the company's name, or the branch's town. A first
    name and a surname is a person and is left alone."""
    local = _fold(local)
    bare = re.sub(r"[^a-z0-9]", "", local)
    if any(local.startswith(word) for word in DESK_STARTS):
        return True
    if any(word in bare for word in ("contact", "kontakt", "info", "office",
                                     "service", "post")):
        return True
    tokens = name_tokens(name, city)
    if any(word in bare for word in tokens["own"]):
        return True
    joined = "".join(tokens["all"])
    if len(joined) >= 5 and (joined in bare or bare in joined) and len(bare) >= 5:
        return True
    town = re.sub(r"[^a-z0-9]", "", _fold(city or ""))
    return bool(town) and len(town) >= 4 and bare == town


def belongs(address: str, site: str, name: str, city: Optional[str]) -> bool:
    """Whether a mailbox printed on a company's site is the company's.

    A footer carries the web agency's address as often as the owner's, and a
    template carries the builder's. So the part after the @ has to be the
    site's own domain, or spell the company's name, or be a free mailbox,
    which is where a three-man firm has its mail.
    """
    domain = address.partition("@")[2].lower()
    if not domain or is_placeholder(domain):
        return False
    host = _host(site)
    if host and (domain == host or domain.endswith("." + host)
                 or host.endswith("." + domain)):
        return True
    if any(domain.startswith(word) or ("." + word) in domain for word in FREE_MAIL):
        return True
    if _host_match(name, city, domain):
        return True
    stem = _stem(domain)
    return any(len(word) >= 5 and word in stem
               for word in name_tokens(name, city)["own"])


def registration_on(page: str, osm_id: str) -> bool:
    kind, _, number = (osm_id or "").partition("/")
    if not number or kind in ("node", "way", "relation", "ovt"):
        return False
    digits = re.sub(r"\D", "", number)
    if len(digits) < 7:
        return False
    return digits in re.sub(r"[\s.\-]", "", page)


def phone_on(page: str, phone: str) -> bool:
    """Whether this number stands on the page, however it is spaced: the last
    seven digits in order, with only spaces, dashes, dots or brackets between
    them. Seven, because the country code and a leading zero are written one
    way on one page and the other way on the next."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 7:
        return False
    tail = digits[-7:]
    pattern = r"(?<!\d)" + r"[\s\-.()/]*".join(tail) + r"(?!\d)"
    return bool(re.search(pattern, _plain(page)))


def _phone_check(lead: dict, answer: dict) -> Optional[str]:
    """The number the search named, if the page it named really carries it."""
    phone = str(answer.get("phone") or "").strip()
    source = str(answer.get("phone_source") or "").strip()
    if lead.get("phone") or not phone or not source.startswith("http"):
        return None
    page = _fetch(source)
    return phone[:40] if page and phone_on(page, phone) else None


def check(lead: dict, answer: dict, crowd: Counter) -> dict:
    """What can be confirmed for this lead. Fetches pages, writes nothing."""
    out = {"website": None, "email": None, "phone": None, "why": []}
    # The phone first: it does not need a website, and in Finland a register
    # lead has neither until a search finds them.
    out["phone"] = _phone_check(lead, answer)
    if out["phone"]:
        out["why"].append("phone on the page the search named")
    site = lead["website"]
    home = None

    claimed = (answer.get("website") or "").strip()
    if not site and claimed:
        host = _host(claimed)
        if not host or "." not in host:
            out["why"].append("no usable address")
        elif is_directory(host):
            out["why"].append("a directory: " + host)
        else:
            # The address as it was named first, then the bare host, then with
            # www in front. Plenty of sites answer on only one of those, and
            # stripping the www off one that needs it read as "no answer".
            given = claimed if claimed.startswith("http") else "https://" + claimed
            home = None
            for attempt in (given.split("#")[0], "https://" + host,
                            "https://www." + host, "http://www." + host,
                            "http://" + host):
                home = _fetch(attempt)
                if home is not None:
                    # Kept as the scheme and host that answered, www included
                    # when that is what worked: a link to the bare host of a
                    # site that only answers on www opens nothing.
                    parts = urlparse(attempt)
                    base = parts.scheme + "://" + parts.netloc
                    break
            if home is None:
                out["why"].append("site did not answer")
            else:
                page = _fold(_plain(home))
                whole = " ".join(name_tokens(lead["name"], None)["all"])
                town = _fold(lead["city"] or "")
                match = _host_match(lead["name"], lead["city"], host)
                if match == "strong" or (match == "weak" and town and town in page):
                    reason = "name in the address"
                elif registration_on(page, lead["osm_id"]):
                    reason = "registration number on the page"
                elif (len(whole) >= 6 and whole in page and town and town in page
                      and crowd[host] <= 2):
                    reason = "name and town on the page"
                else:
                    reason = None
                if reason:
                    site = base
                    out["website"] = base
                    out["why"].append("site: " + reason)
                else:
                    out["why"].append("site not recognisably theirs: " + host)

    if not site:
        return out

    # The mailbox, from their own pages first.
    try:
        read = contact_finder.find(site)
    except Exception:           # noqa: BLE001 - one odd site must not stop the block
        read = {"mailboxes": []}
    boxes = list(read.get("mailboxes") or [])
    if not boxes:
        home = home or _fetch(site if site.startswith("http") else "https://" + site)
        if home:
            boxes = desk_addresses(home)
    boxes = [box for box in boxes
             if belongs(box, site, lead["name"], lead["city"])]
    if boxes:
        out["email"] = boxes[0]
        out["why"].append("mailbox on their site")
        return out

    # Then the address the model named, if it really stands where it said.
    named = (answer.get("email") or "").strip().lower()
    source = (answer.get("email_source") or "").strip()
    if named and contact_finder.MAIL.fullmatch(named) and source.startswith("http"):
        local, _, domain = named.partition("@")
        theirs = belongs(named, site, lead["name"], lead["city"])
        desk = is_general(local, lead["name"], lead["city"])
        # A one-person firm has no info@: the owner's address is the company's
        # address, and it is the one the company prints on its own contact
        # page. That is taken, the way the site reader takes it. The same
        # address found only in a directory is not.
        own_page = _host(source) == _host(site)
        if not desk and not own_page:
            out["why"].append("named address is a person's, not taken")
        elif not theirs:
            out["why"].append("named address is not on their domain")
        else:
            page = _fetch(source)
            if page and named in _readable(page).lower():
                out["email"] = named
                out["why"].append("mailbox on the page the search named")
            else:
                out["why"].append("named address not found on its page")
    return out


def _crowd(session: Session) -> Counter:
    """How many leads each host was named for. A site that is the answer for
    many unrelated companies is a directory, whatever it calls itself."""
    hosts = Counter()
    for text in session.exec(
            select(LeadWebSearch.answer).where(LeadWebSearch.answer != None)):  # noqa: E711
        try:
            hosts[_host((json.loads(text) or {}).get("website") or "")] += 1
        except (ValueError, AttributeError, TypeError):
            continue
    hosts.pop("", None)
    return hosts


def _score_of(lead: Lead) -> int:
    """The same points the search gives, so a lead that gains a mailbox here
    ends up where it would have if it had arrived with one. Whether the name
    carries an industry word is read off the name again; that it is filed
    under its industry is what put it on the list."""
    name = (lead.name or "").lower()
    return _score({"website": lead.website, "email": lead.email,
                   "phone": lead.phone, "street": lead.street,
                   "matched_name": any(word.strip() in name for word in
                                       SECTOR_WORDS.get(lead.segment, [])),
                   "matched_tag": True,
                   "field_staff": lead.field_staff})


def run_once(dry: bool = False) -> dict:
    tally = Counter()
    while True:
        with Session(engine) as session:
            crowd = _crowd(session)
            waiting = session.exec(
                select(LeadWebSearch)
                .where(LeadWebSearch.verified_at == None)     # noqa: E711
                .order_by(LeadWebSearch.asked_at).limit(BLOCK)).all()
            work = []
            for row in waiting:
                lead = session.get(Lead, row.lead_id)
                try:
                    answer = json.loads(row.answer) if row.answer else {}
                except ValueError:
                    answer = {}
                if lead is None:
                    continue
                work.append(({"id": lead.id, "name": lead.name, "city": lead.city,
                              "website": lead.website, "osm_id": lead.osm_id,
                              "email": lead.email, "phone": lead.phone},
                             answer if isinstance(answer, dict) else {}))
            orphans = [row.lead_id for row in waiting
                       if row.lead_id not in {w[0]["id"] for w in work}]
        if not work and not orphans:
            return dict(tally)
        # A server that sends a byte a second never trips a read timeout, and
        # one such page held a whole night's run. Each lead gets a minute; a
        # lead that takes longer is left unconfirmed and the thread abandoned.
        pool = futures.ThreadPoolExecutor(max_workers=WORKERS)
        jobs = [pool.submit(check, lead, answer, crowd) for lead, answer in work]
        results = []
        for job in jobs:
            try:
                results.append(job.result(timeout=PER_LEAD))
            except Exception as error:      # noqa: BLE001 - includes the timeout
                results.append({"website": None, "email": None,
                                "why": ["gave up: " + type(error).__name__]})
        pool.shutdown(wait=False)
        with Session(engine) as session:
            for lead_id in orphans:
                row = session.get(LeadWebSearch, lead_id)
                row.verified_at = datetime.utcnow()
                row.outcome = "lead is gone"
                session.add(row)
            for (facts, _), found in zip(work, results):
                row = session.get(LeadWebSearch, facts["id"])
                lead = session.get(Lead, facts["id"])
                kept = []
                if found["website"] and not (lead.website or "").strip():
                    lead.website = found["website"]
                    kept.append("site")
                    tally["site"] += 1
                if found["email"] and not (lead.email or "").strip():
                    lead.email = found["email"]
                    kept.append("mail")
                    tally["mail"] += 1
                if found.get("phone") and not (lead.phone or "").strip():
                    lead.phone = found["phone"]
                    kept.append("phone")
                    tally["phone"] += 1
                if kept:
                    lead.score = _score_of(lead)
                    session.add(lead)
                tally["checked"] += 1
                row.verified_at = datetime.utcnow()
                row.outcome = ((" + ".join(kept) or "nothing") + " | "
                               + "; ".join(found["why"]))[:300]
                session.add(row)
            if dry:
                session.rollback()
                return dict(tally)
            session.commit()
        print("  checked %5d | sites kept %4d | mailboxes kept %4d | phones kept %4d"
              % (tally["checked"], tally["site"], tally["mail"], tally["phone"]), flush=True)


def _search_state() -> str:
    with Session(engine) as session:
        row = session.get(AppSetting, ORDER_KEY)
        try:
            return (json.loads(row.value) or {}).get("state", "") if row else ""
        except ValueError:
            return ""


if __name__ == "__main__":
    total = Counter()
    watch = "--watch" in sys.argv
    quiet = 0
    while True:
        done = run_once()
        total.update(done)
        if not watch:
            break
        # Three quiet rounds after the search stopped means nothing is coming.
        quiet = quiet + 1 if (not done and _search_state() != "run") else 0
        if quiet >= 3:
            break
        time.sleep(60)
    print("DONE. checked %d | sites kept %d | mailboxes kept %d"
          % (total["checked"], total["site"], total["mail"]), flush=True)
