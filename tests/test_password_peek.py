"""FR-86: every password input has the show/hide button (ticket 078)."""

import re
from pathlib import Path

from flask.testing import FlaskClient

TEMPLATES = Path(__file__).parent.parent / "src" / "hintrun" / "templates"
PASSWORD_INPUT = re.compile(r'<input [^>]*?type="password"[^>]*?>', re.DOTALL)
WRAPPED = re.compile(
    r"\{% call peek\.field\(\) %\}\s*<input [^>]*?type=\"password\"[^>]*?>\s*\{% endcall %\}",
    re.DOTALL,
)


def test_every_password_input_is_wrapped_in_the_peek_macro() -> None:
    unwrapped = []
    for template in sorted(TEMPLATES.glob("*.html")):
        text = template.read_text()
        if len(PASSWORD_INPUT.findall(text)) != len(WRAPPED.findall(text)):
            unwrapped.append(template.name)
    assert unwrapped == [], f"password input without peek.field(): {unwrapped}"


def test_the_login_page_renders_the_toggle_after_the_password_field(
    anon_client: FlaskClient,
) -> None:
    html = anon_client.get("/login").get_data(as_text=True)
    assert html.count("data-peek") == 1
    assert 'aria-label="Prikaži lozinku"' in html
    assert 'aria-pressed="false"' in html
    assert "password.js" in html
