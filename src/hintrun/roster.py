import csv
import io
import logging
import uuid
from dataclasses import dataclass
from typing import Annotated, Any

import psycopg.errors
from flask import (
    Blueprint,
    Response,
    abort,
    redirect,
    render_template,
    request,
    url_for,
)
from flask.typing import ResponseReturnValue
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)
from pydantic_core import PydanticCustomError

from hintrun.db_accounts import (
    NewStudent,
    enroll_students_by_username,
    find_enrolled_pairs,
    find_existing_usernames,
    find_students_not_taught_by,
    insert_students,
)
from hintrun.passwords import find_password_problem, hash_password
from hintrun.request_context import (
    current_staff,
    get_conn,
    get_settings,
    staff_guard,
)
from hintrun.roster_previews import (
    Action,
    Preview,
    PreviewRow,
    delete_expired_previews,
    delete_preview,
    load_preview,
    store_preview,
)
from hintrun.structured_logging import log_event
from hintrun.teacher_db import TeacherClass, list_classes
from hintrun.texts import is_english, tr

bp = Blueprint("roster", __name__, template_folder="templates", url_prefix="/roster")
logger = logging.getLogger(__name__)

EXPECTED_COLUMNS = ["username", "firstname", "lastname", "password"]

# Raw cell text is shown back to the teacher on invalid rows. A cell in a broken
# file can be huge, so only this many characters are kept for display.
DISPLAY_LIMIT = 100


# Invented names. The passwords satisfy the rules, so the sample is itself a valid file.
SAMPLE_CSV = (
    "username,firstname,lastname,password\r\n"
    "2526-3b-01,Ana,Marković,start-Kruska-41\r\n"
    "2526-3b-02,Uroš,Čolić,start-Jabuka-52\r\n"
    "2526-3b-03,Hana,Ćirić,start-Sljiva-63\r\n"
)


@dataclass(frozen=True)
class Problem:
    field: str | None
    code: str


class ImportRow(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    # Limits match the students table (username varchar(30), name varchar(255)).
    username: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)
    ]
    firstname: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    lastname: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    # Not stripped: the password is hashed exactly as given. repr=False keeps it out
    # of tracebacks, assertion output and any log line that prints the row.
    password: str = Field(repr=False)

    @field_validator("username")
    @classmethod
    def no_at_sign(cls, value: str) -> str:
        # Login tells teachers (email) and students (username) apart by "@" (D29).
        if "@" in value:
            raise PydanticCustomError("username_has_at", "username must not contain @")
        # PostgreSQL text cannot hold NUL, so the lookup query would fail with a 500;
        # no school username contains control characters anyway.
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise PydanticCustomError(
                "username_has_control", "username must not contain control characters"
            )
        return value

    @field_validator("password")
    @classmethod
    def follows_password_policy(cls, value: str) -> str:
        # The message is never shown: only the error code is kept (see read_rows).
        problem = find_password_problem(value)
        if problem is not None:
            raise PydanticCustomError(problem.value, "password breaks the policy")
        return value

    @property
    def name(self) -> str:
        return f"{self.firstname} {self.lastname}".strip()


@dataclass(frozen=True)
class RowResult:
    line: int
    username: str  # raw text for display, never used for the import
    name: str  # raw text for display, never used for the import
    problems: list[Problem]
    row: ImportRow | None  # set only when the row has no problems
    # How long the password cell is, so a too short or too long one can say by how
    # much. The text itself is never kept. None when the line has the wrong width.
    password_length: int | None = None


@dataclass(frozen=True)
class ParsedFile:
    rows: list[RowResult]
    problems: list[Problem]  # about the file as a whole, not about one row
    delimiter: str = ","  # the separator the file was read with (choose_delimiter)

    @property
    def is_valid(self) -> bool:
        return not self.problems and all(not r.problems for r in self.rows)

    def rows_to_import(self) -> list[ImportRow]:
        """The rows to write, available only when the whole file is valid.

        A file is imported entirely or not at all (D31). The valid rows of a
        rejected file still carry an ImportRow for display, so this is the one way
        to get rows for writing, and it refuses when anything in the file is wrong.
        """
        if not self.is_valid:
            raise ValueError("a file with problems must not be imported")
        return [r.row for r in self.rows if r.row is not None]


