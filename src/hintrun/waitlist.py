"""The waitlist on the landing page (FR-95): checking a signup, storing it, the CSV export.

Entries are adults' contact data (requirements 5.2): they are never logged (only the
entry id) and never reach the LLM. No IP address is stored; nginx limits the rate.
"""

import csv
import datetime
import io
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

import psycopg
import psycopg.rows

from hintrun.i18n import Language

# The column limits of waitlist_entries (migration 20261211130000).
MAX_EMAIL_CHARS = 254
MAX_NAME_CHARS = 200
MAX_INSTITUTION_CHARS = 200
MAX_MESSAGE_CHARS = 1000

# Stored codes, in the order the form lists them. Their words live in the templates
# (in the page's language) and in ROLE_WORDS_SR for the admin's CSV.
ROLES = ("teacher", "school_leadership", "university", "other")
ROLE_WORDS_SR = {
    "teacher": "nastavnik",
    "school_leadership": "rukovodstvo škole",
    "university": "univerzitet",
    "other": "drugo",
}

# The form's field names. HONEYPOT is hidden from people; a bot that fills it gets the
# thank-you and nothing is stored.
FIELDS = ("email", "name", "institution", "role", "message")
CONSENT_FIELD = "consent"
HONEYPOT_FIELD = "website"

Problem = Literal[
    "email_missing",
    "email_invalid",
    "email_too_long",
    "name_missing",
    "name_too_long",
    "institution_missing",
    "institution_too_long",
    "role_missing",
    "message_too_long",
    "consent_missing",
]

# Excel runs a cell that starts with one of these as a formula (OWASP CSV injection).
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
# Excel in a Serbian locale splits CSV on ";" (see roster.choose_delimiter); the BOM
# makes it read UTF-8, so "š" and "đ" survive a double click.
CSV_DELIMITER = ";"
CSV_BOM = "﻿"
CSV_HEADER = (
    "prijavljeno",
    "izmenjeno",
    "e-pošta",
    "ime",
    "ustanova",
    "uloga",
    "poruka",
    "jezik",
    "saglasnost",
)
CSV_TIME_FORMAT = "%Y-%m-%d %H:%M"


@dataclass(frozen=True)
class Signup:
    email: str
    name: str
    institution: str
    role: str
    message: str | None


@dataclass(frozen=True)
class WaitlistEntry:
    id: int
    email: str
    name: str
    institution: str
    role: str
    message: str | None
    language: str
    consented_at: datetime.datetime
    created_at: datetime.datetime
    updated_at: datetime.datetime


def typed_values(form: Mapping[str, str]) -> dict[str, str]:
    """The form's text fields as typed, trimmed, for checking and for showing back.

    NUL is dropped: Postgres refuses it in text, and no person types it. Line breaks
    become one character: a browser counts one for `maxlength` but sends CRLF.
    """
    return {name: _plain_text(form.get(name, "")) for name in FIELDS}


def _plain_text(value: str) -> str:
    return value.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()


def email_problem(email: str) -> Problem | None:
    if email == "":
        return "email_missing"
    if len(email) > MAX_EMAIL_CHARS:
        return "email_too_long"
    local, at, domain = email.partition("@")
    looks_right = (
        at == "@"
        and local != ""
        and "@" not in domain
        and "." in domain
        and not domain.startswith(".")
        and not domain.endswith(".")
        and not any(char.isspace() for char in email)
    )
    return None if looks_right else "email_invalid"


def _text_problem(
    value: str, max_chars: int, missing: Problem, too_long: Problem
) -> Problem | None:
    if value == "":
        return missing
    if len(value) > max_chars:
        return too_long
    return None


def signup_problems(values: Mapping[str, str], consented: bool) -> dict[str, Problem]:
    """One problem per field that is wrong, by field name; empty when all are right."""
    found: dict[str, Problem | None] = {
        "email": email_problem(values["email"]),
        "name": _text_problem(
            values["name"], MAX_NAME_CHARS, "name_missing", "name_too_long"
        ),
        "institution": _text_problem(
            values["institution"],
            MAX_INSTITUTION_CHARS,
            "institution_missing",
            "institution_too_long",
        ),
        "role": None if values["role"] in ROLES else "role_missing",
        "message": (
            "message_too_long" if len(values["message"]) > MAX_MESSAGE_CHARS else None
        ),
        CONSENT_FIELD: None if consented else "consent_missing",
    }
    return {name: problem for name, problem in found.items() if problem is not None}


