"""The prompts of the draft agent (FR-90, ticket 100), with the version stored per draft."""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from hintrun.drafts.agent_web import fill_problem, left_to_fix, web_database
from hintrun.drafts.choices import (
    bans_draft_text,
    bans_revise_text,
    bans_wrong_text,
    story_description_key,
    story_draft_reminder,
    story_revise_reminder,
    story_text,
    version_suffix,
)
from hintrun.drafts.contract import CaseRun, Draft, DraftRequest, RunReport
from hintrun.drafts.web_prompts import (
    FLASK_NOTES,
    WebNotes,
    web_draft_system,
    web_wrong_apps_system,
    web_wrong_apps_user,
)
from hintrun.llm import Prompt
from hintrun.testcases import INPUT_MAX_LENGTH, OUTPUT_MAX_LENGTH

# v2: hidden cases get their expected output from the reference; wrong solutions come
# with a killing input (his step 6 runs, 2026-12-13). v3: the revise prompt tells the
# model to copy the reference's output into a case it got wrong (gpt-4.1 trial).
# v4: every stdin language, each with its own notes (LANGUAGE_NOTES, ticket 114).
DRAFT_PROMPT_VERSION = "draft-v4"
# The web prompts (web_prompts, ticket 117) are other text, so they have their own
# line of versions: a stdin draft's version still names exactly the text that wrote it.
WEB_DRAFT_PROMPT_VERSION = "draft-web-v1"


def prompt_version(request: DraftRequest) -> str:
    """The version of the prompts that write a draft for this request: the base version
    of its kind, plus a suffix per teacher's choice that is on (`draft-v4+story+bans`;
    the scheme is in `choices`)."""
    if request.test_kind == "http":
        base = WEB_DRAFT_PROMPT_VERSION
    else:
        base = DRAFT_PROMPT_VERSION
    return base + version_suffix(request)


# The judge's verdicts in words: "tle" alone tells a model little, "too slow" tells it
# the algorithm is the problem, not the output.
OUTCOME_WORDS = {
    "failed": "wrong output",
    "error": "the program crashed",
    "tle": "too slow (over the time limit)",
    "mle": "used too much memory",
    "correct_mle": "right output, but used too much memory",
    "ole": "printed too much output",
    "compile_error": "the program does not compile",
}

# A code alone is ambiguous: Serbian is written in Cyrillic and Latin, and the app
# uses Latin.
UI_LANGUAGE_NAMES = {
    "sr": "Serbian, in Latin script",
    "en": "English",
}

# Block scalars (`|`) instead of "...\n" strings: inside the JSON answer every
# backslash would have to be escaped twice, which models get wrong. Hidden cases leave
# expected_output empty: the agent fills it by running the reference.
EXAMPLE_CASES_YAML = """\
cases:
  - name: three numbers
    input: |
      3
      4 1 7
    expected_output: |
      7
  - name: largest first
    input: |
      2
      9 2
    expected_output: |
      9
  - name: all negative
    hidden: true
    input: |
      3
      -5 -2 -8
    expected_output: ""
  - name: one number
    hidden: true
    input: |
      1
      0
    expected_output: ""
  - name: larger list
    hidden: true
    input: |
      8
      3 14 15 92 65 35 89 79
    expected_output: ""
"""


@dataclass(frozen=True)
class LanguageNotes:
    """What the prompts say about one stdin language (ticket 114): how the class
    writes it, so a reference solution builds in its sandbox and a teacher can show it
    to the class, and which mistakes a wrong solution in it makes."""

    conventions: str
    """How a program reads its input and prints, the dialect and build, the style."""
    example: str
    """A reference solution of EXAMPLE_CASES_YAML's task, in that style. The sandbox
    tests run it against those cases, so the notes teach what the sandbox accepts."""
    off_by_one_example: str
    """A comparison one off, for the first kind of wrong solution."""
    third_mistake: str
    """The third kind of wrong solution, an item of `wrong_solutions_system`'s list."""
    third_mistake_name: str
    """The same in a few words, for the draft prompt's typical beginner mistakes."""


PYTHON_EXAMPLE = """\
n = int(input())
numbers = [int(word) for word in input().split()]
largest = numbers[0]
for i in range(1, n):
    if numbers[i] > largest:
        largest = numbers[i]
print(largest)
"""

