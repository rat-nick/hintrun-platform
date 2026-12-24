"""Assignment descriptions as Markdown (FR-49).

The teacher writes the text, students and teachers read it as HTML. This module is the
only place where teacher text becomes Markup, so everything that keeps it safe lives here:
raw HTML is turned off in the parser (it is escaped, not removed), only http, https and
mailto links stay links, and no <img> is ever emitted: every image becomes the text
"[slika: alt]", so a page never makes a request outside the server.
"""

import re
from collections.abc import Sequence

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict
from markupsafe import Markup, escape

# markdown-it runs normalizeLink before this check, so spaces, tabs and control
# characters inside a scheme ("java\tscript:") arrive percent-encoded and cannot
# match: a plain anchored allow-list is enough.
_ALLOWED_LINK = re.compile(r"^(https?:|mailto:)", re.IGNORECASE)
# The page's own heading is h2 ("Zadatak"), so "#" in a description becomes h3.
_HEADING_SHIFT = 2
_BLOCKED = "blocked_link"


def _mark_blocked_links(state: StateCore) -> None:
    """Flag links whose target is not http, https or mailto, and their closing tokens.

    The parser would otherwise leave a rejected `[text](url)` as literal Markdown, and
    an image with a rejected URL as literal text. Doing it here keeps the link text and
    drops only the anchor, and lets images through the parser so they can become text.
    """
    for block in state.tokens:
        open_links: list[Token] = []
        for token in block.children or []:
            if token.type == "link_open":
                href = str(token.attrGet("href") or "")
                if not _ALLOWED_LINK.match(href):
                    token.meta[_BLOCKED] = True
                open_links.append(token)
            elif token.type == "link_close":
                opener = open_links.pop()
                if opener.meta.get(_BLOCKED):
                    token.meta[_BLOCKED] = True


def _link_open(
    self: RendererHTML,
    tokens: Sequence[Token],
    idx: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    token = tokens[idx]
    if token.meta.get(_BLOCKED):
        return ""
    # A new tab, so a student who clicks a link does not lose the code in the code box.
    token.attrSet("target", "_blank")
    token.attrSet("rel", "noopener noreferrer")
    return self.renderToken(tokens, idx, options, env)


def _link_close(
    self: RendererHTML,
    tokens: Sequence[Token],
    idx: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    if tokens[idx].meta.get(_BLOCKED):
        return ""
    return self.renderToken(tokens, idx, options, env)


def _image_as_text(
    self: RendererHTML,
    tokens: Sequence[Token],
    idx: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    alt = self.renderInlineAsText(tokens[idx].children or [], options, env).strip()
    return str(escape(f"[slika: {alt}]" if alt else "[slika]"))


def _shifted_heading(
    self: RendererHTML,
    tokens: Sequence[Token],
    idx: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    token = tokens[idx]
    token.tag = f"h{min(int(token.tag[1]) + _HEADING_SHIFT, 6)}"
    return self.renderToken(tokens, idx, options, env)


def _table_open(
    self: RendererHTML,
    tokens: Sequence[Token],
    idx: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    # A wide table scrolls inside this box; the table keeps its table layout.
    return '<div class="hr-md__scroll">' + self.renderToken(tokens, idx, options, env)


def _table_close(
    self: RendererHTML,
    tokens: Sequence[Token],
    idx: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    return self.renderToken(tokens, idx, options, env) + "</div>\n"


def _build() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": False})
    md.enable("table")
    # Accept every target in the parser; _mark_blocked_links decides afterwards.
    md.validateLink = lambda url: True  # type: ignore[method-assign]
    md.core.ruler.push("mark_blocked_links", _mark_blocked_links)
    md.add_render_rule("link_open", _link_open)
    md.add_render_rule("link_close", _link_close)
    md.add_render_rule("image", _image_as_text)
    md.add_render_rule("heading_open", _shifted_heading)
    md.add_render_rule("heading_close", _shifted_heading)
    md.add_render_rule("table_open", _table_open)
    md.add_render_rule("table_close", _table_close)
    return md


_MD = _build()


def render_description(text: str) -> Markup:
    """The description as safe HTML."""
    return Markup(_MD.render(text))  # noqa: S704 (html is off, links and images are restricted above)
