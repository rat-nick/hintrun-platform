"""Ticket 011: every page type renders with the one stylesheet, and no template points
at a file or class that does not exist."""

import re
from html.parser import HTMLParser
from pathlib import Path

import psycopg
import pytest
from flask import Flask
from flask.testing import FlaskClient
from staff_helpers import (
    enroll,
    make_admin,
    seed_assignment,
    seed_submission,
    teacher_id_of,
)
from web_helpers import EMAIL, USERNAME, log_in, seed_class, seed_student, seed_teacher

from hintrun.test_case_form import CaseRow, to_test_file

SRC = Path(__file__).parent.parent / "src" / "hintrun"
TEMPLATES = SRC / "templates"
STATIC = SRC / "static"


class PageFacts(HTMLParser):
    """Collects what the checks need from one page."""

    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self._in_title = False
        self.static_urls: list[str] = []
        self.stylesheets: list[str] = []
        self.label_targets: set[str] = set()
        self._label_depth = 0
        self.controls: list[dict[str, str | None]] = []
        self.icons_without_aria_hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        if tag == "label":
            self._label_depth += 1
            if a.get("for"):
                self.label_targets.add(a["for"] or "")
        for key in ("href", "src"):
            value = a.get(key) or ""
            if value.startswith("/static/"):
                self.static_urls.append(value)
        if tag == "link" and a.get("rel") == "stylesheet":
            self.stylesheets.append(a.get("href") or "")
        if tag in ("input", "textarea", "select") and a.get("type") not in (
            "hidden",
            "submit",
            "button",
        ):
            control = dict(a)
            control["inside_label"] = "yes" if self._label_depth else None
            self.controls.append(control)
        is_icon = tag == "span" and "hr-icon" in (a.get("class") or "").split()
        if is_icon and a.get("aria-hidden") != "true":
            self.icons_without_aria_hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag == "label":
            self._label_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


def check_page(client: FlaskClient, url: str) -> None:
    # Moji predmeti with one predmet goes to its page (FR-108).
    response = client.get(url, follow_redirects=True)
    assert response.status_code == 200, url
    facts = PageFacts()
    facts.feed(response.data.decode())

    assert "/static/style.css" in [h.split("?")[0] for h in facts.stylesheets], url
    for static_url in facts.static_urls:
        path = STATIC / static_url.removeprefix("/static/").split("?")[0]
        assert path.is_file(), f"{url} references missing {static_url}"
    assert facts.title.strip().endswith("hintrun"), url
    assert facts.icons_without_aria_hidden == 0, f"{url}: icon without aria-hidden"
    for control in facts.controls:
        labelled = control["inside_label"] or control.get("id") in facts.label_targets
        assert labelled, f"{url}: control without a label: {control}"


@pytest.fixture
def world(db: psycopg.Connection) -> dict[str, int]:
    teacher_id = seed_teacher(db)
    make_admin(db, teacher_id)
    class_id = seed_class(db, teacher_id=teacher_id)
    student_id = seed_student(db)
    enroll(db, student_id, class_id)
    assignment_id = seed_assignment(db, class_id)
    submission_id = seed_submission(
        db, assignment_id, student_id, {"visible one": "failed"}
    )
    return {
        "teacher": teacher_id,
        "class": class_id,
        "student": student_id,
        "assignment": assignment_id,
        "submission": submission_id,
    }


def test_student_pages_render(app: Flask, world: dict[str, int]) -> None:
    client = app.test_client()
    log_in(client, USERNAME)
    for url in (
        "/dashboard",
        f"/class/{world['class']}",
        f"/assignment/{world['assignment']}",
        f"/assignment/{world['assignment']}/attempts",
        f"/results/{world['submission']}",
        "/password",
    ):
        check_page(client, url)


