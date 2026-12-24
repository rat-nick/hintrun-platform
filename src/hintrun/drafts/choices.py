"""The teacher's two choices on a draft request (FR-98, ticket 124) as prompt text:
the task told as a story, and names the solution must not use.

Off, they add nothing: with `story=False` and no banned names every draft prompt is
the text it was before the choices existed, and keeps its version, so earlier drafts
stay comparable.

The version a draft stores (`prompts.prompt_version`) is the base version of its
prompts (`draft-v4`, `draft-web-v1`) plus one suffix per choice that is on, in this
order: `+story`, then `+bans` (`draft-v4+bans`, `draft-web-v1+story+bans`). The base
names the prompts' own text, a suffix the text its choice adds. Changing a choice's
text gives its suffix a number (`+story2`); changing the base text bumps the base, as
before.
"""

from collections.abc import Sequence

from hintrun.drafts.contract import DraftRequest
from hintrun.drafts.queue import bad_forbidden_name

STORY_VERSION = "story"
BANS_VERSION = "bans"


def banned_names(request: DraftRequest) -> tuple[str, ...]:
    """The request's banned names that may go into a prompt (`usable_banned_names`)."""
    return usable_banned_names(request.forbidden)


def usable_banned_names(forbidden: Sequence[object]) -> tuple[str, ...]:
    """The banned names of a draft that may go into a prompt, and that its check
    looks for (`bans.checked_names`, ticket 125), so both see the same names.

    `queue_draft` refuses any other, but the column has no CHECK, so a row written some
    other way could carry free text: here it is checked again, and a name that fails
    is left out rather than woven into the prompt. A text[] can also hold a NULL, which
    arrives as None and is left out the same way. Duplicates are dropped, keeping the
    teacher's order.
    """
    usable = (
        name
        for name in forbidden
        if isinstance(name, str) and bad_forbidden_name([name]) is None
    )
    return tuple(dict.fromkeys(usable))


def version_suffix(request: DraftRequest) -> str:
    """The suffix of the choices that are on, "" when none is."""
    suffix = ""
    if request.story:
        suffix += f"+{STORY_VERSION}"
    if banned_names(request):
        suffix += f"+{BANS_VERSION}"
    return suffix


# The story is the exercise (reading carefully to find the problem), the formats are
# not: the output is judged character for character, so they stay exact and plain.
# The title is named because a title like "Sorting" gives the story away.
STDIN_STORY = """\
The teacher asked for the task told as a story. description_md opens with a short \
story (a few sentences, in a setting the students know: a shop, a sports club, a \
school trip, a game) in which the computational problem is hidden: the student has \
to read it carefully to work out what is actually being computed, and that is the \
exercise. So neither the story nor the title gives it away, nor the name of a case, \
which students see in their results: they never name the concept, the algorithm or \
the data structure (not "sort", "sum the list", "maximum", "array", "prime number", \
"recursion", nor the concept the teacher's topic names), and never hint at the method \
(not "go through every number", "compare each pair"). The story still settles one exact answer for every input: every rule the program needs \
is in it, without contradictions. After the story, description_md states the input \
format and the output format exactly, as plain sections, and gives one example input \
with its output: they are not part of the puzzle, because the output is judged \
character for character. Describe the formats by lines and values ("the first line \
holds n, the second n integers separated by spaces"; "one line with one integer"), \
again without naming the computation.

"""

# The web prompt asks for every route precisely; in a story only the rules behind the
# answers are hidden, never the interface the tests send requests to.
WEB_STORY = """\
The teacher asked for the task told as a story. description_md opens with a short \
story (a few sentences: who uses the app and what they need, in a setting the \
students know: a school library, a sports club, a shop) in which the problem is \
hidden: the student has to read it carefully to work out which records each route \
answers with or changes, and which requests it refuses, and that is the exercise. So \
neither the story nor the title gives it away, nor the name of a case, which \
students see in their results: they never name the concept or the technique (not \
"filter", "pagination", "JOIN", "GROUP BY", "validation", "sort", nor the concept the \
teacher's topic names), and never hint at the method (not "a WHERE on the year", \
"count the rows"). The names of the interface are not part of this rule: a route \
/books, a table books and a key year are fine. The story still settles one exact answer for every \
request: every rule the app needs is in it, without contradictions. After the story, \
description_md states the interface exactly, as plain sections: the tables, every \
route's method and path, what it reads by exact names, the status code and the JSON \
(keys and types of values) of each kind of answer, and one example request with its \
answer: they are not part of the puzzle, because the answers are judged exactly. \
Only the rules that decide which records an answer holds, and when a request is \
refused, are told by the story alone: a route's section says what it reads and the \
shape of each answer, never the rule ("answers the books whose year is greater than \
after" there gives the story away).

"""


# Real runs (2026-12-14, gpt-4.1-mini): with the story only in the system part, the
# model titled the draft with the teacher's topic, named the computation in the story
# and stated it again in the routes. The user part is what it follows most, so the
# rule is repeated there, next to the topic it must not repeat.
STORY_TOPIC_REMINDER = (
    "The teacher chose a story: the topic above is for you, not for the students. "
    "The concept it names, and the method, appear neither in the title nor in a case "
    "name nor anywhere in description_md: the student finds out what is asked by "
    "reading the story carefully. "
)
# The second run of the same drafts: the formats and the routes still said what is
# computed ("the number just below the largest"; "the books published after").
STDIN_STORY_FORMATS = (
    'The output format gives only the shape of what is printed ("one line with one '
    'integer"), never what that number is: only the story says that. '
)
WEB_STORY_ROUTES = (
    "A route's section gives only what it reads and the shape of each answer, never "
    "which records the answer holds or when a request is refused: only the story "
    "says that. The route paths, tables and JSON keys are named as usual. "
)
# Revising, the model sees the topic again and tends to state the task plainly; a
# story stdin draft also came back with two keys of six (run 1).
STORY_REVISE_REMINDER = (
    "Keep the story: the topic is for you, not for the students, and the title, "
    "description_md and the case names still never name what is computed or how. "
    "Keep all six keys. "
)


