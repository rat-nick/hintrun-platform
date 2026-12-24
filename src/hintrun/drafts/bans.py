"""The teacher's banned names, checked in a draft's Python code (FR-98, ticket 125).

The check reads the code with `ast` and never runs it. It is a check of what the code
says, not of what it does: `getattr(xs, "sort")` or `__import__("itertools")` pass it.
A name is a use wherever it stands in the code (a call, a reference, a definition of a
function or a parameter with that name), never inside a string or a comment.
"""

import ast
import warnings
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from pydantic import ValidationError

from hintrun.config import LanguageProfile
from hintrun.drafts.choices import usable_banned_names
from hintrun.drafts.contract import Draft
from hintrun.drafts.queue import storable_text

# The built-in types whose method entries (`list.sort`) also match a bare attribute
# (`xs.sort()`): the ones a teacher bans methods of. Not every built-in class: an
# entry like `Exception.args` would flag every `.args`.
METHOD_TYPES = frozenset({"list", "str", "dict", "set", "tuple"})
# The outcome JSON key under which the job stores what the final check found.
BANNED_KEY = "banned"


@dataclass(frozen=True)
class BannedUse:
    """One banned name, as the teacher wrote it, on one line of the code."""

    name: str
    line: int


def banned_names_used(code: str, forbidden: Sequence[str]) -> list[BannedUse]:
    """The banned names `code` uses, one per name and line, by line.

    An entry `x` matches a name `x` (`max`, also a function or parameter named so), an
    attribute `.x` (entry `sort`: `xs.sort()`), and a module path `x` or below it
    (`import x`, `import x.y`, `from x import y`, `x.y(...)`); a dotted entry `x.y`
    matches the path `x.y` or below it (`import x.y`, `from x import y`, `x.y.z`).
    Names an import binds count as the path they stand for (`import math as m`:
    `m.sqrt` is `math.sqrt`), anywhere in the code. After `from m import *`, a name
    or a chain from one (`sqrt`, `path.join`) counts as below `m` (`m.sqrt`) for an
    entry below `m` only; an entry `m` itself is found on the import line.

    A method entry of one of the built-in types in `METHOD_TYPES` (`list.sort`,
    `str.join`) also matches the bare attribute (`xs.sort()`), whatever `xs` is: the
    check cannot tell its type, so `str.count` also flags a list's `xs.count(1)`. Other
    classes' entries (`Exception.args`) match only as written.

    Code that does not parse has no uses: the sandbox reports its syntax error.
    """
    if not forbidden:
        return []
    tree = _parsed(code)
    if tree is None:
        return []
    imports = _imports(tree)
    methods = _builtin_methods(forbidden)
    found: dict[tuple[str, int], BannedUse] = {}
    for node in ast.walk(tree):
        for path, line, below in _paths(node, imports):
            for entry in forbidden:
                if _matches(path, entry, below):
                    found.setdefault((entry, line), BannedUse(entry, line))
        if isinstance(node, ast.Attribute):
            for entry, method in methods.items():
                if node.attr == method:
                    found.setdefault(
                        (entry, node.lineno), BannedUse(entry, node.lineno)
                    )
    order = {entry: index for index, entry in enumerate(forbidden)}
    return sorted(found.values(), key=lambda use: (use.line, order[use.name]))


def _parsed(code: str) -> ast.Module | None:
    """The code's tree, or None when it does not parse. Warnings off: an invalid escape
    (`'\\d'`) warns while parsing, which would print to the worker's stderr, and where
    warnings are errors it would make the check find nothing."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            return ast.parse(code)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return None


def _matches(path: str, entry: str, below: str | None) -> bool:
    """Whether a path is the entry or below it. A path a star import made (`below`,
    its module) counts only for an entry below that module."""
    if below is not None and not entry.startswith(below + "."):
        return False
    return path == entry or path.startswith(entry + ".")


def _builtin_methods(forbidden: Sequence[str]) -> dict[str, str]:
    """The entries that name a method of a type in METHOD_TYPES, by entry."""
    methods: dict[str, str] = {}
    for entry in forbidden:
        head, dot, method = entry.partition(".")
        if dot and "." not in method and head in METHOD_TYPES:
            methods[entry] = method
    return methods


@dataclass(frozen=True)
class _Imports:
    # The names imports bind to another path: `import x.y as z` (z: x.y), `from x
    # import y` (y: x.y).
    aliases: dict[str, str]
    # The modules of `from x import *`.
    star_modules: list[str]


def _imports(tree: ast.Module) -> _Imports:
    """What the code's imports bind. Module-wide: the check does not follow scopes.
    Relative imports (`from .x import y`) name no library and are left out."""
    aliases: dict[str, str] = {}
    star_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is not None:
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                if alias.name == "*":
                    star_modules.append(node.module)
                else:
                    aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return _Imports(aliases, star_modules)


# A path one node uses, its line, and the star-imported module it was made from (None
# for a path the code wrote or an import bound).
_Path = tuple[str, int, str | None]


def _paths(node: ast.AST, imports: _Imports) -> Iterator[_Path]:
    """The names and dotted paths one node uses, each with its line."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name, alias.lineno, None
            if alias.asname is not None:
                yield alias.asname, alias.lineno, None
    elif isinstance(node, ast.ImportFrom):
        for alias in node.names:
            if node.module and node.level == 0:
                full = (
                    node.module if alias.name == "*" else f"{node.module}.{alias.name}"
                )
                yield full, alias.lineno, None
            if alias.name != "*":
                yield alias.asname or alias.name, alias.lineno, None
                yield alias.name, alias.lineno, None
    elif isinstance(node, ast.Name):
        yield node.id, node.lineno, None
        if node.id in imports.aliases:
            yield imports.aliases[node.id], node.lineno, None
        else:
            yield from _star_paths(node.id, node.lineno, imports)
    elif isinstance(node, ast.Attribute):
        yield node.attr, node.lineno, None
        chain = _attribute_chain(node)
        if chain is not None:
            root, _, rest = chain.partition(".")
            if root in imports.aliases:
                yield f"{imports.aliases[root]}.{rest}", node.lineno, None
            else:
                yield chain, node.lineno, None
                yield from _star_paths(chain, node.lineno, imports)
    elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        yield node.name, node.lineno, None
    else:
        for name in _bound_names(node):
            yield name, getattr(node, "lineno", 0), None


