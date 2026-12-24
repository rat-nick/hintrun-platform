"""NFR-15 and NFR-16: every page is audited at two sizes, in light and dark mode (ticket 056).

One URL per page of the app, in `PAGES` below, is opened as its role and fails on:
  - a link or button under 44x44 px (outside running text), or two that overlap (055's rule),
  - a page wider than the window (horizontal scroll),
  - an axe-core violation of WCAG 2.1 A or AA.
Each failure names the page, the size, the mode and the element.

Run it alone, in Chromium only (the measurements do not differ by browser):
    uv run pytest -m e2e tests/e2e/test_page_audit.py

Exceptions that are not fixed yet are in `page_audit_baseline.txt`, next to this file.
The list only shrinks: a failure that is not listed fails, and so does a listed one that
no longer happens.

Exempt from the size rule, because they are running text (the link keeps the size of
the words around it):
  - anything inside `.hr-md` (a Markdown description),
  - a link inside a `<p>` that has other words besides the link,
  - a link inside an `.hr-alert` or `.hr-field__help` that has other words besides it.
The text input `.hr-input` and `textarea` are not links or buttons and not measured.
A card link (`::after` stretched over its card) is measured as the card.

axe-core is vendored in tests/e2e/vendor/ for these tests only; the app never serves it.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from playwright.sync_api import Browser, Page, expect
from psycopg.types.json import Jsonb

from e2e.conftest import (
    SEEDED_CLASS_ID,
    TEACHER_EMAIL,
    TEACHER_PASSWORD,
    Student,
    browser_env,
    login,
)
from e2e.test_result_split import seed_result_page
from hintrun.drafts.stub import STUB_CASES_YAML, STUB_SOLUTION
from hintrun.passwords import hash_password

pytestmark = pytest.mark.e2e

MIN_SIZE = 44
VIEWPORTS = {
    "classroom": {"width": 1600, "height": 780},
    "phone": {"width": 360, "height": 740},
}
MODES = ("light", "dark")
AXE = Path(__file__).parent / "vendor" / "axe.min.js"
BASELINE = Path(__file__).parent / "page_audit_baseline.txt"
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21aa"]
ADMIN_EMAIL = "admin-audit@example.com"
ADMIN_PASSWORD = "admin-audit-lozinka"

MEASURE = """(min) => {
  const exempt = (el) => {
    if (el.closest('.hr-md')) return true;
    const host = el.closest('p, .hr-alert, .hr-field__help');
    if (!host) return false;
    const own = el.textContent.trim();
    const all = host.textContent.trim();
    return all.length > own.length;
  };
  const visible = (el) => {
    // checkVisibility also covers a closed <details> and display: none; a table head
    // that is clipped to 1px on phones (the rows carry the labels) is not visible.
    const head = el.closest('thead');
    if (head && head.getBoundingClientRect().width <= 1) return false;
    const r = el.getBoundingClientRect();
    return el.checkVisibility({visibilityProperty: true}) && r.width > 1 && r.height > 1;
  };
  const items = [];
  for (const el of document.querySelectorAll('a[href], button, summary, input[type=submit]')) {
    if (!visible(el) || el.closest('[hidden]') || exempt(el)) continue;
    // A tooltip (data-tip) is an ::after too, but it is not a stretched link.
    const stretched = !el.hasAttribute('data-tip') && getComputedStyle(el, '::after').position === 'absolute';
    let area = el;
    if (stretched) {
      area = el.parentElement;
      while (area && getComputedStyle(area).position === 'static') area = area.parentElement;
    }
    const r = area.getBoundingClientRect();
    const label = (el.textContent.trim() || el.getAttribute('aria-label') || el.className).slice(0, 30);
    items.push({label, stretched, el, w: r.width, h: r.height,
      l: r.left, t: r.top, r: r.right, b: r.bottom});
  }
  const out = [];
  for (const it of items) {
    if (it.w < min - 0.5 || it.h < min - 0.5)
      out.push(`${it.label}: ${Math.round(it.w)}x${Math.round(it.h)}`);
  }
  for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
    const a = items[i], b = items[j];
    if (a.stretched || b.stretched) continue;
    const w = Math.min(a.r, b.r) - Math.max(a.l, b.l);
    const h = Math.min(a.b, b.b) - Math.max(a.t, b.t);
    if (w > 1 && h > 1) out.push(`overlap: ${a.label} / ${b.label}`);
  }
  return out;
}"""

AXE_RUN = """async (tags) => {
  const result = await axe.run(document, {runOnly: {type: 'tag', values: tags}});
  return result.violations.flatMap((v) => v.nodes.map((n) => ({
    rule: v.id, target: n.target.join(' '), summary: (n.failureSummary || '').split('\\n').slice(0, 2).join(' ').trim(),
  })));
}"""

OVERFLOW = (
    "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
)


@dataclass(frozen=True)
class Ids:
    assignment: int
    submission: int
    waiting: int  # a queued attempt: the page with "Osveži sada"
    hint: int
    student: int
    teacher: int
    draft: int  # a done draft of the seeded teacher


def click_target_offenders(page: Page) -> list[str]:
    """Every link or button on the loaded page that is under 44x44 px, or overlaps another."""
    offenders: list[str] = page.evaluate(MEASURE, MIN_SIZE)
    return offenders


def axe_violations(page: Page) -> list[dict[str, str]]:
    page.add_script_tag(path=str(AXE))
    violations: list[dict[str, str]] = page.evaluate(AXE_RUN, AXE_TAGS)
    return violations


def student_pages(ids: Ids) -> list[str]:
    return [
        "/dashboard",
        f"/class/{SEEDED_CLASS_ID}",
        f"/assignment/{ids.assignment}",
        f"/assignment/{ids.assignment}/attempts",
        f"/results/{ids.submission}",
        f"/results/{ids.waiting}",
        "/password",
    ]


def teacher_pages(ids: Ids) -> list[str]:
    return [
        "/teacher/",
        f"/teacher/class/{SEEDED_CLASS_ID}",
        f"/teacher/class/{SEEDED_CLASS_ID}/predaje",
        f"/teacher/class/{SEEDED_CLASS_ID}/zadaci",
        f"/teacher/class/{SEEDED_CLASS_ID}/ucenici",
        f"/teacher/class/{SEEDED_CLASS_ID}/podesavanja",
        f"/teacher/assignment/{ids.assignment}",
        f"/teacher/assignment/{ids.assignment}/submissions",
        f"/teacher/assignment/{ids.assignment}/hints",
        f"/teacher/assignment/{ids.assignment}/tekst",
        f"/teacher/submission/{ids.submission}",
        f"/teacher/submission/{ids.waiting}",
        f"/teacher/hint/{ids.hint}/better",
        f"/teacher/class/{SEEDED_CLASS_ID}/assignments/new",
        f"/teacher/class/{SEEDED_CLASS_ID}/drafts/new",
        f"/teacher/draft/{ids.draft}?kurs={SEEDED_CLASS_ID}",
        f"/teacher/assignment/{ids.assignment}/edit/tekst",
        f"/teacher/assignment/{ids.assignment}/edit/resenje",
        f"/teacher/assignment/{ids.assignment}/edit/podesavanja",
        f"/teacher/assignment/{ids.assignment}/copy",
        f"/teacher/class/{SEEDED_CLASS_ID}/student/{ids.student}/password",
        "/roster/import",
    ]


def admin_pages(ids: Ids) -> list[str]:
    return [
        "/admin/",
        "/admin/statistika",
        "/admin/nalozi",
        f"/admin/teacher/{ids.teacher}/password",
        "/admin/waitlist",
    ]


# The one list of pages: (role, who logs in, path builder). "anonymous" opens before login.
PAGES: list[tuple[str, Callable[[Ids], list[str]]]] = [
    ("anonymous", lambda ids: ["/", "/login", "/privatnost"]),
    ("student", student_pages),
    ("teacher", teacher_pages),
    ("admin", admin_pages),
]


def seed_done_draft(e2e_db: str, teacher_id: int) -> int:
    """A finished draft with its steps, for the draft page (FR-90, ticket 099)."""
    with psycopg.connect(e2e_db) as conn:
        draft = conn.execute(
            "INSERT INTO assignment_drafts (teacher_id, topic, language, ui_language, "
            "status, outcome, verified, total_cost, story, forbidden) "
            "VALUES (%s, 'Zbir dva broja', 'python', 'sr', 'done', %s, TRUE, 0.0012, "
            "TRUE, %s) RETURNING id",
            (
                teacher_id,
                Jsonb({"draft": STUB_DRAFT, "note": "Proverite ograničenja."}),
                # FR-98: the banned names' tags are audited too.
                ["sorted", "itertools"],
            ),
        ).fetchone()
        assert draft is not None
        conn.execute(
            "INSERT INTO draft_steps (draft_id, step_no, kind, name, started_at, "
            "duration_ms, summary) VALUES (%s, 1, 'tool', 'run_cases', NOW(), 900, "
            "'3 od 3 testa prolazi')",
            (draft[0],),
        )
        conn.commit()
        return int(draft[0])


def seed_ids(e2e_db: str, student: Student) -> Ids:
    submission = seed_result_page(e2e_db, student)
    waiting = seed_result_page(e2e_db, student, status="queued")
    with psycopg.connect(e2e_db) as conn:
        row = conn.execute(
            "SELECT assignment_id, student_id FROM submissions WHERE id = %s",
            (submission,),
        ).fetchone()
        hint = conn.execute(
            "SELECT id FROM hints WHERE submission_id = %s", (submission,)
        ).fetchone()
        teacher = conn.execute(
            "SELECT id FROM teachers WHERE email = %s", (TEACHER_EMAIL,)
        ).fetchone()
    assert row is not None and hint is not None and teacher is not None
    draft = seed_done_draft(e2e_db, teacher[0])
    return Ids(
        int(row[0]), submission, waiting, int(hint[0]), int(row[1]), teacher[0], draft
    )


@pytest.fixture
def audit_admin(e2e_db: str) -> None:
    """An admin account of its own, so no other browser test shares the seeded teacher's flag."""
    with psycopg.connect(e2e_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO teachers (email, name, password_hash, is_admin) "
            "SELECT %s, 'Admin Audit', %s, TRUE "
            "WHERE NOT EXISTS (SELECT 1 FROM teachers WHERE email = %s)",
            (ADMIN_EMAIL, hash_password(ADMIN_PASSWORD), ADMIN_EMAIL),
        )


