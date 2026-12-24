"""Assignment descriptions render as Markdown, safely (FR-49)."""

from html.parser import HTMLParser

import psycopg
import pytest
from flask.testing import FlaskClient
from staff_helpers import seed_assignment, teacher_id_of
from web_helpers import EMAIL, seed_class

from hintrun.description_view import render_description

FULL = """# Naslov

* prva
* druga

Koristi `input()` ovako:

```
a = int(input())
```

| ulaz | izlaz |
|------|-------|
| 1    | 2     |
"""

XSS_PAYLOADS = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    '<iframe src="https://evil.example"></iframe>',
    '<a href="javascript:alert(1)" onclick="x()">klik</a>',
    "<svg onload=alert(1)>",
    '<div style="x" onmouseover="alert(1)">a</div>',
    "`<script>`\n\n<b onclick=1>x</b>",
    "[x](<javascript:alert(1)>)\n\n<details open ontoggle=alert(1)>",
]
ALLOWED_TAGS = {"p", "br", "h3", "ul", "li", "code", "pre", "table", "a", "em"}


class _Elements(HTMLParser):
    """Collects every element and attribute the browser would see."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attributes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attributes.extend(name for name, _ in attrs)


def _elements(html: str) -> _Elements:
    parsed = _Elements()
    parsed.feed(html)
    return parsed


def test_headings_lists_code_and_tables_render() -> None:
    html = str(render_description(FULL))

    assert "<h3>Naslov</h3>" in html
    assert "<ul>" in html and "<li>prva</li>" in html
    assert "<code>input()</code>" in html
    assert "<pre><code>a = int(input())\n</code></pre>" in html
    assert '<div class="hr-md__scroll"><table>' in html
    assert "</table>\n</div>" in html
    assert "<th>ulaz</th>" in html and "<td>2</td>" in html


def test_single_line_breaks_are_kept() -> None:
    assert str(render_description("Saberi brojeve.\nDrugi red.")) == (
        "<p>Saberi brojeve.<br />\nDrugi red.</p>\n"
    )


@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_raw_html_is_text_never_an_element(payload: str) -> None:
    html = str(render_description(payload))

    found = _elements(html)
    assert set(found.tags) <= ALLOWED_TAGS, html
    assert found.attributes == [], html


def test_raw_html_is_visible_as_text() -> None:
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in str(
        render_description("<script>alert(1)</script>")
    )


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "data:text/html,<b>x</b>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "//evil.example/x",
        "/relative",
        "java%0ascript:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        " javascript:alert(1)",
    ],
)
def test_other_link_targets_are_not_links(url: str) -> None:
    html = str(render_description(f"[klik](<{url}>)"))

    assert "<a " not in html
    assert "href" not in html


@pytest.mark.parametrize(
    "url", ["http://a.example/x", "https://a.example/x", "mailto:a@a.example"]
)
def test_http_https_and_mailto_links_open_in_a_new_tab(url: str) -> None:
    html = str(render_description(f"[klik]({url})"))

    assert f'<a href="{url}" target="_blank" rel="noopener noreferrer">klik</a>' in html


def test_a_blocked_link_keeps_its_text() -> None:
    assert str(render_description("[klik **jako**](<javascript:alert(1)>)")) == (
        "<p>klik <strong>jako</strong></p>\n"
    )


@pytest.mark.parametrize(
    ("markdown", "shown"),
    [
        ("![mačka <b>](https://evil.example/x.png)", "[slika: mačka &lt;b&gt;]"),
        ("![](https://evil.example/x.png)", "[slika]"),
        ("![x](data:image/png;base64,AAAA)", "[slika: x]"),
        ("![x](javascript:alert(1))", "[slika: x]"),
        ("![](data:image/png;base64,AAAA)", "[slika]"),
    ],
)
def test_images_are_never_loaded_and_show_text(markdown: str, shown: str) -> None:
    html = str(render_description(markdown))

    assert _elements(html).tags == ["p"]
    assert shown in html
    assert "evil.example" not in html
    assert "![" not in html


@pytest.mark.parametrize(
    ("markdown", "tag"),
    [("# a", "h3"), ("## a", "h4"), ("#### a", "h6"), ("###### a", "h6")],
)
def test_headings_nest_under_the_page_heading(markdown: str, tag: str) -> None:
    assert str(render_description(markdown)) == f"<{tag}>a</{tag}>\n"


def _description_of(db: psycopg.Connection, assignment_id: int, text: str) -> None:
    db.execute(
        "UPDATE assignments SET description = %s WHERE id = %s", (text, assignment_id)
    )
    db.commit()


def test_teacher_assignment_page_shows_the_rendered_description(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="MD00000001")
    assignment_id = seed_assignment(db, class_id)
    _description_of(db, assignment_id, FULL + "\n<script>alert(1)</script>")

    page = logged_in_teacher.get(
        f"/teacher/assignment/{assignment_id}/tekst"
    ).data.decode()

    assert '<div class="hr-md"><h3>Naslov</h3>' in page
    assert "<table>" in page
    assert "<script>alert(1)" not in page


def test_assignment_form_says_markdown_is_supported(
    logged_in_teacher: FlaskClient, db: psycopg.Connection
) -> None:
    class_id = seed_class(db, teacher_id=teacher_id_of(db, EMAIL), code="MD00000002")

    page = logged_in_teacher.get(f"/teacher/class/{class_id}/assignments/new").data

    assert "Podržan je Markdown" in page.decode()
