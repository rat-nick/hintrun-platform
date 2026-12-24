"""Server-side syntax highlighting for read-only code (FR-35).

Used by the student result page (S-6) and reused by the teacher submission page (T-5b).
"""

from markupsafe import Markup
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexer import Lexer
from pygments.lexers import (
    CLexer,
    CppLexer,
    NasmLexer,
    PythonLexer,
    SqlLexer,
    TextLexer,
)

_OPEN = "<code>"
_CLOSE = "</code>"
# NASM's tokens get their own class names (asm-nf, asm-nb, ...), coloured for assembly
# in style.css, so Python's colours stay exactly as they were. The editor uses the same.
# C and C++ share one token set (prefix c-, ticket 069).
_CLASS_PREFIX = {"nasm": "asm-", "sql": "sql-", "c": "c-", "cpp": "c-"}


def _lexer(mode: str) -> Lexer:
    # Plain text for a language without highlighting here, as in the editor (FR-33):
    # another language's colours on this code would mislead more than help.
    lexer_class: type[Lexer] = TextLexer
    if mode == "python":
        lexer_class = PythonLexer
    elif mode == "nasm":
        lexer_class = NasmLexer
    elif mode == "sql":
        lexer_class = SqlLexer
    elif mode == "c":
        lexer_class = CLexer
    elif mode == "cpp":
        lexer_class = CppLexer
    # ensurenl=False for SQL: the copy button copies this block's text, which must be
    # the stored SQL exactly, without a newline added at the end.
    lexer: Lexer = lexer_class(stripnl=False, ensurenl=mode != "sql")
    return lexer


def code_html(source: str, mode: str = "python", line_ids: bool = True) -> Markup:
    """The inner <code>...</code> of a CodeView block: one <span id="L-n"> per line.
    `mode` is the language profile's `highlight`: "python", "nasm", "c", "cpp", "sql" (the
    database of a web assignment, ticket 062), or anything else for plain text.
    `line_ids=False` leaves out the L-n ids, for a second block on a page that already
    has a code view (ids must be unique).

    stripnl=False because Pygments drops leading empty lines by default, which would
    move every line number away from the one in the error message. Pygments escapes
    the code text itself, so marking the result safe does not let student code inject
    markup. The caller wraps it in <pre class="hr-code">.
    """
    html = highlight(
        source,
        _lexer(mode),
        HtmlFormatter(
            linespans="L" if line_ids else "",
            wrapcode=True,
            classprefix=_CLASS_PREFIX.get(mode, ""),
        ),
    )
    inner = html[html.index(_OPEN) : html.rindex(_CLOSE) + len(_CLOSE)]
    return Markup(inner)  # noqa: S704 (escaped by Pygments)
