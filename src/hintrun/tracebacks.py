"""What a student reads when the program did not build, crashed or was killed.

Messages come from the sandbox with its own paths in them. Cleaned, they read like
messages from the student's own computer, and the same error looks the same in every
case and in the prompt.
"""

import re
import signal
from typing import Literal

from hintrun.runner import BUILD_DIR, KillReason

# Which examples the line under a crash by signal gives, from the language profile's
# crash_notes (config.toml): the same signal has other usual causes in assembly than in
# C and C++ (ticket 070). "" gives none.
CrashNotes = Literal["", "assembly", "c"]

# The runner writes each case's program to a fresh temp dir (runner.py), under the
# profile's source file name (solution.py, app.py for Flask). The path means nothing to
# a student and differs per case; the file name stays.
_SANDBOX_PATH = re.compile(
    r'File "[^"]*/hintrun-case-[^/"]*/([A-Za-z0-9_][A-Za-z0-9_.-]*)"'
)
# An assembler or linker pointing at a line of the student's file in the build
# directory: "/build/solution.asm:6: error: ..." or, from the linker with the debug
# information the build adds, "/build/solution.asm:6:(.text+0x1): undefined ...".
_BUILD_SOURCE_LINE = re.compile(
    rf"{re.escape(str(BUILD_DIR))}/[A-Za-z0-9_][A-Za-z0-9_.-]*:(\d+):(?:\([^)\s]*\):)?"
)
# A message about the student's file as a whole, with no line: gcc's
# "/build/solution.cpp: In function 'int main()':". The file name says nothing new.
_BUILD_SOURCE_FILE = re.compile(
    rf"{re.escape(str(BUILD_DIR))}/[A-Za-z0-9_][A-Za-z0-9_.-]*: "
)
# The linker naming an object file, with or without a place in it, never the
# student's code: "/usr/bin/ld: /build/program.o: in function `main':", or
# "/build/program.o:(.data+0x0): undefined reference to `foo'" (no debug line there).
_OBJECT_FILE = re.compile(r"/[^\s:]*\.o:(?:\(\.[\w.]+\+0x[0-9a-f]+\):)? ")
_LINKER_PATH = re.compile(r"/usr/bin/ld: ")
# Where in the object file, which the student never sees: "(.text+0x2e): ", or with
# the source file's name when the program was built without debug information (C and
# C++): "solution.c:(.text.startup+0xa): ".
_SECTION_OFFSET = re.compile(
    r"^(?:[A-Za-z0-9_][A-Za-z0-9_.-]*:)?\(\.[\w.]+\+0x[0-9a-f]+\): ", re.MULTILINE
)
# Where the C and C++ library headers live in the image, in a template error's
# "bits/stl_algo.h:1777: required from ...": the header's own name is enough.
_LIBRARY_HEADERS = re.compile(
    r"/usr/(?:lib/gcc/[\w.-]+/\d+/)?include/(?:[\w-]+-linux-gnu/)?(?:c\+\+/\d+/)?"
)
# Terminal colour codes; the builds ask for none, a program may still print them.
_COLOUR_CODE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# gcc's summary under every linker error; the lines above it say what is wrong.
_COLLECT2_LINE = re.compile(
    r"^collect2: error: ld returned \d+ exit status\n?", re.MULTILINE
)
# SASM's macros in the image, named in notes about a macro the student called.
_SASM_INCLUDE = re.compile(r"/opt/sasm/include/")

# What a signal means for a student's program (FR-55). Only signals a program can get
# by itself: the runner's own kills (time, output) and the container's memory kill are
# reported as tle, ole and mle and never reach this.
_SIGNAL_MEANINGS = {
    signal.SIGSEGV: "greška segmentacije: program je pristupio memoriji koja mu ne "
    "pripada (na primer pogrešna adresa ili prepun stek)",
    signal.SIGFPE: "aritmetička greška: na primer deljenje nulom ili rezultat deljenja "
    "koji ne staje u registar",
    # Its usual causes differ per language: _SIGILL_EXAMPLES.
    signal.SIGILL: "nedozvoljena instrukcija: procesor je naišao na nešto što nije "
    "instrukcija",
    signal.SIGBUS: "greška magistrale: pristup memoriji na adresi koja ne postoji",
    signal.SIGABRT: "program je sam prekinuo rad (abort)",
    signal.SIGKILL: "program je nasilno zaustavljen",
}


# In C and C++ the build turns code that certainly goes wrong into a trap (gcc-build.sh:
# -funreachable-traps for a function without its return, -O2 for a division by a
# divisor that is always 0), which stops with SIGILL.
_SIGILL_EXAMPLES: dict[CrashNotes, str] = {
    "": "",
    "assembly": " (na primer skok usred podataka)",
    "c": " (na primer kraj funkcije koja treba da vrati vrednost, a nema return, ili "
    "deljenje brojem koji je tu uvek nula)",
}