@dataclass(frozen=True)
class ClassEnrollment:
    """One selected class for one student: its name, and whether the student was
    already enrolled before this request (so the import adds nothing for them)."""

    name: str
    already: bool


@dataclass(frozen=True)
class RowView:
    """One table row of the result page. See the contract at the top of roster.html."""

    line: int
    username: str
    name: str
    problems: list[Problem]
    password_length: int | None
    action: Action | None  # None for every row unless the whole file is valid
    # The selected classes, in the order of the form. Empty unless the whole file is
    # valid and at least one class was selected.
    enrollments: list[ClassEnrollment]


@dataclass(frozen=True)
class ImportView:
    committed: bool  # True only after the rows were written
    file_problems: list[Problem]
    rows: list[RowView]
    classes: list[TeacherClass]  # the classes selected on the form (FR-29)
    # The result page after an import has no rows (POST/redirect/GET, ticket 156):
    # its counts come from the redirect instead.
    summary: "ImportSummary | None" = None
    # Shown on the preview (ticket 157). Teacher-supplied text, already cleaned.
    file_name: str = ""
    delimiter: str = ","
    # (new accounts, existing students) among the rows that have no problem, for a
    # rejected file: nothing is created, but the teacher sees what the rest would do.
    row_counts: tuple[int, int] | None = None

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.rows if r.problems)

    @property
    def created_count(self) -> int:
        if self.summary is not None:
            return self.summary.created
        if self.row_counts is not None:
            return self.row_counts[0]
        return sum(1 for r in self.rows if r.action == "create")

    @property
    def existing_count(self) -> int:
        if self.summary is not None:
            return self.summary.existing
        if self.row_counts is not None:
            return self.row_counts[1]
        return sum(1 for r in self.rows if r.action == "exists")

    @property
    def new_enrollments(self) -> int:
        if self.summary is not None:
            return self.summary.new_enrollments
        return sum(1 for r in self.rows for e in r.enrollments if not e.already)

    @property
    def existing_enrollments(self) -> int:
        if self.summary is not None:
            return self.summary.existing_enrollments
        return sum(1 for r in self.rows for e in r.enrollments if e.already)


@dataclass(frozen=True)
class ImportSummary:
    """What an import did, in counts only: it travels in the result page's URL, so it
    never holds a username or a name."""

    created: int
    existing: int
    new_enrollments: int
    existing_enrollments: int


def build_view(
    parsed: ParsedFile,
    actions: dict[int, Action],
    committed: bool,
    classes: list[TeacherClass] | None = None,
    enrollments: dict[int, list[ClassEnrollment]] | None = None,
    file_name: str = "",
    row_counts: tuple[int, int] | None = None,
) -> ImportView:
    """Turn a parse result into what the result page shows.

    `actions` maps a line number to what the import does with that row; it is only
    needed, and only used, when the whole file is valid. A file is imported entirely
    or not at all (D31), so in a rejected file even the good rows get no action: the
    page must not suggest that they will be created.

    `enrollments` maps a line number to the selected classes for that row; like
    `actions` it is used only when the whole file is valid.

    The password is never copied. RowResult.row holds it, so this function reads
    only the display fields.
    """
    if committed and not parsed.is_valid:
        raise ValueError("a file with problems cannot have been committed")

    rows: list[RowView] = []
    for result in parsed.rows:
        action = actions[result.line] if parsed.is_valid else None
        rows.append(
            RowView(
                line=result.line,
                username=result.username,
                name=result.name,
                problems=result.problems,
                password_length=result.password_length,
                action=action,
                enrollments=(enrollments or {}).get(result.line, [])
                if parsed.is_valid
                else [],
            )
        )
    return ImportView(
        committed=committed,
        file_problems=parsed.problems,
        rows=rows,
        classes=classes or [],
        file_name=file_name,
        delimiter=parsed.delimiter,
        row_counts=row_counts,
    )


