"""FR-49: a description written in Markdown is shown formatted to students and teachers,
and a wide code block or table scrolls inside its box instead of widening the page."""

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect

from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    Student,
    login,
)

pytestmark = pytest.mark.e2e

TITLE = "Markdown zadatak"
WIDE = "x" * 300
DESCRIPTION = f"""# Zadatak sa naslovom

* prva stavka
* druga stavka

Pozovi `input()` i ispiši rezultat.

```
{WIDE}
```

| ulaz | izlaz | {WIDE} |
|------|-------|--------|
| 1    | 2     | 3      |

<script>document.title = "hacked"</script>
![slika](https://evil.example/x.png)

[docs](https://a.example/x)
"""


@pytest.fixture
def assignment_id(e2e_db: str) -> int:
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "INSERT INTO assignments (class_id, title, description, test_file, "
            "time_limit_ms, memory_limit_mb, open) "
            "SELECT class_id, %s, %s, test_file, time_limit_ms, memory_limit_mb, TRUE "
            "FROM assignments WHERE class_id = %s ORDER BY id LIMIT 1 RETURNING id",
            (TITLE, DESCRIPTION, SEEDED_CLASS_ID),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _check_description(page: Page) -> None:
    description = page.locator(".hr-md")
    expect(description.locator("h3")).to_have_text("Zadatak sa naslovom")
    expect(description.locator("li")).to_have_count(2)
    expect(description.locator("p code")).to_have_text("input()")
    expect(description.locator("pre code")).to_have_text(WIDE)
    expect(description.locator("table th")).to_have_count(3)
    expect(description.locator("a")).to_have_count(1)
    # Raw HTML is text, the image is its alt text, and nothing ran.
    expect(description).to_contain_text("<script>")
    expect(description.locator("img, script")).to_have_count(0)
    expect(description).to_contain_text("[slika: slika]")
    assert page.title() != "hacked"
    # A wide block scrolls in its own box: the page itself does not scroll sideways.
    assert description.locator("pre").evaluate("e => e.scrollWidth > e.clientWidth")
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.parametrize("width", [1100, 360])
def test_the_student_sees_the_description_formatted(
    browser: Browser, base_url: str, student: Student, assignment_id: int, width: int
) -> None:
    page = browser.new_page(viewport={"width": width, "height": 800})
    login(page, base_url, student.username, student.password)

    page.goto(f"{base_url}/assignment/{assignment_id}")

    _check_description(page)


@pytest.mark.parametrize("width", [1100, 360])
def test_the_teacher_sees_the_same_description(
    browser: Browser, base_url: str, assignment_id: int, width: int
) -> None:
    page = browser.new_page(viewport={"width": width, "height": 800})
    login(page, base_url, TEACHER_EMAIL, TEACHER_PASSWORD)

    page.goto(f"{base_url}/teacher/assignment/{assignment_id}/tekst")

    _check_description(page)