# What the C++ runtime prints before it aborts on an exception nobody caught.
_UNCAUGHT_EXCEPTION = re.compile(
    r"^terminate called after throwing an instance of '([^'\n]{1,200})'", re.MULTILINE
)


def clean_error_message(stderr: str) -> str:
    """Make an error from the sandbox read like one from the student's own computer.

    Python tracebacks name the file alone (`solution.py`, `app.py`); a compiler,
    assembler or linker message points at the student's line as `red N`. Every path
    inside the container is dropped, and the library headers are named without theirs.
    """
    cleaned = _COLOUR_CODE.sub("", stderr)
    cleaned = _SANDBOX_PATH.sub(r'File "\1"', cleaned)
    cleaned = _BUILD_SOURCE_LINE.sub(r"red \1:", cleaned)
    cleaned = _BUILD_SOURCE_FILE.sub("", cleaned)
    cleaned = _LINKER_PATH.sub("ld: ", cleaned)
    cleaned = _OBJECT_FILE.sub("", cleaned)
    cleaned = _SECTION_OFFSET.sub("", cleaned)
    cleaned = _COLLECT2_LINE.sub("", cleaned)
    cleaned = _SASM_INCLUDE.sub("", cleaned)
    cleaned = _LIBRARY_HEADERS.sub("", cleaned)
    return cleaned.strip()


# A web app's case that ended normally without the harness's answer: the student's code
# ended the process itself (os._exit) before every request was answered.
NO_ANSWER_MESSAGE = (
    "Program je završio rad pre nego što je aplikacija odgovorila na sve zahteve."
)

# Every line exit_message writes starts with one of these, and so does NO_ANSWER_MESSAGE.
_OWN_NOTE_STARTS = (
    "Program je završio rad sa izlaznim kodom",
    "Program je prekinut",
    NO_ANSWER_MESSAGE,
)


def is_own_note(text: str) -> bool:
    """Whether a (cleaned) message is only hintrun's own line: from exit_message, or
    a build stopped for a limit (build_stopped_message)."""
    if "\n" in text.strip():
        return False
    # A build stopped for a limit: the compiler printed nothing, the line is ours.
    return text.startswith(_OWN_NOTE_STARTS) or text in _BUILD_STOPPED.values()


# A cleaned compiler or assembler message pointing at the student's line.
_NAMES_A_LINE = re.compile(r"\bred \d+:")


def names_a_line(text: str) -> bool:
    """Whether a cleaned build message points at a line of the student's code. A C or
    C++ linker error does not (those builds carry no debug information)."""
    return _NAMES_A_LINE.search(text) is not None


# A Python frame in the student's own file: the cleaned path is a bare file name, while
# a frame in the standard library or a package keeps its directory.
_PYTHON_OWN_FRAME = re.compile(r'File "[^"/]+", line (\d+)')
_BUILD_LINE = re.compile(r"\bred (\d+):")


def error_line(text: str) -> int | None:
    """The line of the student's file a cleaned error points at, or None (FR-110).

    A compiler or assembler names it as "red N:" (the first message is the first
    mistake); a Python traceback names it in its last frame inside the student's file,
    which is where the program stopped. Whether the line exists in the code is for the
    page to decide, which has the code.
    """
    built = _BUILD_LINE.search(text)
    if built:
        return int(built.group(1))
    frames = _PYTHON_OWN_FRAME.findall(text)
    return int(frames[-1]) if frames else None


def exit_message(
    exit_code: int | None, stderr: str, crash_notes: CrashNotes
) -> str | None:
    """A readable line about how a crashed program ended, None when there is nothing to
    add (it ended normally, or it was stopped for a limit).

    A negative exit code is a signal (the runner reports what Python's subprocess
    does). Called only for a program that was not killed by the runner. `stderr` is
    the program's own: a C++ program that aborts after an uncaught exception says
    which one there, and the line names it. `crash_notes` is the profile's: which
    usual causes the SIGILL line names.
    """
    if exit_code is None or exit_code == 0:
        return None
    if exit_code > 0:
        return f"Program je završio rad sa izlaznim kodom {exit_code} umesto 0."
    try:
        killed_by = signal.Signals(-exit_code)
    except ValueError:
        return f"Program je prekinut signalom {-exit_code}."
    meaning = _SIGNAL_MEANINGS.get(killed_by)
    if killed_by == signal.SIGILL:
        meaning = f"{meaning}{_SIGILL_EXAMPLES[crash_notes]}"
    uncaught = _UNCAUGHT_EXCEPTION.search(stderr)
    if killed_by == signal.SIGABRT and uncaught is not None:
        meaning = f"izuzetak {uncaught.group(1)} je bačen, a nijedan try/catch ga nije uhvatio"
    if meaning is None:
        return f"Program je prekinut signalom {killed_by.name}."
    return f"Program je prekinut signalom {killed_by.name}: {meaning}."