def classify_rows(parsed: ParsedFile, existing: set[str]) -> dict[int, Action]:
    """What the import does with each row, keyed by CSV line (what build_view needs).

    `existing` is what find_existing_usernames returned for these rows' usernames.
    Raises if the file has any problem: only an accepted file has actions (D31).
    """
    importable = parsed.rows_to_import()
    # Every row of a valid file has an ImportRow, so the two lists line up.
    return {
        result.line: "exists" if row.username in existing else "create"
        for result, row in zip(parsed.rows, importable, strict=True)
    }


def students_to_create(parsed: ParsedFile, existing: set[str]) -> list[NewStudent]:
    """The new accounts to insert, with their passwords hashed.

    Hashing is slow on purpose, so it is done only for students that will be created,
    never for a student who already exists and never for a file with a problem. Since
    ticket 156 it runs when a valid file is stored as a preview (preview_rows), up to
    roster.max_rows hashes per upload. Raises if the file has any problem.
    """
    return [
        NewStudent(row.username, row.name, hash_password(row.password))
        for row in parsed.rows_to_import()
        if row.username not in existing
    ]


def file_problem(code: str, rows: list[RowResult] | None = None) -> ParsedFile:
    return ParsedFile(rows=rows or [], problems=[Problem(None, code)])


def display_cell(cells: list[str], index: int) -> str:
    """Raw text of one cell for the result page. The password column is never read."""
    if index >= len(cells):
        return ""
    return cells[index].strip()[:DISPLAY_LIMIT]


def column_positions(header: list[str]) -> dict[str, int] | None:
    """Where each required column is in the file, or None if the header is unusable.

    Every required name must appear exactly once, in any letter case ("Username"
    and "USERNAME" both count). Two columns that differ only in case count as the
    same name, so they make the header ambiguous. Any other column is ignored,
    wherever it is.
    """
    names = [name.lower() for name in header]
    if any(names.count(name) != 1 for name in EXPECTED_COLUMNS):
        return None
    return {name: names.index(name) for name in EXPECTED_COLUMNS}


def check_row(
    line: int,
    cells: list[str],
    columns: dict[str, int],
    width: int,
    seen_usernames: set[str],
) -> RowResult:
    """Validate one CSV line. Every problem of the line ends up in one RowResult.

    Only the required columns are read. The cells of any other column are never
    validated, stored or shown: they may hold data we must not keep (CLAUDE.md).
    """
    problems: list[Problem] = []
    import_row: ImportRow | None = None

    if len(cells) != width:
        problems.append(Problem(None, "wrong_column_count"))
    else:
        values = {name: cells[index] for name, index in columns.items()}
        try:
            import_row = ImportRow.model_validate(values)
        except ValidationError as e:
            # Field name and error type only: err["input"] holds the submitted value,
            # which can be a password.
            for err in e.errors():
                field = str(err["loc"][0]) if err["loc"] else None
                problems.append(Problem(field, err["type"]))
        else:
            # Lowercased because the unique index is on LOWER(username).
            key = import_row.username.lower()
            if key in seen_usernames:
                problems.append(Problem("username", "duplicate_username"))
            else:
                seen_usernames.add(key)

    firstname = display_cell(cells, columns["firstname"])
    lastname = display_cell(cells, columns["lastname"])
    return RowResult(
        line=line,
        username=display_cell(cells, columns["username"]),
        name=f"{firstname} {lastname}".strip(),
        problems=problems,
        row=import_row if not problems else None,
        password_length=len(cells[columns["password"]])
        if len(cells) == width
        else None,
    )