def signup_from(values: Mapping[str, str]) -> Signup:
    """A checked form as a Signup; an empty message is stored as none."""
    return Signup(
        email=values["email"],
        name=values["name"],
        institution=values["institution"],
        role=values["role"],
        message=values["message"] or None,
    )


def save_signup(
    conn: psycopg.Connection, signup: Signup, language: Language
) -> tuple[int, bool]:
    """Insert the entry, or update the one with the same email in any case.

    Returns (entry id, whether it is new). The caller must not tell the visitor which
    it was (FR-95). `xmax = 0` holds only for a row this statement inserted.
    """
    row = conn.execute(
        """
        INSERT INTO waitlist_entries
            (email, name, institution, role, message, language, consented_at)
        VALUES (%s, %s, %s, %s, %s, %s, now())
        ON CONFLICT ((lower(email))) DO UPDATE SET
            email = EXCLUDED.email,
            name = EXCLUDED.name,
            institution = EXCLUDED.institution,
            role = EXCLUDED.role,
            message = EXCLUDED.message,
            language = EXCLUDED.language,
            consented_at = EXCLUDED.consented_at,
            updated_at = now()
        RETURNING id, (xmax = 0) AS inserted
        """,
        (
            signup.email,
            signup.name,
            signup.institution,
            signup.role,
            signup.message,
            language,
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING returned no row")
    return int(row[0]), bool(row[1])


_ENTRY_COLUMNS = """
    id, email, name, institution, role, message, language, consented_at, created_at,
    updated_at
"""


def list_entries(conn: psycopg.Connection) -> list[WaitlistEntry]:
    """Every entry, newest signup first."""
    with conn.cursor(row_factory=psycopg.rows.class_row(WaitlistEntry)) as cur:
        cur.execute(
            f"SELECT {_ENTRY_COLUMNS} FROM waitlist_entries"  # noqa: S608 - constant
            " ORDER BY created_at DESC, id DESC"
        )
        return cur.fetchall()


def get_entry(conn: psycopg.Connection, entry_id: int) -> WaitlistEntry | None:
    with conn.cursor(row_factory=psycopg.rows.class_row(WaitlistEntry)) as cur:
        cur.execute(
            f"SELECT {_ENTRY_COLUMNS} FROM waitlist_entries"  # noqa: S608 - constant
            " WHERE id = %s",
            (entry_id,),
        )
        return cur.fetchone()


def delete_entry(conn: psycopg.Connection, entry_id: int) -> bool:
    deleted = conn.execute(
        "DELETE FROM waitlist_entries WHERE id = %s", (entry_id,)
    ).rowcount
    return deleted == 1


def safe_cell(value: str) -> str:
    """A cell Excel shows as text: one that would start a formula gets a leading '."""
    return "'" + value if value.startswith(FORMULA_STARTS) else value


def entries_csv(entries: list[WaitlistEntry], zone: datetime.tzinfo) -> str:
    """The list as CSV for Excel: BOM, ";" between cells, times at the school's clock."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=CSV_DELIMITER)
    writer.writerow(CSV_HEADER)
    for entry in entries:
        writer.writerow(
            [
                safe_cell(cell)
                for cell in (
                    entry.created_at.astimezone(zone).strftime(CSV_TIME_FORMAT),
                    entry.updated_at.astimezone(zone).strftime(CSV_TIME_FORMAT),
                    entry.email,
                    entry.name,
                    entry.institution,
                    ROLE_WORDS_SR.get(entry.role, entry.role),
                    entry.message or "",
                    entry.language,
                    entry.consented_at.astimezone(zone).strftime(CSV_TIME_FORMAT),
                )
            ]
        )
    return CSV_BOM + out.getvalue()


def count_entries(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM waitlist_entries")
        row = cur.fetchone()
    return int(row[0]) if row else 0
