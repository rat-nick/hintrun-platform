"""Text that Python builds for a page, in the page language (FR-85, D64).

Templates call `_()`; code that builds words itself (web case labels, how many lines,
a time) calls `tr()` here. Serbian is the message id, English comes from the same
catalog the templates use.
"""

from functools import cache

from hintrun.i18n import read_catalog, requested_language


@cache
def _catalog() -> dict[str, list[str]]:
    return read_catalog()


def is_english() -> bool:
    return requested_language() == "en"


def tr(message: str, **values: object) -> str:
    """`message` in the page language; `%(name)s` placeholders are filled from values."""
    if is_english():
        forms = _catalog().get(message)
        if forms:
            message = forms[0]
    return message % values if values else message