def choose_delimiter(text: str) -> str:
    """Excel in a Serbian locale saves "CSV" with semicolons, so both are accepted.

    No csv.Sniffer: it guesses, and a wrong guess gives confusing errors. The file
    uses ";" only if its first line, split on ";", contains every required column
    name (in any letter case); every other file is read with "," and a wrong header
    is reported as such.
    """
    first_line = text.partition("\n")[0].rstrip("\r").lower()
    if set(EXPECTED_COLUMNS) <= set(first_line.split(";")):
        return ";"
    return ","


def read_rows(raw: bytes, max_rows: int) -> ParsedFile:
    try:
        # utf-8-sig drops the BOM that Excel writes in "CSV UTF-8" files.
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return file_problem("not_utf8")

    # strict=True makes a bad quote an error instead of silently swallowing lines.
    delimiter = choose_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    rows: list[RowResult] = []
    seen_usernames: set[str] = set()

    try:
        header = next(reader, None)
        if header is None:
            return file_problem("empty_file")
        columns = column_positions(header)
        if columns is None:
            return file_problem("invalid_header")

        for cells in reader:
            line = reader.line_num
            if not cells:  # blank line, normal at the end of an export
                continue
            if len(rows) >= max_rows:
                return file_problem("too_many_rows", rows)
            rows.append(check_row(line, cells, columns, len(header), seen_usernames))
    except csv.Error:
        # Also raised for a cell over the csv module's field size limit.
        return file_problem("malformed_csv", rows)

    if not rows:
        return file_problem("no_rows")
    return ParsedFile(rows=rows, problems=[], delimiter=delimiter)


def selectable_classes() -> list[TeacherClass]:
    """The classes this staff member may enroll students in: their own, or every class
    for an admin, and only active ones (an inactive class is hidden from the form)."""
    staff = current_staff()
    return [c for c in list_classes(get_conn(), staff.id, staff.is_admin) if c.active]


def read_posted_class_ids() -> list[int]:
    """The class ids of the form, as integers. A value that is not a number cannot
    come from our form, so the request is refused (400)."""
    try:
        return sorted({int(value) for value in request.form.getlist("classes")})
    except ValueError:
        abort(400)


def chosen_classes() -> tuple[list[TeacherClass] | None, list[int]]:
    """Check the posted class ids on the server; never trust the form.

    Returns (classes, posted ids). `classes` is None when a class is inactive: that is
    a legitimate race (deactivated in another tab), so the page says so instead of
    failing. An id that is not one of the caller's classes (or does not exist) refuses
    the whole request with 404 and nothing is written, the same answer for both
    (D40): the teacher cannot tell another teacher's class from a missing one.
    """
    staff = current_staff()
    listed = list_classes(get_conn(), staff.id, staff.is_admin)
    ids = read_posted_class_ids()
    if not set(ids) <= {c.id for c in listed}:
        abort(404)
    # In the order of the form (newest class first), not numeric id order.
    chosen = [c for c in listed if c.id in ids]
    if not all(c.active for c in chosen):
        return None, ids
    return chosen, ids


def refuse_students_of_others(
    parsed: ParsedFile, classes: list[TeacherClass]
) -> ParsedFile:
    """Mark every row that would enroll a student this teacher does not teach.

    Enrolling an existing student in your class would let you reset their password
    (FR-2c checks enrollment) and so take over another teacher's student (ticket 096).
    A teacher may enroll only new students and students already in one of their own
    classes; anyone else joins with the class code, which is the student's own action.
    An admin may enroll anyone, and an import without classes enrolls no one.

    The marked row gets a problem, so the whole file is refused (D31). Rows that
    already have another problem are checked too, so the teacher sees every problem
    in one round. The problem names neither the other teacher nor their class (D40).
    """
    lookups = {r.line: _username_to_check(r) for r in parsed.rows}
    foreign = students_not_yours([u for u in lookups.values() if u], classes)
    if not foreign:
        return parsed
    rows = [
        RowResult(
            line=r.line,
            username=r.username,
            name=r.name,
            problems=[*r.problems, Problem("username", "student_not_yours")],
            row=None,  # a row with a problem carries no ImportRow
            password_length=r.password_length,
        )
        if lookups[r.line] in foreign
        else r
        for r in parsed.rows
    ]
    return ParsedFile(rows=rows, problems=parsed.problems, delimiter=parsed.delimiter)


