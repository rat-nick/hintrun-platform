"""How measured memory is written on pages (FR-42). Words stay in templates (D30)."""

from hintrun.texts import is_english

KB_PER_MB = 1024


def mb_text(kb: int) -> str:
    """Memory in MB with one decimal and a Serbian decimal comma: 8432 -> "8,2" ("8.2" in English)."""
    text = f"{kb / KB_PER_MB:.1f}"
    return text if is_english() else text.replace(".", ",")
