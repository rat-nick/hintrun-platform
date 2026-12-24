"""The banned-names check of a draft's Python code (FR-98, ticket 125)."""

import warnings

import pytest
from sandbox_helpers import REPO_CONFIG

from hintrun.config import load_settings
from hintrun.drafts.bans import (
    BANNED_KEY,
    BannedUse,
    ReferenceBans,
    banned_names_used,
    checked_names,
    lines_by_name,
    stored_uses,
    uses_from_outcome,
    uses_text,
)
from hintrun.drafts.contract import Draft


def used(code: str, *forbidden: str) -> list[tuple[str, int]]:
    return [(use.name, use.line) for use in banned_names_used(code, forbidden)]


@pytest.mark.parametrize(
    ("code", "entry"),
    [
        ("import itertools\n", "itertools"),
        ("import os.path\n", "os"),
        ("import os.path\n", "os.path"),
        ("import itertools as it\n", "itertools"),
        ("from itertools import permutations\n", "itertools"),
        ("from itertools import permutations\n", "itertools.permutations"),
        ("from itertools import permutations\n", "permutations"),
        ("from itertools import *\n", "itertools"),
        ("from os import path as p\n", "os.path"),
        ("print(max(1, 2))\n", "max"),
        ("f = max\n", "max"),
        ("xs = [2, 1]\nxs.sort()\n", "sort"),
        ("import math\nprint(math.sqrt(2))\n", "math.sqrt"),
        ("import os\nprint(os.path.join('a', 'b'))\n", "os.path"),
        ("import math as m\nprint(m.sqrt(2))\n", "math.sqrt"),
        ("def sorted(xs):\n    return xs\n", "sorted"),
        ("def f(max):\n    return max\n", "max"),
        ("print(f'{sum([1])}')\n", "sum"),
        # Found in review: names bound as plain strings, star imports, methods.
        ("try:\n    pass\nexcept ValueError as max:\n    pass\n", "max"),
        ("def f():\n    global max\n", "max"),
        ("match [1]:\n    case [*max]:\n        pass\n", "max"),
        ("match 1:\n    case max:\n        pass\n", "max"),
        ("from math import *\nprint(sqrt(2))\n", "math.sqrt"),
        ("xs = [2, 1]\nxs.sort()\n", "list.sort"),
        ("print(', '.join(['a']))\n", "str.join"),
        ("print(list.sort)\n", "list.sort"),
    ],
)
def test_each_form_of_use_is_found(code: str, entry: str) -> None:
    assert used(code, entry), code


def test_each_use_has_its_line_and_the_names_come_by_line() -> None:
    code = (
        "import sys\n"  # 1
        "n = int(input())\n"  # 2
        "xs = sorted(map(int, input().split()))\n"  # 3
        "print(max(xs))\n"  # 4
        "print(sorted(xs)[0])\n"  # 5
    )

    uses = banned_names_used(code, ("max", "sorted"))

    assert [(use.name, use.line) for use in uses] == [
        ("sorted", 3),
        ("max", 4),
        ("sorted", 5),
    ]
    assert lines_by_name(uses) == [("sorted", [3, 5]), ("max", [4])]
    assert uses_text(uses) == "`sorted` (lines 3, 5), `max` (line 4)"


def test_one_name_on_one_line_is_found_once() -> None:
    assert used("print(max(max(1, 2), 3))\n", "max") == [("max", 1)]


@pytest.mark.parametrize(
    "code",
    [
        'print("use sorted here")\n',
        "# sorted would be shorter\nprint(1)\n",
        '"""max and sorted are banned"""\nprint(1)\n',
        "print(f'sorted')\n",
        "import collections\n",  # another module that starts the same
        "sorted_xs = [1]\nprint(sorted_xs)\n",  # a longer name
        "xs = []\nxs.sorted_copy(maximum=1)\n",  # longer names, and a keyword
    ],
)
def test_strings_comments_and_other_names_are_no_use(code: str) -> None:
    assert used(code, "sorted", "max", "collections.deque") == []


def test_a_dotted_entry_is_not_its_module_alone() -> None:
    assert used("import math\nprint(math.floor(2.5))\n", "math.sqrt") == []


def test_a_chain_from_a_star_imported_name_is_below_its_module() -> None:
    code = "from os import *\nprint(path.join('a', 'b'))\n"

    assert used(code, "os.path.join") == [("os.path.join", 2)]
    assert used(code, "os.path") == [("os.path", 2)]


def test_a_ban_on_a_star_imported_module_is_its_import_line_only() -> None:
    code = "from math import *\nx = sqrt(2)\nprint(x)\n"

    assert used(code, "math") == [("math", 1)]