# As SASM's own template starts a program, with the io.inc macros students use.
NASM_EXAMPLE = """\
%include "io.inc"

section .text
global CMAIN
CMAIN:
    GET_DEC 4, ecx
    GET_DEC 4, eax
    dec ecx
read_next:
    cmp ecx, 0
    jle done
    GET_DEC 4, ebx
    cmp ebx, eax
    jle smaller
    mov eax, ebx
smaller:
    dec ecx
    jmp read_next
done:
    PRINT_DEC 4, eax
    NEWLINE
    xor eax, eax
    ret
"""

# Code::Blocks' console template: int main() with its brace on the next line.
C_EXAMPLE = """\
#include <stdio.h>

int main()
{
    int n, i, x, largest;
    scanf("%d", &n);
    scanf("%d", &largest);
    for (i = 1; i < n; i++) {
        scanf("%d", &x);
        if (x > largest) {
            largest = x;
        }
    }
    printf("%d\\n", largest);
    return 0;
}
"""

CPP_EXAMPLE = """\
#include <iostream>

using namespace std;

int main()
{
    int n, x, largest;
    cin >> n >> largest;
    for (int i = 1; i < n; i++) {
        cin >> x;
        if (x > largest) {
            largest = x;
        }
    }
    cout << largest << endl;
    return 0;
}
"""

# His step 6 runs showed "a wrong type" is often no mistake in Python; it stays until
# his evaluation decides (ticket 100's Notes).
PYTHON_THIRD_MISTAKE = (
    "A wrong type: for example / instead of //, a float where an integer is needed, "
    "or numbers compared as text."
)

C_THIRD_MISTAKE = (
    "An integer overflow or an integer division: int where a value needs long long "
    "(a sum, a product or a factorial past about two billion), or a division of two "
    "integers where the result needs a real number (an average of int values, for "
    "example). Choose the one an input the description allows can show."
)

NASM_THIRD_MISTAKE = (
    "A signed/unsigned mix-up: an unsigned jump where a signed one is needed (ja for "
    "jg, jb for jl, jae for jge, jbe for jle), div for idiv, edx set to zero instead "
    "of cdq before idiv, or PRINT_UDEC for PRINT_DEC, so negative numbers come out "
    "wrong."
)

# The rules students' programs follow come from what each build accepts: FR-55 and
# sandbox/sasm-build.sh for NASM, FR-83 and sandbox/gcc-build.sh for C and C++, and
# the hint prompts that describe students' code (prompts/nasm/v2, c/v2, cpp/v2).
NASM_CONVENTIONS = (
    "32-bit x86 assembly in NASM syntax, written in SASM and built as SASM builds it "
    "(nasm -f elf32, linked with gcc -m32 and SASM's io.inc). The program starts with "
    '%include "io.inc", then section .text and global CMAIN, and its code starts at '
    "the label CMAIN, which is called like the main function of C: it ends with ret, "
    "and eax must be 0 at that ret, so it is set to zero just before it. Input and "
    "output go only through the io.inc macros: GET_DEC with size 4 and a register "
    "or a dd variable reads a signed integer, PRINT_DEC with size 4 prints one "
    "(GET_UDEC and PRINT_UDEC do the same for unsigned numbers), NEWLINE ends a line, "
    "PRINT_STRING prints a zero-terminated string defined with db in section .data,"
    " GET_CHAR and PRINT_CHAR read and print one character. The "
    "macros keep every register unchanged. No other macros, no calls to C functions "
    "such as scanf or printf, no system calls. Variables go in section .data (db, dd) "
    "or section .bss (resb, resd), and every push has its pop before ret. A signed "
    "division needs cdq before idiv. io.inc has no input or output for real numbers, "
    "so the task works with integers only, and every input and result fits in a "
    "signed 32-bit register (below about two billion)."
)

C_CONVENTIONS = (
    "C as the class writes it in Code::Blocks, built here with gcc in gnu17 mode "
    "(gcc -std=gnu17 -O2, linked with -lm). One file with int main() that ends with "
    "return 0: void main is a build error here, and a program that returns another "
    "value counts as crashed. Standard headers only (stdio.h, and math.h, string.h or "
    "stdlib.h when needed), never conio.h or windows.h. The program reads with scanf "
    "and prints with printf, and prints nothing else (no request such as "
    '"Enter n"). int for ordinary whole numbers; long long, with %lld, for values '
    "above about two billion, never long, which is 32 bits on the students' Windows "
    "PCs; double, read with %lf, for real numbers, with the description saying how "
    "many decimals to print (printf with %.2f, for example). A large array is "
    "declared outside main."
)