@pytest.fixture
def chromium_browser(playwright) -> Iterator[Browser]:  # type: ignore[no-untyped-def]
    launched = playwright.chromium.launch(env=browser_env())
    try:
        yield launched
    finally:
        launched.close()


def credentials(role: str, student: Student) -> tuple[str, str] | None:
    return {
        "anonymous": None,
        "student": (student.username, student.password),
        "teacher": (TEACHER_EMAIL, TEACHER_PASSWORD),
        "admin": (ADMIN_EMAIL, ADMIN_PASSWORD),
    }[role]


def audit_page(page: Page, where: str) -> list[str]:
    """All findings on the loaded page, each as `where | kind | element`."""
    found = [f"{where} | size | {o}" for o in click_target_offenders(page)]
    overflow = page.evaluate(OVERFLOW)
    if overflow > 0:
        found.append(f"{where} | wider than the window | {overflow} px")
    for v in axe_violations(page):
        found.append(f"{where} | axe {v['rule']} | {v['target']}: {v['summary']}")
    return found


def finding_key(finding: str) -> str:
    """The finding without the numbers that change between runs (ids)."""
    return re.sub(r"(?<=/)\d+", "N", finding)


def baseline_entries() -> Counter[str]:
    lines = BASELINE.read_text().splitlines() if BASELINE.exists() else []
    return Counter(line for line in lines if line.strip() and not line.startswith("#"))