def students_not_yours(usernames: list[str], classes: list[TeacherClass]) -> set[str]:
    """Which of these usernames belong to an existing student the caller may not
    enroll (see refuse_students_of_others). Empty for an admin and without classes."""
    staff = current_staff()
    if not classes or staff.is_admin or not usernames:
        return set()
    return find_students_not_taught_by(get_conn(), usernames, staff.id)


def _username_to_check(result: RowResult) -> str:
    """The username the ownership check looks up for one row ("" for none).

    A valid row uses exactly the username the import would write. A row with another
    problem has only its display text; one containing NUL is skipped, because
    PostgreSQL text cannot hold it and no student can have it.
    """
    if result.row is not None:
        return result.row.username
    return "" if "\x00" in result.username else result.username


def enrollment_plan(
    rows: list[PreviewRow], classes: list[TeacherClass]
) -> dict[int, list[ClassEnrollment]]:
    """Per CSV line, the selected classes and whether the student is enrolled already.

    One query for all students and classes. Used by the preview and by the result.
    """
    if not classes:
        return {}
    pairs = find_enrolled_pairs(
        get_conn(), [r.username for r in rows], [c.id for c in classes]
    )
    return {
        row.line: [
            ClassEnrollment(c.name, (row.username, c.id) in pairs) for c in classes
        ]
        for row in rows
    }


def preview_rows(parsed: ParsedFile, existing: set[str]) -> list[PreviewRow]:
    """What a preview record holds for an accepted file: display fields, the action,
    and a password hash for each row that will create an account (none otherwise).

    The plaintext password is read here, hashed by students_to_create, and dropped.
    Raises if the file has any problem.
    """
    actions = classify_rows(parsed, existing)
    hashes = {s.username: s.password_hash for s in students_to_create(parsed, existing)}
    return [
        PreviewRow(
            line=result.line,
            username=row.username,
            firstname=row.firstname,
            lastname=row.lastname,
            action=actions[result.line],
            password_hash=hashes.get(row.username),
        )
        for result, row in zip(parsed.rows, parsed.rows_to_import(), strict=True)
    ]


def preview_view(
    rows: list[PreviewRow],
    actions: dict[int, Action] | None,
    committed: bool,
    classes: list[TeacherClass],
    enrollments: dict[int, list[ClassEnrollment]],
    not_yours: set[str] | None = None,
    file_name: str = "",
    delimiter: str = ",",
) -> ImportView:
    """The result page for a stored preview: before the import, after it, or refused.

    A row whose student is in `not_yours` gets the ownership problem, which refuses
    the whole file (D31); then no row has an action and none shows enrollments, but
    the counts still say what the other rows would do.
    """
    refused = bool(not_yours)
    row_counts: tuple[int, int] | None = None
    if refused and actions is not None:
        fine = [r.line for r in rows if r.username not in (not_yours or set())]
        row_counts = (
            sum(1 for line in fine if actions[line] == "create"),
            sum(1 for line in fine if actions[line] == "exists"),
        )
    return ImportView(
        committed=committed,
        file_problems=[],
        rows=[
            RowView(
                line=r.line,
                username=r.username,
                name=r.name,
                problems=[Problem("username", "student_not_yours")]
                if refused and not_yours and r.username in not_yours
                else [],
                password_length=None,
                action=None if refused or actions is None else actions[r.line],
                enrollments=[] if refused else enrollments.get(r.line, []),
            )
            for r in rows
        ],
        classes=classes,
        file_name=file_name,
        delimiter=delimiter,
        row_counts=row_counts,
    )


def _refused(code: str) -> ImportView:
    """A page that says only why nothing was written: no table, no classes."""
    return ImportView(
        committed=False, file_problems=[Problem(None, code)], rows=[], classes=[]
    )