CPP_CONVENTIONS = (
    "C++ as the class writes it in Code::Blocks, built here with g++ in gnu++17 mode "
    "(g++ -std=gnu++17 -O2, linked with -lm). One file with #include <iostream> (or "
    "<bits/stdc++.h>), using namespace std, and int main() that ends with return 0. "
    "Standard headers only, never conio.h or windows.h. The program reads with cin "
    "and prints with cout, and prints nothing else (no request such as "
    '"Enter n"); it may use string, vector and the functions of <algorithm> such as '
    "sort. int for ordinary whole numbers; long long for values above about two "
    "billion, never long, which is 32 bits on the students' Windows PCs; double for "
    "real numbers, printed with fixed and setprecision from <iomanip>, with the "
    "description saying how many decimals to print."
)

# Keyed by profile name (config.toml), a LanguageNotes for a stdin profile and a
# WebNotes for a web one. A profile without an entry is never drafted: the job fails it
# with unknown_language (a test checks every profile has one of its kind).
LANGUAGE_NOTES: dict[str, LanguageNotes | WebNotes] = {
    "python": LanguageNotes(
        conventions=(
            "Python 3 with the standard library only. The program reads its input "
            "with input() and prints its answer with print()."
        ),
        example=PYTHON_EXAMPLE,
        off_by_one_example="< instead of <=",
        third_mistake=PYTHON_THIRD_MISTAKE,
        third_mistake_name="a wrong type",
    ),
    "nasm": LanguageNotes(
        conventions=NASM_CONVENTIONS,
        example=NASM_EXAMPLE,
        off_by_one_example="jl instead of jle",
        third_mistake=NASM_THIRD_MISTAKE,
        # The qualifier: a task without negative inputs cannot show this mistake, and
        # cases must not leave the description's inputs to catch it (code review).
        third_mistake_name="a signed/unsigned mix-up, when the task allows inputs "
        "that show it",
    ),
    "c": LanguageNotes(
        conventions=C_CONVENTIONS,
        example=C_EXAMPLE,
        off_by_one_example="< instead of <=",
        third_mistake=C_THIRD_MISTAKE,
        third_mistake_name="an integer overflow, or an integer division where a real "
        "result is needed, when the task allows inputs that show it",
    ),
    "cpp": LanguageNotes(
        conventions=CPP_CONVENTIONS,
        example=CPP_EXAMPLE,
        off_by_one_example="< instead of <=",
        third_mistake=C_THIRD_MISTAKE,
        third_mistake_name="an integer overflow, or an integer division where a real "
        "result is needed, when the task allows inputs that show it",
    ),
    "flask": FLASK_NOTES,
}


def stdin_notes(request: DraftRequest) -> LanguageNotes:
    """The notes of a stdin request's language. The job drafts only languages in
    LANGUAGE_NOTES; another one is a KeyError here."""
    notes = LANGUAGE_NOTES[request.language]
    if not isinstance(notes, LanguageNotes):
        raise TypeError(f"{request.language} has web notes, not stdin ones")
    return notes


def web_notes(request: DraftRequest) -> WebNotes:
    """The notes of a web request's language (see stdin_notes)."""
    notes = LANGUAGE_NOTES[request.language]
    if not isinstance(notes, WebNotes):
        raise TypeError(f"{request.language} has stdin notes, not web ones")
    return notes


