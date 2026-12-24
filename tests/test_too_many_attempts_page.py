"""The page nginx serves for a 429 (FR-124): static, in both languages, links back to /login."""

from pathlib import Path

PAGE = (
    Path(__file__).resolve().parent.parent / "src/hintrun/static/too-many-attempts.html"
)


def test_the_refusal_page_has_both_sentences_and_a_link_back() -> None:
    html = PAGE.read_text(encoding="utf-8")
    assert "Previše pokušaja. Sačekajte minut i pokušajte ponovo." in html
    assert "Too many attempts. Wait a minute and try again." in html
    assert 'href="/login"' in html
    assert "/static/style.css" in html
