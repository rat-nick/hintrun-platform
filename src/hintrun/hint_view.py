"""Hint text for pages: backticked fragments become inline code (FR-62).

Hint text comes from the model, so everything is escaped first and only then are matched
backtick pairs turned into <code>. Backticks survive escaping unchanged, so the pattern
cannot match anything the escaping produced, and no input can add a tag of its own.
"""

from markupsafe import Markup, escape

# The leak check's pairing (FR-61), so the page shows as code what the check verified.
# One line only: a pair never spans a line break, so a stray backtick cannot swallow text.
from hintrun.leak_check import BACKTICK_PAIR


def hint_html(text: str) -> Markup:
    escaped = str(escape(text))
    return Markup(BACKTICK_PAIR.sub(r'<code class="hr-inline-code">\1</code>', escaped))  # noqa: S704 (escaped above; the pattern adds only <code>)