def _counts_without_problems(parsed: ParsedFile) -> tuple[int, int] | None:
    """(new, existing) among the rows that have no problem, or None when the file as a
    whole is unreadable (then there are no rows to count)."""
    if parsed.problems:
        return None
    named = [
        r.row.username for r in parsed.rows if r.row is not None and not r.problems
    ]
    existing = find_existing_usernames(get_conn(), named)
    return len(named) - len(existing), len(existing)


def _upload_file_name(name: str | None) -> str:
    """The uploaded file's name for the preview page. Teacher-supplied text, so control
    characters (PostgreSQL text cannot hold NUL) are dropped and the length is capped."""
    cleaned = "".join(ch for ch in (name or "") if ord(ch) >= 32 and ord(ch) != 127)
    return cleaned.strip()[:DISPLAY_LIMIT]


@bp.post("/import")
def import_roster() -> ResponseReturnValue:
    """Check a CSV file of students. See the contract at the top of roster.html.

    This writes no student and no enrollment. A file with any problem is shown with its
    problems and nothing is stored. A file without problems is stored as a preview
    record (password hashes only, FR-112) and the teacher is sent to its page, where
    one click imports it.
    """
    settings = get_settings().roster
    # Classes first: a forbidden id refuses the request before anything else happens.
    classes, posted_ids = chosen_classes()
    if classes is None:
        return _render(_refused("class_inactive"), posted_ids)

    # Flask answers 400 if the field is missing (a crafted request, not our form).
    upload = request.files["roster"]
    parsed = read_rows(upload.read(), max_rows=settings.max_rows)

    # Which usernames exist is read BEFORE the ownership check, never after. A student
    # someone else creates between the two reads is then one this import tries to
    # insert, which fails with UniqueViolation and writes nothing. In the other order
    # it would count as existing and be enrolled without the check having seen it.
    # The import from the record repeats both reads in this order.
    existing: set[str] = set()
    if parsed.is_valid:
        named = [row.username for row in parsed.rows_to_import()]
        existing = find_existing_usernames(get_conn(), named)
    parsed = refuse_students_of_others(parsed, classes)

    file_name = _upload_file_name(upload.filename)
    if not parsed.is_valid:
        view = build_view(
            parsed,
            actions={},
            committed=False,
            classes=classes,
            file_name=file_name,
            row_counts=_counts_without_problems(parsed),
        )
        return _render(view, posted_ids)

    rows = preview_rows(parsed, existing)
    preview_id = store_preview(
        get_conn(),
        staff_id=current_staff().id,
        file_name=file_name,
        delimiter=parsed.delimiter,
        class_ids=[c.id for c in classes],
        rows=rows,
        minutes=settings.preview_minutes,
    )
    get_conn().commit()
    log_event(
        logger,
        "roster_previewed",
        actor_id=current_staff().id,
        students_total=len(rows),
        students_to_create=sum(1 for r in rows if r.action == "create"),
        classes_selected=len(classes),
    )
    # 303: the browser follows with a GET, so a reload shows the preview again
    # instead of sending the file a second time.
    return redirect(url_for("roster.show_preview", preview_id=preview_id), code=303)


def classes_still_allowed(class_ids: list[int]) -> list[TeacherClass] | None:
    """The stored classes, checked again: None unless every one is still this staff
    member's (any class for an admin) and active. In the order of the form."""
    staff = current_staff()
    listed = list_classes(get_conn(), staff.id, staff.is_admin)
    chosen = [c for c in listed if c.id in class_ids]
    if len(chosen) != len(set(class_ids)) or not all(c.active for c in chosen):
        return None
    return chosen


def current_actions(rows: list[PreviewRow], existing: set[str]) -> dict[int, Action]:
    """What the import would do with each stored row now: a student created since the
    preview is "exists" (left as it is, D31), so the page and the import agree."""
    return {r.line: "exists" if r.username in existing else "create" for r in rows}