# A build stopped before it finished: no assembler or linker message says why.
_BUILD_STOPPED: dict[KillReason, str] = {
    "time": "Prevođenje programa je trajalo predugo, pa je prekinuto.",
    "memory": "Prevođenje programa je potrošilo previše memorije, pa je prekinuto.",
    "output": "Prevođenje programa je ispisalo previše poruka, pa je prekinuto.",
}


def build_stopped_message(reason: KillReason) -> str:
    return _BUILD_STOPPED[reason]


# English for the lines above, for pages in English (FR-85). The stored text is Serbian
# (the worker writes it once for the page, the teacher and the hint), so the page
# translates a line it recognises and leaves everything else (Python's own traceback,
# a compiler's message) as it is.
_SIGNAL_MEANINGS_EN = {
    signal.SIGSEGV: "segmentation fault: the program touched memory that is not its own "
    "(for example a wrong address or a full stack)",
    signal.SIGFPE: "arithmetic error: for example a division by zero, or a result of a "
    "division that does not fit in a register",
    signal.SIGILL: "illegal instruction: the processor met something that is not an "
    "instruction",
    signal.SIGBUS: "bus error: access to memory at an address that does not exist",
    signal.SIGABRT: "the program stopped itself (abort)",
    signal.SIGKILL: "the program was stopped by force",
}
_SIGILL_EXAMPLES_EN: dict[CrashNotes, str] = {
    "": "",
    "assembly": " (for example a jump into the middle of data)",
    "c": " (for example the end of a function that should return a value but has no "
    "return, or a division by a number that is always zero here)",
}
_BUILD_STOPPED_EN: dict[KillReason, str] = {
    "time": "Building the program took too long, so it was stopped.",
    "memory": "Building the program used too much memory, so it was stopped.",
    "output": "Building the program printed too many messages, so it was stopped.",
}
NO_ANSWER_MESSAGE_EN = (
    "The program finished before the app had answered all the requests."
)


def _meaning_pairs() -> dict[str, str]:
    """Serbian meaning (as exit_message writes it) -> English, every combination."""
    pairs: dict[str, str] = {}
    for killed_by, serbian in _SIGNAL_MEANINGS.items():
        if killed_by != signal.SIGILL:
            pairs[serbian] = _SIGNAL_MEANINGS_EN[killed_by]
            continue
        for notes, example in _SIGILL_EXAMPLES.items():
            pairs[f"{serbian}{example}"] = (
                f"{_SIGNAL_MEANINGS_EN[killed_by]}{_SIGILL_EXAMPLES_EN[notes]}"
            )
    return pairs


_MEANINGS_EN = _meaning_pairs()
_EXIT_CODE_LINE = re.compile(
    r"^Program je završio rad sa izlaznim kodom (\d+) umesto 0\.$", re.MULTILINE
)
_SIGNAL_NUMBER_LINE = re.compile(
    r"^Program je prekinut signalom (\d+)\.$", re.MULTILINE
)
_SIGNAL_NAME_LINE = re.compile(
    r"^Program je prekinut signalom (\w+)(?:: (.*))?\.$", re.MULTILINE
)
_UNCAUGHT_LINE = re.compile(
    r"izuzetak (.{1,200}) je bačen, a nijedan try/catch ga nije uhvatio"
)


def _signal_line_en(match: re.Match[str]) -> str:
    name, meaning = match.group(1), match.group(2)
    if meaning is None:
        return f"The program was stopped by the signal {name}."
    uncaught = _UNCAUGHT_LINE.fullmatch(meaning)
    if uncaught is not None:
        english = (
            f"the exception {uncaught.group(1)} was thrown and no try/catch caught it"
        )
    else:
        english = _MEANINGS_EN.get(meaning, meaning)
    return f"The program was stopped by the signal {name}: {english}."


def translate_own_notes(text: str) -> str:
    """English for hintrun's own lines in a cleaned message (exit_message,
    build_stopped_message, NO_ANSWER_MESSAGE); other lines are untouched."""
    text = _EXIT_CODE_LINE.sub(
        r"The program finished with exit code \1 instead of 0.", text
    )
    text = _SIGNAL_NUMBER_LINE.sub(r"The program was stopped by the signal \1.", text)
    text = _SIGNAL_NAME_LINE.sub(_signal_line_en, text)
    # clean_error_message wrote the compiler's position as "red N:".
    text = re.sub(r"\bred (\d+):", r"line \1:", text)
    for reason, serbian in _BUILD_STOPPED.items():
        text = text.replace(serbian, _BUILD_STOPPED_EN[reason])
    return text.replace(NO_ANSWER_MESSAGE, NO_ANSWER_MESSAGE_EN)
