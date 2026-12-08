# Automatic follow-ups

**Status (2026-12-08):** off. Nothing sends by itself. The platform writes each
follow-up and plans it (day 3 and day 7 after the first mail), and a person
presses Send. Dries wants to keep it that way for now, and to be able to switch
to automatic sending later. This file is what that later step needs.

## What is already in place

| Piece | Where | What it does |
|---|---|---|
| `can_go()` | `backend/app/api/mail.py` | Every check before a mail leaves: written, not sent, not skipped, deal still before Engaged, sender has a booking page. |
| `deliver()` | `backend/app/api/mail.py` | The one way a mail leaves. Renders the mail, sends it from the sender's own Gmail, logs it, plans the next follow-up and has it written in the background. The Send button calls it. An automatic run would call the same function, so the checks and the cadence stay the same. |
| `cadence.waiting()` | `backend/app/cadence.py` | When a written mail may go: a follow-up from its planned day on, and only while the deal is at Lead or Contacted. The board's "mail waiting" dot uses it. |
| Stop on booking | `backend/app/api/track.py` | A press on "Book a discovery call" moves the deal to Engaged, and that stops the follow-ups. |

## What is missing before it can be switched on

1. **Seeing replies. This is the one that matters.** A person sees a reply in
   their inbox and moves the deal. An automatic run would not, and would send
   follow-up 2 to somebody who has just replied.
   - **The permission is in place since 2026-12-08 (v=73).** The Gmail
     connection asks for `gmail.metadata` beside `gmail.send`. It gives headers
     only, never the text of a mail. Sabertask's Google client is Internal, so
     Google does not have to review the app.
   - What was granted is kept in `mailbox.scopes`; `mailbox.sees_replies(box)`
     says whether replies can be seen. A mailbox connected before that date
     has not granted it, and Settings asks its owner to connect once more.
   - **Still to build:** the check itself. The first mail's Gmail thread holds a message from the
     prospect's domain that is not an automatic reply (no `Auto-Submitted`
     header). If so, move the deal to Engaged and the cadence stops. A bounce
     from `mailer-daemon` means the address is bad: hold the deal for a person.
2. **A switch.** An admin setting, off by default. Possibly also an opt-in per
   rep, because it is their name on the mail.
3. **The run.** A background loop (see `webcheck.py` for the pattern). Each pass:
   - Pick drafts where `cadence.waiting()` holds and `step >= 1`. Never a first
     mail: a person always sends that one.
   - Skip a draft that is still being written.
   - The sender is the person who sent the first mail, so the follow-up lands
     in their Gmail thread. Their mailbox must be connected, without an error.
   - Check replies again just before sending.
   - Send with `deliver()`.
   - Send only on working days, 9:00 to 17:00 in the prospect's country.
   - Cap the mails per mailbox per day, and space them a few minutes apart.
4. **A trace.** Note "sent automatically" on the deal, and a column on
   `sentmail` saying how the mail left. The Mail tab can then show it.
5. **Decide what may go unread.** A follow-up written by Claude would leave
   without a person reading it. Options:
   - only drafts a rep has opened or approved;
   - everything except the plain templates;
   - everything.

   This is for Dries to decide.

## Switching it on

Do these steps in this order:

1. Build 1 to 4.
2. Have every rep reconnect their mailbox.
3. Run it for one rep for a week with the switch on and a low cap.
4. Then open it to everybody.