def _owned_preview(preview_id: uuid.UUID, for_update: bool) -> Preview | None:
    """The caller's own unexpired record, or None: a missing, expired, already
    imported or someone else's record look the same, for admins too.

    Expired records (anyone's) are deleted first, so hashes do not wait for the next
    upload to disappear (the upload and the worker delete them too).
    """
    delete_expired_previews(get_conn())
    get_conn().commit()
    return load_preview(
        get_conn(), preview_id, current_staff().id, for_update=for_update
    )


@bp.get("/import/<uuid:preview_id>")
def show_preview(preview_id: uuid.UUID) -> ResponseReturnValue:
    """The preview of a checked file, with the "Uvezi" button. Writes nothing."""
    preview = _owned_preview(preview_id, for_update=False)
    if preview is None:
        # Same page as the POST: expired, imported, or not the caller's look alike.
        return _render(None, [], gone=True), 410
    classes = classes_still_allowed(preview.class_ids)
    if classes is None:
        return _render(_refused("class_unavailable"), preview.class_ids)
    # The import's checks, in its order, so a preview it would refuse says so now and
    # shows no "Uvezi" button.
    usernames = [r.username for r in preview.rows]
    existing = find_existing_usernames(get_conn(), usernames)
    not_yours = students_not_yours(usernames, classes)
    actions = current_actions(preview.rows, existing)
    if not_yours:
        view = preview_view(
            preview.rows,
            actions,
            False,
            classes,
            {},
            not_yours,
            preview.file_name,
            preview.delimiter,
        )
        return _render(view, preview.class_ids)
    view = preview_view(
        preview.rows,
        actions,
        False,
        classes,
        enrollment_plan(preview.rows, classes),
        file_name=preview.file_name,
        delimiter=preview.delimiter,
    )
    return _render(view, preview.class_ids, preview_id=preview.id)


@bp.post("/import/<uuid:preview_id>")
def import_preview(preview_id: uuid.UUID) -> ResponseReturnValue:
    """Import a stored preview in one transaction: accounts, enrollments, and the
    record is deleted, then redirect to the result (POST/redirect/GET). The checks of
    the upload run again first, because the database may have changed since the
    preview (ticket 156)."""
    conn = get_conn()
    # Locked until the commit or rollback: a second click waits, then finds it gone.
    preview = _owned_preview(preview_id, for_update=True)
    if preview is None:
        # Already imported (a double click), expired, or not this teacher's: one
        # answer for all, so another teacher's record looks like a missing one.
        return _render(None, [], gone=True), 410
    classes = classes_still_allowed(preview.class_ids)
    if classes is None:
        conn.rollback()
        return _render(_refused("class_unavailable"), preview.class_ids)

    usernames = [r.username for r in preview.rows]
    # The same order as the upload: existing usernames first, then ownership.
    existing = find_existing_usernames(conn, usernames)
    not_yours = students_not_yours(usernames, classes)
    if not_yours:
        conn.rollback()
        view = preview_view(
            preview.rows,
            current_actions(preview.rows, existing),
            False,
            classes,
            {},
            not_yours,
            preview.file_name,
            preview.delimiter,
        )
        return _render(view, preview.class_ids)

    # A row planned as "exists" has no hash; if its student is gone, it cannot be
    # created. No page deletes students today, so this guards a manual deletion only.
    if any(
        r.password_hash is None and r.username not in existing for r in preview.rows
    ):
        conn.rollback()
        return _render(_refused("preview_stale"), preview.class_ids)

    # A row planned as "create" whose student appeared since the preview is now an
    # existing student: its hash is dropped and the account is left as it is (D31).
    actions = current_actions(preview.rows, existing)
    new_students = [
        NewStudent(r.username, r.name, r.password_hash)
        for r in preview.rows
        if actions[r.line] == "create" and r.password_hash is not None
    ]
    enrollments = enrollment_plan(preview.rows, classes)
    try:
        # Accounts, enrollments and the record's deletion are one transaction: any
        # error leaves all three as they were.
        insert_students(conn, new_students)
        added = enroll_students_by_username(conn, usernames, [c.id for c in classes])
        delete_preview(conn, preview.id)
        conn.commit()
    except psycopg.errors.UniqueViolation:
        # Another import created one of these usernames after we looked. Nothing
        # was written; the teacher can send the same file again.
        conn.rollback()
        return _render(_refused("import_conflict"), preview.class_ids)

    log_event(
        logger,
        "roster_imported",
        actor_id=current_staff().id,
        students_total=len(usernames),
        students_created=len(new_students),
        # What the INSERT reports, not the plan read before it: a parallel import of
        # the same file may have enrolled some of these first (ON CONFLICT DO NOTHING).
        enrollments_added=added,
    )
    planned = preview_view(preview.rows, actions, True, classes, enrollments)
    # Counts and class ids only: the URL must never carry a username or a name.
    values: dict[str, Any] = {
        "created": planned.created_count,
        "existing": planned.existing_count,
        "enrolled": planned.new_enrollments,
        "already": planned.existing_enrollments,
        "class": [c.id for c in classes],
        # Cleaned when it was uploaded; step 3 names the file as the board does.
        "file": preview.file_name,
    }
    target = url_for("roster.show_result", **values)
    return redirect(target, code=303)


