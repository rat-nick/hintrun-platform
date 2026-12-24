"""The landing page's waitlist form and its privacy notice (FR-95, ticket 110).

Public pages: no login. The form is shown, and accepted, only when the data holder is
configured ([waitlist] in config.toml), because the notice must name them.
"""

import logging

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from hintrun.i18n import requested_language
from hintrun.request_context import get_conn, get_settings
from hintrun.structured_logging import log_event
from hintrun.waitlist import (
    CONSENT_FIELD,
    FIELDS,
    HONEYPOT_FIELD,
    MAX_EMAIL_CHARS,
    MAX_INSTITUTION_CHARS,
    MAX_MESSAGE_CHARS,
    MAX_NAME_CHARS,
    ROLES,
    Problem,
    save_signup,
    signup_from,
    signup_problems,
    typed_values,
)

bp = Blueprint("waitlist", __name__)
logger = logging.getLogger(__name__)

# After a signup the visitor lands on "/?prijava=ok#lista-cekanja" (post/redirect/get).
THANKS_ARG = "prijava"
THANKS_VALUE = "ok"
SECTION_ANCHOR = "lista-cekanja"


def render_landing(
    values: dict[str, str] | None = None,
    consented: bool = False,
    problems: dict[str, Problem] | None = None,
    status: int = 200,
) -> ResponseReturnValue:
    """The landing page (FR-94), with the waitlist form as typed after an error."""
    settings = get_settings()
    return (
        render_template(
            "landing.html",
            video_url=settings.landing.video_url,
            waitlist_open=settings.waitlist.is_open,
            thanks=request.args.get(THANKS_ARG) == THANKS_VALUE,
            values=values or dict.fromkeys(FIELDS, ""),
            consented=consented,
            problems=problems or {},
            roles=ROLES,
            limits={
                "email": MAX_EMAIL_CHARS,
                "name": MAX_NAME_CHARS,
                "institution": MAX_INSTITUTION_CHARS,
                "message": MAX_MESSAGE_CHARS,
            },
        ),
        status,
    )


def _thanks() -> ResponseReturnValue:
    return redirect(url_for("index", prijava=THANKS_VALUE, _anchor=SECTION_ANCHOR), 303)


@bp.post("/waitlist")
def sign_up() -> ResponseReturnValue:
    if not get_settings().waitlist.is_open:
        abort(404)
    # A filled hidden field is a bot: it gets the same answer, and nothing is stored.
    if request.form.get(HONEYPOT_FIELD, "") != "":
        log_event(logger, "waitlist_trap")
        return _thanks()

    values = typed_values(request.form)
    consented = request.form.get(CONSENT_FIELD) == "1"
    problems = signup_problems(values, consented)
    if problems:
        return render_landing(values, consented, problems, status=400)

    language = requested_language()
    entry_id, is_new = save_signup(get_conn(), signup_from(values), language)
    get_conn().commit()
    log_event(
        logger, "waitlist_signup", entry_id=entry_id, new=is_new, ui_language=language
    )
    # The same answer for a new and a repeated email: the form must not reveal who
    # is on the list (FR-95).
    return _thanks()


@bp.get("/privatnost")
def privacy_notice() -> ResponseReturnValue:
    waitlist = get_settings().waitlist
    return render_template(
        "privacy.html",
        waitlist_open=waitlist.is_open,
        holder_name=waitlist.holder_name,
        holder_email=waitlist.holder_email,
    )