def test_teacher_pages_render(
    app: Flask, db: psycopg.Connection, world: dict[str, int]
) -> None:
    hint = db.execute(
        "INSERT INTO hints (submission_id, text, target_test, prompt_version, model, "
        "leak_check_passed, attempts) VALUES (%s, 'Pogledaj petlju.', 'visible one', "
        "'v2', 'm', TRUE, 1) RETURNING id",
        (world["submission"],),
    ).fetchone()
    assert hint is not None
    db.execute(
        "INSERT INTO teacher_hints (hint_id, teacher_id, text) VALUES (%s, %s, 'Bolje.')",
        (hint[0], world["teacher"]),
    )
    db.commit()
    client = app.test_client()
    log_in(client, EMAIL)
    for url in (
        f"/teacher/assignment/{world['assignment']}/hints",
        f"/teacher/hint/{hint[0]}/better",
        "/teacher/",
        f"/teacher/class/{world['class']}",
        f"/teacher/class/{world['class']}/assignments/new",
        f"/teacher/assignment/{world['assignment']}/edit/tekst",
        f"/teacher/assignment/{world['assignment']}/edit/resenje",
        f"/teacher/assignment/{world['assignment']}/edit/podesavanja",
        f"/teacher/assignment/{world['assignment']}",
        f"/teacher/submission/{world['submission']}",
        f"/teacher/class/{world['class']}/student/{world['student']}/password",
        "/roster/import",
    ):
        check_page(client, url)


def test_admin_pages_render(
    app: Flask, db: psycopg.Connection, world: dict[str, int]
) -> None:
    client = app.test_client()
    log_in(client, EMAIL)
    teacher_id = teacher_id_of(db, EMAIL)
    for url in ("/admin/", f"/admin/teacher/{teacher_id}/password", "/teacher/"):
        check_page(client, url)


def test_login_page_renders(anon_client: FlaskClient) -> None:
    check_page(anon_client, "/login")


def test_templates_only_name_static_files_that_exist() -> None:
    pattern = re.compile(r"""url_for\(\s*['"]static['"]\s*,\s*filename=['"]([^'"]+)""")
    for template in TEMPLATES.glob("*.html"):
        for filename in pattern.findall(template.read_text()):
            assert (STATIC / filename).is_file(), f"{template.name}: {filename}"


def test_every_literal_class_in_a_template_has_a_css_rule() -> None:
    css = (STATIC / "style.css").read_text()
    class_attr = re.compile(r'class="([^"]*)"')
    token = re.compile(r"^(hr-|i-|is-|t-)[a-z0-9_-]*[a-z0-9]$")
    missing: set[str] = set()
    for template in TEMPLATES.glob("*.html"):
        for value in class_attr.findall(template.read_text()):
            # Words inside {{ }} and {% %} are template logic, not class names.
            literal = re.sub(r"\{[{%].*?[}%]\}", " ", value)
            for name in literal.split():
                if token.match(name) and f".{name}" not in css:
                    missing.add(f"{template.name}: {name}")
    assert not missing, sorted(missing)


def test_every_icon_rule_is_used_by_some_template() -> None:
    css = (STATIC / "style.css").read_text()
    defined = set(re.findall(r"^\.(i-[a-z0-9-]+)\{", css, re.MULTILINE))
    used = {
        name
        for template in TEMPLATES.glob("*.html")
        for name in re.findall(r"\b(i-[a-z0-9-]+)", template.read_text())
    }
    assert defined - used == set()
    assert used - defined == set()


def test_stylesheet_has_no_legacy_section() -> None:
    css = (STATIC / "style.css").read_text()
    assert "legacy" not in css.lower()


def test_code_boxes_load_the_editor_and_keep_the_textarea_as_the_form_field(
    app: Flask, world: dict[str, int]
) -> None:
    # FR-33: progressive enhancement. The script is only an add-on; the
    # textarea must stay the field that is submitted.
    student = app.test_client()
    log_in(student, USERNAME)
    teacher = app.test_client()
    log_in(teacher, EMAIL)
    pages = [
        (student, f"/assignment/{world['assignment']}", 'name="code"'),
        (
            teacher,
            f"/teacher/assignment/{world['assignment']}/edit/resenje",
            'name="reference_solution"',
        ),
    ]
    for client, url, field in pages:
        page = client.get(url).data.decode()
        assert "/static/vendor/student-editor.min.js" in page, url
        assert "editor.js" not in page.replace("student-editor.min.js", ""), url
        assert 'class="hr-editor__input"' in page, url
        assert field in page, url
        assert "data-max=" in page, url
        assert "data-count" in page, url


