"""Sabertask Sales: FastAPI serving the JSON API and the SPA."""

import re

from fastapi import Depends, FastAPI, Request
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlmodel import Session

from . import config, webfinder
from .auth import AuthMiddleware, authenticate, make_session_cookie
from .db import engine, get_session, init_db
from .api import (
    clients, companies, deals, hubspot, leads, mail, meta, quotes, reports, settings,
    tasks, transfer, users,
)
from .api import mailbox as mailbox_api
from .api import track as track_api
from .seed import DESKS, seed_if_empty, sync_passwords
from .serializers import user_dict

app = FastAPI(title=config.APP_NAME, docs_url=None, redoc_url=None)


@app.middleware("http")
async def no_cache_spa(request: Request, call_next):
    """The frontend has no build step, so a cached app.js is a stale app.

    Also tells the background worker somebody is here. The host's health
    check does not count: it calls every few seconds around the clock, and
    the worker would never let the database sleep."""
    if request.url.path != "/api/health":
        webfinder.poke()
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.endswith((".html", ".js", ".css")):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response


app.add_middleware(AuthMiddleware)


@app.on_event("startup")
def startup():
    init_db()
    seed_if_empty()
    sync_passwords()
    # The booking-page task for everybody, the first time this runs.
    try:
        from sqlmodel import Session as _Session
        from . import booking
        with _Session(engine) as session:
            booking.tasks_once(session)
    except Exception as error:  # noqa: BLE001 - a task is not worth a failed boot
        print("[booking] tasks not made: " + type(error).__name__ + ": " + str(error)[:120])
    # Open drafts from before the booking rule, written again once.
    try:
        from .api import mail as mail_api
        mail_api.rewrite_for_booking_once()
    except Exception as error:  # noqa: BLE001
        print("[mail] rewrite not started: " + type(error).__name__)
    # Idle until a row in the settings table tells it to work.
    webfinder.start()


@app.get("/api/health")
def health():
    """Also says which store it is on.

    Worth the two words: on a host with an ephemeral filesystem, a missing
    DATABASE_URL is not an error anywhere. The app starts, seeds itself, works
    all afternoon and loses the pipeline at the first restart. The only way to
    catch that is to ask it, from outside, what it is writing to."""
    from .db import ON_POSTGRES
    return {"ok": True, "app": config.APP_NAME,
            "store": "postgres" if ON_POSTGRES else "sqlite (not durable here)"}


class LoginIn(BaseModel):
    email: str
    password: str


@app.post("/api/login")
def login(payload: LoginIn, session: Session = Depends(get_session)):
    user = authenticate(session, payload.email, payload.password)
    if user is None:
        return JSONResponse({"detail": "Wrong email or password"}, status_code=401)
    response = JSONResponse({"ok": True, "user": user_dict(user)})
    response.set_cookie(
        config.SESSION_COOKIE, make_session_cookie(user.id),
        max_age=config.SESSION_MAX_AGE, httponly=True, samesite="lax",
        secure=config.SESSION_SECURE, path="/",
    )
    return response


@app.post("/api/logout")
def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(config.SESSION_COOKIE, path="/")
    return response


app.include_router(meta.router)
app.include_router(deals.router)
app.include_router(companies.router)
app.include_router(tasks.router)
app.include_router(clients.router)
app.include_router(leads.router)
app.include_router(mail.router)
app.include_router(quotes.router)
app.include_router(reports.router)
app.include_router(settings.router)
app.include_router(transfer.router)
app.include_router(hubspot.router)
app.include_router(users.router)
app.include_router(mailbox_api.router)
app.include_router(track_api.router)


# Everything between these two comments is for a laptop only. The page is
# rendered rather than served raw so the server can cut it out, which is the
# one reliable place to decide it: a template cannot know what password the
# server accepts, and a frontend check would ship the secret anyway and then
# hide it with CSS.
LOCAL_ONLY = re.compile(r"<!--local-only-->.*?<!--/local-only-->", re.DOTALL)


@app.get("/login", response_class=HTMLResponse)
def login_page():
    """Rendered rather than served raw, because what this page may say depends
    on where it is running.

    On a laptop it fills in the default password and lists the desk accounts,
    which is what makes the thing pleasant to work on. On a real deployment it
    does neither. It used to do both everywhere, which meant this public page
    printed the customer's own password to anybody who opened it: once in the
    hint and once, in plain text, in the value of the password field.
    """
    html = (config.FRONTEND_DIR / "login.html").read_text()
    if config.is_local_password():
        return HTMLResponse(html
                            .replace("{{APP_PASSWORD}}", config.APP_PASSWORD)
                            .replace("{{APP_EMAIL}}", DESKS[0]["email"]))
    # Nothing is filled in and nothing is hinted at. A browser that has signed
    # in here before offers the address itself.
    return HTMLResponse(LOCAL_ONLY.sub("", html)
                        .replace("{{APP_PASSWORD}}", "")
                        .replace("{{APP_EMAIL}}", ""))


@app.get("/invite", response_class=HTMLResponse)
def invite_page():
    """Where an invitation link lands. Outside the login gate by design: the
    person holding it has no account to sign in with yet, which is the entire
    point. What protects it is the signature on the link, checked by
    /api/invite/check before this page draws anything."""
    return HTMLResponse((config.FRONTEND_DIR / "invite.html").read_text())


@app.get("/login.html")
def login_page_alias():
    """The file is a template now, so nobody should reach it through the static
    mount and read an unsubstituted placeholder."""
    return RedirectResponse("/login", status_code=308)


@app.get("/")
def index():
    return FileResponse(config.FRONTEND_DIR / "index.html")


# Mounted last, so the routes above win on the paths they claim.
app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="static")