def draft_system(request: DraftRequest) -> str:
    """The system part of the draft and revise prompts, for the request's language
    and kind: a web profile's is `web_prompts.web_draft_system`."""
    if request.test_kind == "http":
        return web_draft_system(request, web_notes(request))
    label = request.language_label
    notes = stdin_notes(request)
    return f"""\
You write programming assignments for a gymnasium (secondary school) class: students \
aged 15 to 18, writing {label}. A teacher gives you a topic; you write one assignment \
that practises it, at a level such a class can solve in one lesson.

The assignment is judged automatically. The student's program reads its input from \
stdin and prints its answer to stdout, and the output must equal the expected output \
exactly, including the final newline. So each input must have exactly one correct \
output, and the description must state the input format and the output format \
precisely.

{story_text(request)}How the class writes {label}, and so how reference_solution must \
be written, so that it builds here and a teacher can show it to the class: \
{notes.conventions}

{bans_draft_text(request)}Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly these keys:

- "title": a short title for the assignment.
- "description_md": {_description_key(request)}
- "cases_yaml": the test cases, as YAML text in the format of the example below.
- "reference_solution": a correct {label} program, written as the class writes it, \
that reads stdin and passes every case.
- "time_limit_ms": an integer, 1000 unless the task needs more time.
- "memory_limit_mb": an integer, 64 unless the task needs more memory.

The test cases: 5 to 10 of them, each with a short unique name.
- At least 2 visible ones: the simple cases a student checks first. Keep their inputs \
small enough to work out the answer by hand, and write their expected_output yourself: \
it is checked against reference_solution.
- At least 3 hidden ones (`hidden: true`), which students do not see: edge cases (the \
smallest input, equal values, negative numbers, whatever the topic makes tricky) and \
one larger input. Write only their input and leave expected_output empty \
(`expected_output: ""`): it is filled by running reference_solution.
Choose them so that a program with a typical beginner mistake (off by one, a missed \
edge case, {notes.third_mistake_name}) fails at least one case. An input may be at \
most {INPUT_MAX_LENGTH} characters long and an expected output at most \
{OUTPUT_MAX_LENGTH}. Write inputs and the visible expected outputs as YAML block \
scalars (`|`), so each ends with exactly one newline, as a printed line does.

An example of cases_yaml, for another task (read n, then n integers, print the largest):

{EXAMPLE_CASES_YAML}
A reference_solution of that task, as the class writes it:

{notes.example}
Code, YAML and the JSON keys are always in English. Only the title and description_md \
are in the language the teacher asks for.
"""


PLAIN_DESCRIPTION_KEY = (
    "the task as students read it, in Markdown: what to compute, the input format, "
    "the output format, and one example input with its output."
)


def _description_key(request: DraftRequest) -> str:
    """What description_md holds. Told as a story, "what to compute" would contradict
    the story paragraph, and the model followed it (code review, run 4)."""
    if request.story:
        return story_description_key(request)
    return PLAIN_DESCRIPTION_KEY


class WrongSolution(BaseModel):
    """One program written to be wrong in one way, from the LLM's answer: not yet run."""

    model_config = ConfigDict(extra="forbid")

    mistake: str
    """Which of the three mistakes it makes, and where, in one sentence."""
    code: str
    """The whole program."""
    killing_input: str
    """An input on which the model says this program prints a wrong answer. When the
    program passes every case, the agent runs it and the reference on this input: a
    different output makes it a new hidden case, the same output shows the "mistake"
    changes nothing."""


class WrongSolutions(BaseModel):
    """The LLM's answer to `wrong_solutions_prompt`: exactly three, one per kind of
    mistake (off by one, a missed edge case, the language's third kind:
    `LanguageNotes.third_mistake`). Fewer would check the cases against only some of
    the mistakes and still look verified."""

    model_config = ConfigDict(extra="forbid")

    wrong_solutions: list[WrongSolution] = Field(min_length=3, max_length=3)


# Mutation testing: wrong solutions are the reference with one bug each. The model sees
# the description and the reference, never the cases: they are what is being tested,
# and seeing them would bias which mistakes it writes (students do not see hidden
# cases either).
def wrong_solutions_system(request: DraftRequest) -> str:
    """The system part of the wrong-solutions prompt, for the request's language.

    The conventions are repeated here: a wrong solution that does not build fails
    every case and would count as caught. A web profile's is
    `web_prompts.web_wrong_apps_system`, answered with `WrongApps`.
    """
    if request.test_kind == "http":
        return web_wrong_apps_system(request, web_notes(request))
    label = request.language_label
    notes = stdin_notes(request)
    return f"""\
You test the test cases of a programming assignment for a gymnasium class (students \
aged 15 to 18, writing {label}). You get the assignment's description and its correct \
reference solution. Write three wrong solutions: programs a student could really hand \
in, each with exactly one typical beginner mistake, in this order:

1. Off by one: a loop bound, a range, an index or a comparison that is one off (for \
example {notes.off_by_one_example}).
2. A missed edge case: right for ordinary inputs, wrong for one the description allows \
(the smallest input, zero, a negative number, equal values, a single element).
3. {notes.third_mistake}

How the class writes {label}, which every wrong solution follows as the reference \
solution does, so that it builds and runs: {notes.conventions}

{bans_wrong_text(request, "wrong solution")}Each wrong solution:
- reads the input and prints the output in exactly the same format as the reference \
solution, so it runs on every valid input;
- differs from the reference solution only by its one mistake;
- prints a wrong answer for at least one input the description allows. A change that \
never changes the output (a renamed variable, an equivalent loop) is not a mistake;
- is one program with no comments: no explanation of the mistake in the code.

Answer with one JSON object and nothing else: no Markdown code fence, no text before \
or after it. The object has exactly one key, "wrong_solutions": a list of three \
objects, one per mistake above, in that order, each with exactly these keys:

- "mistake": which mistake it makes, and where, in one sentence.
- "code": the whole {label} program.
- "killing_input": one input the description allows, in exactly its input format, on \
which this program prints a different answer than the reference solution. Choose it \
by tracing both programs; keep it short.
"""


