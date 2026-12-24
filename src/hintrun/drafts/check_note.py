"""The sentence the job adds to a draft's note after its final check (FR-90, FR-98,
ticket 126).

Whether the reference passes is the final check's to say (`tools.final_check`), not
the agent's: the agent's own runs can differ from it (a reference refused for banned
names, a run stopped before the last revision ran, a flaky time limit), and the note
must never contradict the page, which shows the check's verdict.
"""

# Per ui_language. One sentence each, appended to the agent's note.
CHECK_NOTES = {
    "en": {
        "unverified": (
            "The reference solution does not pass all of its own test cases yet: check "
            "the solution and the expected outputs before you use this draft."
        ),
        "banned": (
            "The reference solution still uses something you banned, so it was not "
            "run on its test cases: change the solution before you use this draft."
        ),
    },
    "sr": {
        "unverified": (
            "Referentno rešenje još ne prolazi sve svoje test primere: proveri rešenje "
            "i očekivane izlaze pre nego što upotrebiš ovaj nacrt."
        ),
        "banned": (
            "Referentno rešenje i dalje koristi nešto što je zabranjeno, pa nije ni "
            "pokrenuto na test primerima: izmeni rešenje pre nego što upotrebiš ovaj "
            "nacrt."
        ),
    },
}


def check_sentence(ui_language: str, verified: bool, banned: bool) -> str:
    """What the final check found, for the teacher: "banned" when it refused the
    reference for banned names (it never ran), else "unverified" when it did not
    verify the draft, else nothing."""
    texts = CHECK_NOTES.get(ui_language, CHECK_NOTES["en"])
    if banned:
        return texts["banned"]
    if not verified:
        return texts["unverified"]
    return ""


def with_check_sentence(note: str, sentence: str) -> str:
    """The agent's note with the final check's sentence after it."""
    return " ".join(part for part in (note, sentence) if part)