# Findings of the four runs, compared with the baseline once the last one is done.
collected: Counter[str] = Counter()
runs_done: list[str] = []
RUNS = [(v, m) for v in VIEWPORTS for m in MODES]


@pytest.mark.parametrize(("viewport", "mode"), RUNS)
def test_every_page_passes_the_audit(
    chromium_browser: Browser,
    base_url: str,
    student: Student,
    e2e_db: str,
    audit_admin: None,
    viewport: str,
    mode: str,
) -> None:
    ids = seed_ids(e2e_db, student)
    findings: list[str] = []
    for role, build in PAGES:
        context = chromium_browser.new_context(
            viewport=VIEWPORTS[viewport],  # type: ignore[arg-type]
            color_scheme=mode,  # type: ignore[arg-type]
        )
        page = context.new_page()
        account = credentials(role, student)
        if account:
            login(page, base_url, *account)
        for path in build(ids):
            page.goto(f"{base_url}{path}")
            findings += audit_page(page, f"{role} {path} | {viewport} | {mode}")
        context.close()
    keys = Counter(finding_key(f) for f in findings)
    new = keys - baseline_entries()
    assert not new, "Page audit failures:\n" + "\n".join(sorted(new.elements()))
    collected.update(keys)
    runs_done.append(f"{viewport} {mode}")
    if len(runs_done) == len(RUNS):
        # The last of the four runs: a listed exception that no run found is fixed.
        gone = baseline_entries() - collected
        assert not gone, (
            "Fixed audit exceptions are still listed in "
            "tests/e2e/page_audit_baseline.txt:\n" + "\n".join(sorted(gone.elements()))
        )


def test_axe_finds_a_missing_label(chromium_browser: Browser) -> None:
    """The audit's own check: a page with an unlabelled input is reported."""
    page = chromium_browser.new_page()
    page.set_content(
        '<html lang="sr"><title>t</title><main><input type="text"></main></html>'
    )
    rules = {v["rule"] for v in axe_violations(page)}
    assert "label" in rules


def test_a_small_button_is_reported(chromium_browser: Browser) -> None:
    page = chromium_browser.new_page()
    page.set_content('<button style="height: 24px">Ok</button>')
    assert any("Ok" in o for o in click_target_offenders(page))


def test_wide_page_is_reported(chromium_browser: Browser) -> None:
    page = chromium_browser.new_page(viewport={"width": 360, "height": 740})
    page.set_content('<div style="width: 900px">wide</div>')
    assert page.evaluate(OVERFLOW) > 0
    expect(page.locator("div")).to_be_visible()


STUB_DRAFT = {
    "title": "Zbir dva broja",
    "description_md": "Učitaj dva cela broja i ispiši zbir.",
    "cases_yaml": STUB_CASES_YAML,
    "reference_solution": STUB_SOLUTION,
    "time_limit_ms": 1000,
    "memory_limit_mb": 64,
}