def draft_prompt(request: DraftRequest) -> Prompt:
    """The first prompt of a draft: write an assignment on the teacher's topic, in the
    request's language (`draft_system`)."""
    language = UI_LANGUAGE_NAMES[request.ui_language]
    user = (
        f"Topic: {request.topic}\n\n{story_draft_reminder(request)}"
        f"Write the title and description_md in {language}."
    )
    if request.test_kind == "http" or request.story:
        # Real runs (2026-12-14): after the long web prompt the model read the last
        # line as the whole task and answered only title and description_md (3 of 4
        # to-do drafts), and so did a stdin draft told as a story (ticket 124). Plain
        # stdin drafts never did, and keep their text.
        user += (
            " Answer with the whole JSON object: all six keys, title, description_md, "
            "cases_yaml, reference_solution, time_limit_ms and memory_limit_mb."
        )
    return Prompt(system=draft_system(request), user=user)


# His step 6 runs: shown the actual output, the model worked the expected output out by
# hand again and missed again (4 of 11 drafts), so it is told to copy.
STDIN_COPY = (
    "If reference_solution is right, set that case's expected_output to the "
    "actual output shown above, copied character for character, and fix any "
    "example in description_md that shows the same input. "
)
WEB_COPY = (
    "If reference_solution is right, set that step's expect, or that db_check's rows, "
    "to what the app answered above, copied exactly: the status, and the body into "
    "`json:` when it is shown as json, or into `text:` when it is shown as text, and "
    "fix any example in description_md that shows the same request. A "
    "hidden case keeps its placeholders: they are filled from reference_solution's "
    "answers once it answers them. "
)


def revise_prompt(request: DraftRequest, draft: Draft, report: RunReport) -> Prompt:
    """A prompt to fix a draft whose reference failed its own cases: a visible case's
    expected output, a crash or a limit, or a test file that does not parse.

    The same system part as the first draft, so the answer has the same shape. The
    previous draft goes in whole, so the model fixes it instead of starting over.
    """
    language = UI_LANGUAGE_NAMES[request.ui_language]
    web = request.test_kind == "http"
    user = (
        f"Topic: {request.topic}\n\n"
        f"Your previous draft:\n\n{draft_text(draft)}\n\n"
        "It was checked by running reference_solution against cases_yaml. "
        f"{run_report_text(report, web=web)}\n\n"
        "Find out whether reference_solution or the case is wrong, fix what is wrong "
        "and keep what is right. "
        f"{WEB_COPY if web else STDIN_COPY}"
        f"{story_revise_reminder(request)}{bans_revise_text(request)}"
        "Answer with the whole corrected JSON object. "
        f"Write the title and description_md in {language}."
    )
    return Prompt(system=draft_system(request), user=user)


def draft_text(draft: Draft) -> str:
    """A draft field by field as plain text. As JSON, its code and YAML would arrive
    with every newline escaped, which is hard to read and fix."""
    return "\n\n".join(
        f"{name}:\n{value}" for name, value in draft.model_dump().items()
    )