def _count_arg(name: str) -> int:
    value = request.args.get(name, default=0, type=int)
    return max(0, value or 0)


@bp.get("/import/done")
def show_result() -> str:
    """The result of an import, rebuilt from the redirect's counts and class ids, so a
    reload shows it again and needs no record. Only the caller's own classes are
    named: an id that is not theirs is left out."""
    staff = current_staff()
    wanted = set(request.args.getlist("class", type=int))
    classes = [
        c for c in list_classes(get_conn(), staff.id, staff.is_admin) if c.id in wanted
    ]
    view = ImportView(
        committed=True,
        file_problems=[],
        rows=[],
        classes=classes,
        file_name=_upload_file_name(request.args.get("file")),
        summary=ImportSummary(
            created=_count_arg("created"),
            existing=_count_arg("existing"),
            new_enrollments=_count_arg("enrolled"),
            existing_enrollments=_count_arg("already"),
        ),
    )
    return _render(view, [c.id for c in classes])


@bp.get("/import")
def show_import_form() -> str:
    """Show the upload form. See the contract at the top of roster.html.

    `?class=<id>` preselects a class (the link from T-2). It is only a convenience: an
    id that is not a selectable class is ignored.
    """
    selectable = {c.id for c in selectable_classes()}
    wanted = request.args.getlist("class", type=int)
    return _render(None, [i for i in wanted if i in selectable])


@bp.get("/import/razred.csv")
def download_sample() -> Response:
    """A sample file with invented names, to fill in and send back (ticket 157)."""
    response = Response(SAMPLE_CSV.encode("utf-8-sig"), mimetype="text/csv")
    response.headers["Content-Disposition"] = 'attachment; filename="razred.csv"'
    return response


# The preview lists this many rows, errors first; the rest is one click away.
PREVIEW_ROWS_SHOWN = 6


def students_word(count: int) -> str:
    """The word after "Uvezi N": the accusative of "učenik" is "učenika" for every N
    in Serbian, so only English has a singular."""
    if is_english():
        return tr("učenik" if count == 1 else "učenika")
    return "učenika"


def _render(
    view: ImportView | None,
    selected_ids: list[int],
    preview_id: uuid.UUID | None = None,
    gone: bool = False,
) -> str:
    return render_template(
        "roster.html",
        result=view,
        preview_id=preview_id,
        gone=gone,
        max_rows=get_settings().roster.max_rows,
        choices=selectable_classes(),
        selected_ids=selected_ids,
        rows_shown=PREVIEW_ROWS_SHOWN,
        students_word=students_word,
    )


@bp.before_request
def teacher_only() -> ResponseReturnValue | None:
    return staff_guard()