def _star_paths(path: str, line: int, imports: _Imports) -> Iterator[_Path]:
    """`m.<path>` for each `from m import *`: where the name may come from."""
    for module in imports.star_modules:
        yield f"{module}.{path}", line, module


def _bound_names(node: ast.AST) -> list[str]:
    """Names a node binds or declares as plain strings, not Name nodes: a parameter,
    `except E as x`, `global x`, a `match` capture."""
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.Global | ast.Nonlocal):
        return list(node.names)
    if isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar):
        return [node.name] if node.name is not None else []
    if isinstance(node, ast.MatchMapping):
        return [node.rest] if node.rest is not None else []
    return []


def _attribute_chain(node: ast.Attribute) -> str | None:
    """`math.sqrt` for `math.sqrt`, as written; None when the chain does not start at
    a name (`"".join`, `f().x`)."""
    parts = [node.attr]
    value = node.value
    while isinstance(value, ast.Attribute):
        parts.append(value.attr)
        value = value.value
    if not isinstance(value, ast.Name):
        return None
    parts.append(value.id)
    return ".".join(reversed(parts))


def stored_uses(uses: Sequence[BannedUse]) -> list[dict[str, object]]:
    """The uses as the job stores them with the outcome (`BANNED_KEY`), by name."""
    return [{"name": name, "lines": lines} for name, lines in lines_by_name(uses)]


def uses_from_outcome(outcome: Mapping[str, object]) -> list[tuple[str, list[int]]]:
    """What the final check stored (`stored_uses`), as names with their lines; empty
    for an outcome without it (before ticket 125, or refused for no banned name) or
    one not of that shape."""
    raw = outcome.get(BANNED_KEY)
    if not isinstance(raw, list):
        return []
    uses = []
    for item in raw:
        if not isinstance(item, dict):
            return []
        name, lines = item.get("name"), item.get("lines")
        if not isinstance(name, str) or not isinstance(lines, list):
            return []
        if not all(isinstance(n, int) for n in lines):
            return []
        uses.append((name, lines))
    return uses


def lines_by_name(uses: Sequence[BannedUse]) -> list[tuple[str, list[int]]]:
    """Each name with the lines it is used on, in the order the names first appear."""
    grouped: dict[str, list[int]] = {}
    for use in uses:
        grouped.setdefault(use.name, []).append(use.line)
    return list(grouped.items())


def uses_text(uses: Sequence[BannedUse]) -> str:
    """`sorted` (line 4), `max` (lines 2, 7): for the model and the step log."""
    parts = []
    for name, lines in lines_by_name(uses):
        word = "line" if len(lines) == 1 else "lines"
        parts.append(f"`{name}` ({word} {', '.join(str(n) for n in lines)})")
    return ", ".join(parts)


def checked_names(
    profile: LanguageProfile, forbidden: Sequence[object]
) -> tuple[str, ...]:
    """The banned names the worker checks in a draft of this profile: none for a
    profile without a check (`banned_names_check`), else the usable ones, as the
    prompts list them (`choices.usable_banned_names`)."""
    if profile.banned_names_check != "python":
        return ()
    return usable_banned_names(forbidden)


class ReferenceBans:
    """The ban check of one draft's `run_cases`: it refuses only the agent's runs of a
    reference solution, never a deliberately wrong one.

    The tools cannot tell the two apart by the call; the graph agent runs both with
    the same test file and limits, and a refused wrong solution would count as one the
    cases did not catch. So a reference is what it is to the model: the
    `reference_solution` of the latest answer of the LLM that is a `Draft` (the
    latest only: a wrong solution may repeat an earlier, refused reference). The job's
    LLM hands every answer to `note_answer`. An agent whose references do not come
    from the LLM gets no refusal here; the final check still holds its draft to the
    bans.
    """

    def __init__(self, names: tuple[str, ...]) -> None:
        self.names = names
        self._reference: str | None = None

    def note_answer(self, text: str) -> None:
        if not self.names:
            return
        try:
            draft = Draft.model_validate_json(text)
        except ValidationError:
            return
        self._reference = draft.reference_solution

    def uses(self, solution: str) -> list[BannedUse]:
        """The banned names `solution` uses when it is the reference, else none. On
        the text as it runs and is stored (`storable_text`), as the final check."""
        if solution != self._reference:
            return []
        return banned_names_used(storable_text(solution), self.names)
