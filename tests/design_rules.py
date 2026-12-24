"""Measurable design rules (NFR-16), as plain functions over text.

tests/test_design_rules.py runs them on the real stylesheet and templates and compares
the result with tests/design_rules_baseline.txt. Run this file to rewrite the baseline
after removing exceptions: `uv run python tests/design_rules.py`.
"""

import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STYLESHEET = ROOT / "src" / "hintrun" / "static" / "style.css"
TEMPLATES = ROOT / "src" / "hintrun" / "templates"
BASELINE = Path(__file__).parent / "design_rules_baseline.txt"

SPACING_PROPERTY = re.compile(
    r"^(padding|margin|gap|row-gap|column-gap)"
    r"(-(top|right|bottom|left|inline|block)(-(start|end))?)?$"
)
# Only space tokens, zero and auto, joined by calc() arithmetic.
SPACING_OK = re.compile(
    r"-?[0-9.]+(?=\s*\*)|(?<=\*)\s*-?[0-9.]+(?![0-9.a-z%])|var\(--space-\d\)|\b0\b|\bauto\b|calc|inherit|!important"
)
COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla|oklch|hwb)\(")
COLOUR_PROPERTY = re.compile(
    r"^(color|background(-color)?|border(-(top|right|bottom|left))?(-color)?"
    r"|outline(-color)?|fill|stroke)$"
)
NAMED_COLOUR_WORDS = """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue
    blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue cornsilk
    crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey darkkhaki
    darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
    darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue
    dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro
    ghostwhite gold goldenrod gray green greenyellow grey honeydew hotpink indianred indigo
    ivory khaki lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral
    lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon
    lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow
    lime limegreen linen magenta maroon mediumaquamarine mediumblue mediumorchid
    mediumpurple mediumseagreen mediumslateblue mediumspringgreen mediumturquoise
    mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite navy oldlace
    olive olivedrab orange orangered orchid palegoldenrod palegreen paleturquoise
    palevioletred papayawhip peachpuff peru pink plum powderblue purple rebeccapurple red
    rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna silver
    skyblue slateblue slategray slategrey snow springgreen steelblue tan teal thistle
    tomato turquoise violet wheat white whitesmoke yellow yellowgreen
    """


NAMED_COLOURS = frozenset(NAMED_COLOUR_WORDS.split())


def has_colour_literal(value: str) -> bool:
    value = re.sub(r"var\([^)]*\)|url\([^)]*\)|\"[^\"]*\"", "", value)
    if COLOUR_LITERAL.search(value):
        return True
    return any(word in NAMED_COLOURS for word in re.findall(r"[a-z]+", value.lower()))


def raw_spacing(value: str) -> bool:
    return bool(re.search(r"[0-9]", SPACING_OK.sub("", value)))


def declaration_breaks_rule(prop: str, value: str) -> str | None:
    """The rule a declaration breaks, or None. Custom properties are the token definitions."""
    prop = prop.strip().lower()
    if prop.startswith("--"):
        return None
    if SPACING_PROPERTY.match(prop) and raw_spacing(value):
        return "spacing is not built from var(--space-*), 0 or auto"
    if has_colour_literal(value):
        return "colour is not a token"
    return None


def css_exceptions(css: str) -> list[tuple[int, str, str]]:
    """(line, declaration text, rule) for each declaration that breaks a rule."""
    css = re.sub(
        r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), css, flags=re.DOTALL
    )
    found: list[tuple[int, str, str]] = []
    line = 1
    for match in re.finditer(r"([^{};]*)([{};])", css):
        text, delimiter = match.group(1), match.group(2)
        start_line = line + text[: len(text) - len(text.lstrip())].count("\n")
        line += match.group(0).count("\n")
        if delimiter == "{" or ":" not in text or text.strip().startswith("@"):
            continue
        prop, value = text.split(":", 1)
        rule = declaration_breaks_rule(prop, value)
        if rule:
            declaration = " ".join(f"{prop.strip()}: {value.strip()}".split())
            found.append((start_line, declaration, rule))
    return found


def style_attribute_exceptions(html: str) -> list[tuple[int, str, str]]:
    """(line, attribute text, rule): a style="" that sets spacing or colour.

    An attribute that only passes a custom property (`--v: 40%`) is fine.
    """
    found: list[tuple[int, str, str]] = []
    for match in re.finditer(r"""style=(?:"([^"]*)"|'([^']*)')""", html):
        attribute = match.group(1) or match.group(2) or ""
        line = html.count("\n", 0, match.start()) + 1
        for part in attribute.split(";"):
            if ":" not in part:
                continue
            prop, value = part.split(":", 1)
            prop = prop.strip().lower()
            if prop.startswith("--"):
                continue
            if (
                SPACING_PROPERTY.match(prop)
                or COLOUR_PROPERTY.match(prop)
                or has_colour_literal(value)
            ):
                found.append((line, " ".join(attribute.split()), "style attribute"))
                break
    return found


def exception_places() -> dict[str, list[str]]:
    """Baseline line -> where it happens (`file:line: rule`), for the failure message."""
    places: dict[str, list[str]] = {}
    for line, declaration, rule in css_exceptions(STYLESHEET.read_text()):
        key = f"css\tstyle.css\t{declaration}"
        places.setdefault(key, []).append(f"static/style.css:{line}: {rule}")
    for path in sorted(TEMPLATES.rglob("*.html")):
        name = path.relative_to(TEMPLATES).as_posix()
        for line, attribute, rule in style_attribute_exceptions(path.read_text()):
            key = f"style\t{name}\t{attribute}"
            places.setdefault(key, []).append(f"templates/{name}:{line}: {rule}")
    return places


def current_exceptions() -> Counter[str]:
    return Counter({key: len(where) for key, where in exception_places().items()})


def write_baseline() -> None:
    lines = sorted(current_exceptions().elements())
    BASELINE.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    write_baseline()