# What the description_md key, and for web the paragraph on how the app is judged,
# say instead of the plain text when the story is on (code review: the plain "what to
# compute" and "for each situation the status code" contradicted the story paragraph,
# and the model followed them in runs 2 and 3).
STDIN_STORY_DESCRIPTION_KEY = (
    "the task as students read it, in Markdown: the story, then the input format, "
    "the output format, and one example input with its output."
)
WEB_STORY_DESCRIPTION_KEY = (
    "the task as students read it, in Markdown: the story, then the database's "
    "tables (the students get the same database), every route as above, and one "
    "example request with its answer."
)
WEB_STORY_ROUTES_RULE = (
    "So the description must state every route's interface precisely: its method "
    "and path, what it reads (query parameters, form fields or JSON keys, by their "
    "exact names), and the status code and the exact JSON of each kind of answer "
    "(keys and types of values); which answer a request gets, and which rows a change "
    "leaves in the database, follow from the story."
)


# Story and bans together (main session review): the story rule says the method is
# named nowhere in description_md, the ban rule that description_md names each banned
# name, and a banned `sorted` names the method. The ban sentence is the one stated
# exception. These texts appear only with both on, so story-only and bans-only prompts
# keep their text, and `+story+bans` already names the combination.
STORY_BANS_EXCEPTION = """\
One exception, because the teacher also bans names: description_md keeps the short \
sentence of its own, after the formats, that names the banned names (below) for \
students, even where a name hints at the method. Nothing else in it does.

"""
STORY_BANS_REMINDER = (
    "The one exception is the short sentence that names the teacher's banned names. "
)
STORY_BANS_KEY_END = ", and the short sentence that names the banned names."


def _story_and_bans(request: DraftRequest) -> bool:
    return request.story and bool(banned_names(request))


def story_text(request: DraftRequest) -> str:
    """The draft system prompt's paragraph on the story, by the request's kind; ""
    without one, where the prompt's own text asks for the task stated plainly."""
    if not request.story:
        return ""
    story = WEB_STORY if request.test_kind == "http" else STDIN_STORY
    if _story_and_bans(request):
        return story + STORY_BANS_EXCEPTION
    return story


def story_description_key(request: DraftRequest) -> str:
    """What the description_md key says with the story on, by kind: the plain key
    would ask for what the story hides."""
    key = (
        WEB_STORY_DESCRIPTION_KEY
        if request.test_kind == "http"
        else STDIN_STORY_DESCRIPTION_KEY
    )
    if _story_and_bans(request):
        return key.removesuffix(".") + STORY_BANS_KEY_END
    return key


def _story_kind_reminder(request: DraftRequest) -> str:
    """The sections that must not say what the story hides, by kind, plus the ban
    sentence's exception when there are bans."""
    kind = WEB_STORY_ROUTES if request.test_kind == "http" else STDIN_STORY_FORMATS
    if _story_and_bans(request):
        return kind + STORY_BANS_REMINDER
    return kind


def story_draft_reminder(request: DraftRequest) -> str:
    """The draft prompt's user part on the story, "" without one."""
    if not request.story:
        return ""
    return STORY_TOPIC_REMINDER + _story_kind_reminder(request)


def story_revise_reminder(request: DraftRequest) -> str:
    """The revise prompt's user part on the story, "" without one: fixing a case, the
    model tends to state the task plainly again, and it rewrites the formats or the
    routes, so it gets the same rule on them as the draft prompt."""
    if not request.story:
        return ""
    return STORY_REVISE_REMINDER + _story_kind_reminder(request)


def names_list(names: tuple[str, ...]) -> str:
    """The names one per line, each in backticks: a list of code names, never part of
    a sentence, so a plain word among them reads as a name and not as an instruction."""
    return "\n".join(f"- `{name}`" for name in names)


def bans_draft_text(request: DraftRequest) -> str:
    """The draft system prompt's paragraph on the banned names, "" when there are none.

    "With another name": a helper named like a banned function would look like a use of
    it to the check of ticket 125, and to a teacher reading the solution.
    """
    names = banned_names(request)
    if not names:
        return ""
    return f"""\
The teacher bans these names: the solution must not use them, so that students write \
that part themselves.

{names_list(names)}

reference_solution uses none of them: it does not import or include one, does not \
call one as a function or a method, and does not reach one in any other way. Where \
it needs what a banned name does, it does that work itself, in a loop or in its own \
function with another name. description_md tells the students, in one short sentence \
of its own, that their solution must not use them, and names each one in backticks, \
exactly as written above.

"""


def bans_wrong_text(request: DraftRequest, solution: str) -> str:
    """The wrong-solutions system prompt's paragraph on the banned names, "" when there
    are none. `solution`: what the prompt calls one, "wrong solution" or "wrong app"."""
    names = banned_names(request)
    if not names:
        return ""
    return f"""\
The teacher bans these names:

{names_list(names)}

No {solution} uses one: no import or include of it, no call of it as a function or a \
method, even where the reference does. A student may not use them, so a mistake made \
with one is not a mistake a student could hand in.

"""


def bans_revise_text(request: DraftRequest) -> str:
    """The revise prompt's reminder of the banned names, "" when there are none: the
    model fixing a case tends to rewrite the solution the short way."""
    names = banned_names(request)
    if not names:
        return ""
    return (
        "Keep the teacher's ban: reference_solution uses none of these names, and "
        f"description_md names them for students:\n{names_list(names)}\n"
    )