def test_editor_script_has_no_network_storage_or_eval() -> None:
    source = (
        SRC.parent.parent / "scripts" / "editor-bundle" / "src" / "main.js"
    ).read_text()
    forbidden = [
        "fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon", "import(",
        "eval(", "new Function", "localStorage", "sessionStorage",
        "document.cookie", "createElement(\"script\")", "createElement(\"img\")",
        "createElement(\"link\")", "setTimeout(\"", "document.addEventListener(\"keydown",
        "window.addEventListener(\"keydown",
    ]  # fmt: skip
    for needle in forbidden:
        assert needle not in source, needle


def test_draft_script_has_no_storage_or_eval() -> None:
    """FR-110: draft.js sends the code only to the save route the page names
    (data-draft-url), and keeps nothing in the browser (shared school PCs)."""
    source = (STATIC / "draft.js").read_text()
    for needle in [
        "XMLHttpRequest", "WebSocket", "import(", "eval(", "new Function",
        "localStorage", "sessionStorage", "indexedDB", "document.cookie",
        "createElement",
    ]:  # fmt: skip
        assert needle not in source, needle
    # The timed save and the keepalive one at unload; the beacon at pagehide.
    assert source.count("fetch(s.url") == 2
    assert source.count("sendBeacon(s.url") == 1
    assert source.count("fetch(") == 2


def test_teacher_editor_uses_the_formal_exit_text() -> None:
    from pathlib import Path

    template = Path("src/hintrun/templates/assignment_form.html").read_text()
    assert "_('Pritisnite Tab da izađete iz editora.')" in template


INPUT_HEAD = re.compile(
    r'<span class="hr-io__label">Ulaz</span>(.*?)</div>\s*(<pre|<p class="hr-io__empty")',
    re.DOTALL,
)
OUTPUT_HEAD = re.compile(
    r'<span class="hr-io__label">(?:Očekivani izlaz|Izlaz programa)</span>(.*?)</div>',
    re.DOTALL,
)


def test_every_read_only_test_input_has_a_copy_button_wired_to_its_own_block(
    app: Flask, world: dict[str, int]
) -> None:
    # FR-69: the button sits in the head of the block whose <pre> it copies, only on
    # inputs, and CSS hides it until copy.js finds a clipboard.
    student = app.test_client()
    log_in(student, USERNAME)
    teacher = app.test_client()
    log_in(teacher, EMAIL)
    pages = [
        (student, f"/assignment/{world['assignment']}"),
        (student, f"/results/{world['submission']}"),
        (teacher, f"/teacher/submission/{world['submission']}"),
        (teacher, f"/teacher/assignment/{world['assignment']}/edit/resenje"),
    ]
    for client, url in pages:
        page = client.get(url).data.decode()
        heads = INPUT_HEAD.findall(page)
        assert heads, url
        for head, following in heads:
            assert "data-copy" in head and following == "<pre", url
        assert "/static/copy.js" in page, url
        assert not any("data-copy" in head for head in OUTPUT_HEAD.findall(page)), url
    css = (STATIC / "style.css").read_text()
    assert ".hr-copy { display: none; }" in css


def test_no_copy_button_where_there_is_no_input(
    app: Flask, db: psycopg.Connection, world: dict[str, int]
) -> None:
    # FR-69: an empty input shows its message instead of a box, and hidden tests show
    # no input at all (D39).
    test_file = to_test_file(
        [
            CaseRow("visible one", False, "", "1"),
            CaseRow("SECRET_HIDDEN_CASE", True, "secret", "2"),
        ]
    )
    assignment_id = seed_assignment(db, world["class"], test_file)
    submission_id = seed_submission(
        db, assignment_id, world["student"], {"visible one": "failed"}
    )
    student = app.test_client()
    log_in(student, USERNAME)
    teacher = app.test_client()
    log_in(teacher, EMAIL)
    for client, url in (
        (student, f"/assignment/{assignment_id}"),
        (student, f"/results/{submission_id}"),
        (teacher, f"/teacher/submission/{submission_id}"),
        (teacher, f"/teacher/assignment/{assignment_id}/edit/resenje"),
    ):
        page = client.get(url).data.decode()
        # The teacher's preview shows every case, hidden ones too: only that button.
        expected = 1 if url.endswith("/edit/resenje") else 0
        assert page.count("data-copy>") == expected, url
        assert "hr-io__empty" in page, url