def test_a_method_ban_of_a_common_type_flags_the_bare_method_on_anything() -> None:
    # The check cannot tell xs is a list: `str.count` flags it (documented).
    assert used("xs = [1]\nprint(xs.count(1))\n", "str.count") == [("str.count", 2)]


def test_a_method_ban_of_another_class_matches_only_as_written() -> None:
    code = "try:\n    pass\nexcept ValueError as e:\n    print(e.args)\n"

    assert used(code, "Exception.args") == []
    assert used("print(Exception.args)\n", "Exception.args") == [("Exception.args", 1)]


def test_the_stored_uses_read_back_and_anything_else_reads_as_none() -> None:
    uses = [BannedUse("sorted", 2), BannedUse("max", 3), BannedUse("sorted", 5)]
    stored = {BANNED_KEY: stored_uses(uses)}

    assert uses_from_outcome(stored) == [("sorted", [2, 5]), ("max", [3])]
    assert uses_from_outcome({}) == []
    assert uses_from_outcome({BANNED_KEY: "sorted"}) == []
    assert uses_from_outcome({BANNED_KEY: [{"name": "sorted", "lines": ["2"]}]}) == []


def test_a_relative_import_names_no_library() -> None:
    assert used("from .heapq import push\n", "heapq") == []
    assert used("from .heapq import push\n", "push") == [("push", 1)]


def test_a_method_entry_of_a_module_is_not_any_attribute() -> None:
    # Only a built-in type's method matches the bare attribute.
    assert used("import os\nprint(os.path.join('a'))\n", "math.join") == []


def test_a_warning_while_parsing_never_hides_a_use() -> None:
    code = "import re\nx = re.compile('\\d+')\ny = sorted([1])\n"

    with warnings.catch_warnings():
        warnings.simplefilter("error")  # as under `python -W error`
        found = used(code, "sorted")

    assert found == [("sorted", 3)]


def test_code_that_does_not_parse_has_no_uses() -> None:
    assert used("print(sorted(\n", "sorted") == []
    assert used("def f(:\n    sorted\n", "sorted") == []


def test_no_banned_names_is_no_check() -> None:
    assert banned_names_used("print(sorted([1]))\n", ()) == []


def test_python_and_flask_are_checked_other_languages_are_not() -> None:
    languages = load_settings(REPO_CONFIG).languages

    checked = {
        name: checked_names(profile, ["sorted", "max"])
        for name, profile in languages.items()
    }

    assert checked == {
        "python": ("sorted", "max"),
        "flask": ("sorted", "max"),
        "nasm": (),
        "c": (),
        "cpp": (),
    }


def test_the_check_sees_the_names_the_prompts_list() -> None:
    python = load_settings(REPO_CONFIG).languages["python"]

    # Free text and NULL from a row written past queue_draft are left out, duplicates
    # dropped (choices.usable_banned_names, as the prompts).
    assert checked_names(python, ["sorted", "drop table", None, "sorted"]) == (
        "sorted",
    )


def draft_answer(reference: str) -> str:
    return Draft(
        title="t",
        description_md="d",
        cases_yaml="cases: []",
        reference_solution=reference,
        time_limit_ms=1000,
        memory_limit_mb=64,
    ).model_dump_json()


def test_only_a_reference_the_model_wrote_is_refused() -> None:
    bans = ReferenceBans(("sorted",))
    reference = "print(sorted([2, 1]))\n"
    wrong = "print(sorted([1, 2])[::-1])\n"

    bans.note_answer(draft_answer(reference))
    bans.note_answer('{"wrong_solutions": [{"code": "print(sorted([1]))"}]}')
    bans.note_answer("not json")

    assert bans.uses(reference) == [BannedUse("sorted", 1)]
    assert bans.uses(wrong) == []


def test_an_earlier_reference_repeated_as_a_wrong_solution_still_runs() -> None:
    bans = ReferenceBans(("sorted",))
    first = "print(sorted([2, 1]))\n"
    bans.note_answer(draft_answer(first))
    bans.note_answer(draft_answer("print([1, 2])\n"))

    assert bans.uses(first) == []


def test_the_reference_is_checked_as_it_runs_with_a_nul_in_it() -> None:
    # A NUL makes ast refuse the raw text; the runner and the final check see ␀.
    reference = "print('\x00')\nxs = sorted([2, 1])\n"
    bans = ReferenceBans(("sorted",))
    bans.note_answer(draft_answer(reference))

    assert bans.uses(reference) == [BannedUse("sorted", 2)]


def test_without_banned_names_no_answer_is_read() -> None:
    bans = ReferenceBans(())
    bans.note_answer(draft_answer("print(sorted([2, 1]))\n"))

    assert bans.uses("print(sorted([2, 1]))\n") == []
