"""NFR-16: spacing and colours come only from the design tokens (ticket 056).

Today's exceptions are in tests/design_rules_baseline.txt. The list only shrinks: a new
exception fails, and so does a listed one that is gone (remove its line, or run
`uv run python tests/design_rules.py`).
"""

from collections import Counter

from design_rules import (
    BASELINE,
    css_exceptions,
    current_exceptions,
    exception_places,
    style_attribute_exceptions,
)


def rules_of(css: str) -> list[tuple[int, str]]:
    return [(line, declaration) for line, declaration, _ in css_exceptions(css)]


def test_raw_pixel_spacing_in_css_is_reported_with_its_line() -> None:
    css = ".a { margin: 0 auto; }\n.b {\n  padding: 4px var(--space-2);\n}\n"
    assert rules_of(css) == [(3, "padding: 4px var(--space-2)")]


def test_token_zero_auto_and_calc_of_tokens_are_allowed() -> None:
    css = (
        ".a { padding: var(--space-3) 0; margin: 0 auto; gap: var(--space-2);"
        " margin-left: calc(-1 * var(--space-3)) !important; }"
    )
    assert rules_of(css) == []


def test_longhands_and_gap_variants_are_checked() -> None:
    css = ".a { padding-inline-start: 3px; row-gap: 5px; margin-block: 1em }"
    assert len(rules_of(css)) == 3


def test_colour_literals_fail_outside_token_definitions() -> None:
    css = (
        ":root { --primary: #2346b8; --shadow: 0 1px rgba(0, 0, 0, 0.1); }\n"
        ".a { color: #fff; }\n"
        ".b { background: red; }\n"
        ".c { border: 1px solid hsl(10 10% 10%); }\n"
        ".d { color: var(--ink); background: transparent; }\n"
    )
    assert [line for line, _ in rules_of(css)] == [2, 3, 4]


def test_a_rule_that_only_names_a_colour_in_a_selector_is_not_a_colour() -> None:
    css = '[data-theme="light"] .red { color: var(--ink); }\na:hover { margin: 0 }'
    assert rules_of(css) == []


def test_the_failure_names_the_rule() -> None:
    ((_, _, rule),) = css_exceptions(".a { padding: 4px }")
    assert "var(--space-*)" in rule


def test_style_attribute_with_spacing_or_colour_is_reported() -> None:
    html = '<p>\n<div style="margin-top: 8px">x</div>\n<i style="color: var(--pass)">'
    found = style_attribute_exceptions(html)
    assert [(line, text) for line, text, _ in found] == [
        (2, "margin-top: 8px"),
        (3, "color: var(--pass)"),
    ]


def test_style_attribute_that_only_passes_a_custom_property_is_allowed() -> None:
    assert style_attribute_exceptions('<span style="--v: 40%"></span>') == []
    assert style_attribute_exceptions('<span style="--v: {{ pct }}%"></span>') == []
    assert style_attribute_exceptions('<span style="max-width: 68ch"></span>') == []


def baseline_entries() -> Counter[str]:
    lines = BASELINE.read_text().splitlines()
    return Counter(line for line in lines if line.strip())


def test_nothing_breaks_the_rules_beyond_the_baseline() -> None:
    new = current_exceptions() - baseline_entries()
    assert not new, (
        "New spacing or colour outside the design tokens (use var(--space-*) and the "
        "colour tokens; do not add to tests/design_rules_baseline.txt):\n"
        + "\n".join(
            f"{place}  [{key.split(chr(9))[2]}]"
            for key in sorted(new)
            for place in exception_places()[key]
        )
    )


def test_every_baseline_exception_still_exists() -> None:
    gone = baseline_entries() - current_exceptions()
    assert not gone, (
        "Fixed exceptions are still listed; remove them from "
        "tests/design_rules_baseline.txt (or run `uv run python tests/design_rules.py`):\n"
        + "\n".join(sorted(gone.elements()))
    )


def test_line_is_right_after_trailing_space_and_other_colour_properties_count() -> None:
    css = ".a { margin: 0; } \n\n  .b {\n  caret-color: #123456;\n}\n"
    assert rules_of(css) == [(4, "caret-color: #123456")]


def test_single_quoted_style_attribute_is_checked() -> None:
    assert len(style_attribute_exceptions("<div style='padding: 7px'>")) == 1
