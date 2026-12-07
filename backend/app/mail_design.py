"""A first mail as it goes out: the text the rep wrote, two buttons, and the
signature of whoever sends it.

Still a letter and not a newsletter: no banner and no coloured header, plain
paragraphs in a mail font, and the design lives in the signature (the
Sabertask mark, the sender's name and function, how to reach them). The one
exception is the pair of buttons under the text, asked for by Dries on
2026-12-07 and built as in Beacon Sales: "Book a discovery call" in the
sender's own calendar and "Discover more" on sabertask.com (`tracking.py`).

The signature is the sender's, not the deal owner's. Whoever presses Send is
who the mail is from, so a deal Lucas sends for Dries carries Lucas's name.
The draft itself ends with a name and a function, because a rep reads and
edits it as a letter; those closing lines are taken off here and replaced by
the signature, so it is never signed twice.
"""
import re
from html import escape
from typing import List, Optional, Tuple

from sqlmodel import Session, select

from . import config, tracking
from .models import User

WEBSITE = "https://www.sabertask.com"
WEBSITE_LABEL = "sabertask.com"
LOGO = "/assets/sabertask-logo.png"
BRAND_BLUE = "#4462f8"
FONT = "Arial,Helvetica,sans-serif"


def _closing_words(session: Session) -> List[str]:
    """What a draft's last lines can be made of: anybody's name, anybody's
    function, the brand."""
    words = [config.BRAND.lower(), "sabertask"]
    for user in session.exec(select(User)).all():
        if user.name:
            words.append(user.name.strip().lower())
        if user.title:
            words.append(user.title.strip().lower())
    return [w for w in words if w]


def strip_signoff(body: str, session: Session) -> str:
    """The text without the name and function lines the draft ended on. The
    closing phrase above them ("Met vriendelijke groet,") stays: that is the
    rep's own sentence, in the prospect's language."""
    lines = (body or "").replace("\r\n", "\n").rstrip().split("\n")
    known = _closing_words(session)
    removed = 0
    while lines and removed < 3:
        last = lines[-1].strip()
        if not last:
            lines.pop()
            continue
        plain = re.sub(r"[|,·\-–]", " ", last.lower())
        parts = [p for p in plain.split() if p]
        # A line made only of known names, functions and the brand, or any
        # short line that starts or ends on the brand: "Benelux, Sabertask"
        # and "Sabertask, North America" stay a sign-off after somebody's
        # function was renamed.
        joined = " ".join(parts)
        covered = joined
        for word in sorted(known, key=len, reverse=True):
            covered = covered.replace(word, " ")
        brand_line = (len(parts) <= 6
                      and (joined.startswith("sabertask")
                           or joined.endswith("sabertask")))
        if parts and (not covered.strip() or brand_line):
            lines.pop()
            removed += 1
            continue
        break
    return "\n".join(lines).rstrip()


def sender_card(user: User, address: str) -> dict:
    return {
        "name": (user.name or "").strip(),
        "title": (user.title or "").strip(),
        "company": config.BRAND,
        "email": address,
        "website": WEBSITE,
    }


def _paragraphs(text: str) -> str:
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    return "".join(
        '<p style="margin:0 0 14px;">' + escape(block).replace("\n", "<br>") + "</p>"
        for block in blocks)


def _button(label: str, href: str, primary: bool) -> str:
    """A bulletproof button: a bordered table cell around a link, which every
    mail program draws, Outlook included."""
    if primary:
        cell = "background:" + BRAND_BLUE + ";border:1px solid " + BRAND_BLUE + ";"
        colour = "#ffffff"
    else:
        cell = "background:#ffffff;border:1px solid #cbd5e1;"
        colour = "#0a0f18"
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="border-collapse:separate;"><tr>'
        '<td align="center" style="' + cell + 'border-radius:8px;padding:10px 18px;">'
        '<a href="' + escape(href, quote=True) + '" style="display:inline-block;'
        'font-family:' + FONT + ';font-size:14px;font-weight:bold;line-height:18px;'
        'color:' + colour + ';text-decoration:none;">' + escape(label) + '</a>'
        '</td></tr></table>')


def _buttons_html(buttons: list) -> str:
    if not buttons:
        return ""
    # Inline-block so the pair wraps on a narrow phone instead of overflowing;
    # Outlook stacks them, which is the same answer one step early.
    cells = "".join(
        '<div style="display:inline-block;vertical-align:top;margin:0 10px 8px 0;">'
        + _button(label, href, primary) + '</div>'
        for label, href, primary in buttons)
    return '<div style="margin:6px 0 4px;">' + cells + '</div>'


def render_html(card: dict, body: str, subject: str = "",
                buttons: Optional[list] = None) -> str:
    base = config.PUBLIC_URL.rstrip("/")
    title_line = escape(card["title"]) + (" &middot; " if card["title"] else "") \
        + escape(card["company"])
    signature = (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="margin-top:22px;border-collapse:collapse;">'
        '<tr><td style="padding:0 0 12px;">'
        '<img src="' + base + LOGO + '" alt="Sabertask" width="132" height="31" '
        'style="display:block;border:0;width:132px;height:31px;"></td></tr>'
        '<tr><td style="border-left:3px solid ' + BRAND_BLUE + ';padding:2px 0 2px 12px;'
        'font-family:' + FONT + ';font-size:13px;line-height:1.55;color:#0a0f18;">'
        '<strong style="font-size:14px;">' + escape(card["name"]) + '</strong><br>'
        '<span style="color:#475569;">' + title_line + '</span><br>'
        '<a href="mailto:' + escape(card["email"]) + '" style="color:' + BRAND_BLUE
        + ';text-decoration:none;">' + escape(card["email"]) + '</a>'
        ' <span style="color:#cbd5e1;">|</span> '
        '<a href="' + card["website"] + '" style="color:' + BRAND_BLUE
        + ';text-decoration:none;">' + WEBSITE_LABEL + '</a>'
        '</td></tr></table>')
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>' + escape(subject) + '</title></head>'
        '<body style="margin:0;padding:0;background:#ffffff;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0"><tr><td style="padding:20px 16px;">'
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="max-width:600px;width:100%;"><tr><td style="font-family:' + FONT
        + ';font-size:14.5px;line-height:1.6;color:#1f2937;">'
        + _paragraphs(body) + _buttons_html(buttons or []) + signature
        + '</td></tr></table></td></tr></table></body></html>')


def render_text(card: dict, body: str, buttons: Optional[list] = None) -> str:
    """The same mail for a mail program that shows no HTML: the buttons spelled
    out as links, since there is no button to press."""
    lines = [body.rstrip(), ""]
    for label, href, _primary in buttons or []:
        lines.append(label + ": " + href)
    if buttons:
        lines.append("")
    lines += ["--", card["name"]]
    lines.append(((card["title"] + " | ") if card["title"] else "") + card["company"])
    lines.append(card["email"])
    lines.append(WEBSITE_LABEL)
    return "\n".join(lines)


def render(session: Session, user: User, address: str, subject: str,
           body: str, language: str = "English",
           deal_id: Optional[int] = None) -> Tuple[str, str, dict]:
    """(html, text, card) for this sender, with the buttons in the language
    the mail is written in."""
    card = sender_card(user, address)
    text_body = strip_signoff(body, session)
    buttons = tracking.buttons(deal_id, user, language)
    card["buttons"] = [{"label": label, "url": href} for label, href, _p in buttons]
    return (render_html(card, text_body, subject, buttons),
            render_text(card, text_body, buttons), card)