def run_report_text(report: RunReport, *, web: bool = False) -> str:
    """What went wrong in a run, for the model: only what it needs to fix the draft.
    `web`: the run was a web app's, its cases are requests (`_web_case_text`)."""
    if report.problems:
        # A web draft's file may also be refused after a run, once filled in.
        header = (
            "The draft cannot be used, because:\n" if web else "Nothing ran, because:\n"
        )
        return header + "\n".join(f"- {problem}" for problem in report.problems)
    if not report.cases:
        return "cases_yaml has no cases."
    if web:
        # The agent's report holds only the cases it did not fill.
        to_fix = [case for case in report.cases if left_to_fix(case)]
        return _web_report_text(report, to_fix)
    # Passing cases are left out: they cost tokens and point at nothing to fix.
    failing = [case for case in report.cases if case.outcome != "passed"]
    build_messages = {case.stderr for case in failing}
    if (
        all(case.outcome == "compile_error" for case in failing)
        and len(build_messages) == 1
    ):
        # A failed build fails every case with the same messages: say it once, not
        # once per case (code review).
        return "reference_solution does not build:\n" + build_messages.pop()
    return "These cases failed:\n\n" + "\n\n".join(_case_text(case) for case in failing)


def _case_text(case: CaseRun) -> str:
    lines = [
        f"Case {case.name!r}: {OUTCOME_WORDS.get(case.outcome, case.outcome)}",
        f"Expected output:\n{case.expected}",
        f"Actual output:\n{case.actual}",
    ]
    if case.stderr:
        lines.append(f"Error output:\n{case.stderr}")
    if len(case.actual) > OUTPUT_MAX_LENGTH:
        # Copying it would break the test file (the revise prompt says to copy).
        lines.append(
            f"This output is longer than {OUTPUT_MAX_LENGTH} characters, too long "
            "for a test case: make this case's input smaller."
        )
    return "\n".join(lines)


# A web case's verdicts in words, where they differ from a program's.
WEB_OUTCOME_WORDS = {
    **OUTCOME_WORDS,
    "failed": "an answer or the database differs from what the case expects",
    "error": "the app crashed or gave no answer",
    "ole": "answered too much output",
    # A hidden case whose placeholders passed, but whose answers cannot be filled in.
    "passed": "the app answered",
}


def _web_report_text(report: RunReport, to_fix: list[CaseRun]) -> str:
    tracebacks = {case.stderr for case in to_fix}
    all_crashed = len(to_fix) > 1 and all(
        case.outcome == "error" and case.web is None for case in to_fix
    )
    if all_crashed and len(tracebacks) == 1 and tracebacks != {""}:
        # An app that does not import fails every case with the same traceback: say
        # it once, not once per case.
        names = ", ".join(repr(case.name) for case in to_fix)
        return (
            f"reference_solution crashed on the cases {names}, each time with:\n"
            + tracebacks.pop()
        )
    return "These cases need fixing:\n\n" + "\n\n".join(
        _web_case_text(case) for case in to_fix
    )


def _web_case_text(case: CaseRun) -> str:
    """A failing web case: what it expects (a visible one: a hidden case's are
    placeholders), what the app answered, its traceback, and for a hidden case why
    its answers could not be filled in."""
    hidden = " (hidden)" if case.hidden else ""
    lines = [
        f"Case {case.name!r}{hidden}: {WEB_OUTCOME_WORDS.get(case.outcome, case.outcome)}"
    ]
    if not case.hidden:
        lines.append(f"Expected:\n{case.expected}")
    if case.actual:
        lines.append(f"What the app answered:\n{case.actual}")
    if case.stderr:
        lines.append(f"Error output:\n{case.stderr}")
    problem = None if case.web is None else fill_problem(case.web)
    if case.hidden and problem is not None:
        lines.append(
            f"These answers cannot be filled in as the case's expectations: {problem}. "
            "Change this case's requests so that they can."
        )
    return "\n".join(lines)


def wrong_solutions_prompt(request: DraftRequest, draft: Draft) -> Prompt:
    """A prompt for three wrong solutions to a draft whose reference passed its cases.
    Without cases_yaml on purpose (`wrong_solutions_system`); a web draft's gets its
    database SQL, which is not a case."""
    if request.test_kind == "http":
        user = web_wrong_apps_user(
            draft.description_md,
            web_database(draft.cases_yaml),
            draft.reference_solution,
        )
        return Prompt(system=wrong_solutions_system(request), user=user)
    user = (
        f"The assignment:\n\n{draft.description_md}\n\n"
        f"The reference solution:\n\n{draft.reference_solution}"
    )
    return Prompt(system=wrong_solutions_system(request), user=user)
