from dataclasses import dataclass
from typing import Literal

# correct_mle: the output was right but the program's peak memory was over the
# assignment's limit (FR-43, D49). It is not a pass anywhere.
# compile_error: the program did not build (assemble or link), so no case ran (FR-55).
Outcome = Literal[
    "passed", "failed", "error", "tle", "mle", "correct_mle", "ole", "compile_error"
]


# PostgreSQL text and JSON cannot hold a NUL character, and a program may print one.
# The symbol for NUL keeps the text's length and shows the reader where it was.
NUL = "\x00"
NUL_SYMBOL = "␀"


def stored_text(text: str) -> str:
    """A program's text as the database can store it: every NUL becomes the NUL symbol."""
    return text.replace(NUL, NUL_SYMBOL)


@dataclass(frozen=True)
class JudgeResult:
    name: str
    outcome: Outcome
    output: str | None
    duration_ms: int
    hidden: bool = False
    stderr_tail: str | None = None
    # The program's own peak in KB (FR-42); None for older results and unreported cases.
    peak_memory_kb: int | None = None
