"""Page language (FR-85, D64): Serbian text stays as the message id, English comes from one catalog.

Serbian is the default and needs no catalog. The English catalog is a gettext `.po` file
read at startup by the small parser below (no Babel: the template text is plain strings
and one language pair needs none of its tooling).
"""

import json
import re
from pathlib import Path
from typing import Any, Literal

from flask import Flask, abort, g, has_request_context, redirect, request
from flask.typing import ResponseReturnValue

from hintrun.db_classes import (
    PAGE_CLASS_ID_NAMES,
    get_page_class_language,
    get_student_class_languages,
)
from hintrun.request_context import current_user, get_conn

Language = Literal["sr", "en"]
DEFAULT_LANGUAGE: Language = "sr"
LANGUAGES: tuple[Language, ...] = ("sr", "en")
LANGUAGE_COOKIE = "lang"
COOKIE_MAX_AGE_S = 365 * 24 * 3600
LOCALE_DIR = Path(__file__).parent / "locale"
CATALOG_PATH = LOCALE_DIR / "en.po"
HTML_LANG: dict[Language, str] = {"sr": "sr-Latn", "en": "en"}
# Admin pages stay Serbian whatever the switch says (FR-85).
SERBIAN_ONLY_BLUEPRINTS = {"admin"}
STUDENT_BLUEPRINT = "student"

_QUOTED = re.compile(r'^(msgid|msgid_plural|msgstr(?:\[\d+\])?)?\s*"(.*)"\s*$')


def read_catalog(path: Path = CATALOG_PATH) -> dict[str, list[str]]:
    """Read a .po file into {msgid: [msgstr, ...]} (one entry per plural form)."""
    catalog: dict[str, list[str]] = {}
    msgid: str | None = None
    forms: dict[int, str] = {}
    field: str | None = None

    def flush() -> None:
        if msgid:
            catalog[msgid] = [forms[i] for i in sorted(forms)]

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _QUOTED.match(line)
        if match is None:
            raise ValueError(f"{path}: cannot read line: {raw!r}")
        keyword, body = match.groups()
        text = json.loads(f'"{body}"')
        if keyword == "msgid":
            flush()
            msgid, forms, field = text, {}, "msgid"
        elif keyword == "msgid_plural":
            field = "msgid_plural"
        elif keyword is not None:
            index = int(keyword[7:-1]) if "[" in keyword else 0
            forms[index] = text
            field = f"msgstr{index}"
        elif field == "msgid":
            msgid = (msgid or "") + text
        elif field is not None and field.startswith("msgstr"):
            forms[int(field[6:])] += text
    flush()
    return {key: value for key, value in catalog.items() if any(value)}


def requested_language() -> Language:
    """The language of this request: the one function that decides.

    A logged-in student follows their classes (FR-85, D64): a page about a class, an
    assignment or a submission is in that class's language; any other page is English
    only when every active class of theirs is English, otherwise (also with no class)
    Serbian. Staff and visitors follow the `lang` cookie, except on admin pages.
    """
    if not has_request_context():
        return DEFAULT_LANGUAGE
    if "language" not in g:
        g.language = _decide_language()
    language: Language = g.language
    return language


def _decide_language() -> Language:
    user = current_user()
    if user is not None and user.role == "student":
        return _student_language(user.id)
    if request.blueprint in SERBIAN_ONLY_BLUEPRINTS:
        return DEFAULT_LANGUAGE
    return _known(request.cookies.get(LANGUAGE_COOKIE))


def _student_language(student_id: int) -> Language:
    # Only student pages carry a student's class in their URL.
    if request.blueprint == STUDENT_BLUEPRINT:
        view_args = request.view_args or {}
        for id_name in PAGE_CLASS_ID_NAMES:
            id_value = view_args.get(id_name)
            if isinstance(id_value, int):
                found = get_page_class_language(
                    get_conn(), student_id, id_name, id_value
                )
                if found is not None:
                    return _known(found)
    languages = get_student_class_languages(get_conn(), student_id)
    return _known(languages.pop()) if len(languages) == 1 else DEFAULT_LANGUAGE


def _known(code: str | None) -> Language:
    """A stored or sent code as a Language: anything but English is Serbian."""
    return "en" if code == "en" else DEFAULT_LANGUAGE


def shows_language_switch() -> bool:
    """Staff and visitors get the switch; students and admin pages do not."""
    if not has_request_context():
        return False
    user = current_user()
    if user is not None and user.role == "student":
        return False
    return request.blueprint not in SERBIAN_ONLY_BLUEPRINTS


def local_path(target: str) -> str:
    """A same-site path only: a switch must not become an open redirect."""
    # Control characters: browsers drop tabs and newlines, so "/\t/host" would mean "//host".
    if any(ord(char) < 32 or ord(char) == 127 for char in target):
        return "/"
    if target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return "/"


def install(app: Flask) -> None:
    """Hook the catalog and the language switch into the app."""
    catalog = read_catalog()

    def gettext(message: str) -> str:
        if requested_language() == "en":
            forms = catalog.get(message)
            if forms:
                return forms[0]
        return message

    def ngettext(singular: str, plural: str, n: int) -> str:
        if requested_language() == "en":
            forms = catalog.get(singular)
            if forms and len(forms) > 1:
                return forms[0 if n == 1 else 1]
        return singular if n == 1 else plural

    env = app.jinja_env
    env.add_extension("jinja2.ext.i18n")
    env.install_gettext_callables(gettext, ngettext, newstyle=True)  # type: ignore[attr-defined]
    env.globals["html_lang"] = lambda: HTML_LANG[requested_language()]
    env.globals["shows_language_switch"] = shows_language_switch
    env.globals["page_language"] = requested_language

    @app.get("/language")
    def choose_language() -> ResponseReturnValue:
        """The same as /language/<code>, for a form that sends the code as `lang`."""
        return set_language(request.args.get("lang", ""))

    @app.get("/language/<code>")
    def set_language(code: str) -> ResponseReturnValue:
        """Remember the choice in a cookie and go back to the page it came from."""
        if code not in LANGUAGES:
            abort(404)
        response = redirect(local_path(request.args.get("next", "/")))
        response.set_cookie(
            LANGUAGE_COOKIE,
            code,
            max_age=COOKIE_MAX_AGE_S,
            samesite="Lax",
            secure=bool(app.config["SESSION_COOKIE_SECURE"]),
        )
        return response


def template_texts(template_dir: Path) -> dict[str, set[str]]:
    """Message ids of the `_()` / `gettext()` calls per template, for the completeness test."""
    from jinja2 import Environment, nodes

    env = Environment(extensions=["jinja2.ext.i18n"], autoescape=True)
    found: dict[str, set[str]] = {}
    for path in sorted(template_dir.glob("*.html")):
        texts: set[str] = set()
        tree = env.parse(path.read_text(encoding="utf-8"))
        for call in tree.find_all(nodes.Call):
            callee: Any = call.node
            if not (isinstance(callee, nodes.Name) and callee.name in ("_", "gettext")):
                continue
            first = call.args[0] if call.args else None
            if not isinstance(first, nodes.Const):
                raise TypeError(f"{path.name}: _() needs a literal string")
            texts.add(first.value)
        if texts:
            found[path.name] = texts
    return found
