"""The languages students can submit in, and which of them a class allows (FR-52 to FR-54).

The pages' view of the language profiles in config.toml (FR-51): their names, labels,
upload endings and highlighting. Routes and templates read languages through here.

A language is shown to people only when there is a choice: with one configured language
no page mentions languages, so a Python-only school sees the pilot UI unchanged.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from hintrun.config import Settings, configured_languages
from hintrun.testcases import TestKind

# Python stays the default: every submission and reference solution from before ticket
# 030 is Python (the schema's column defaults say the same).
DEFAULT_LANGUAGE = "python"
# Always accepted for an upload, whatever the language: a plain text file of code.
PLAIN_TEXT_SUFFIX = ".txt"


@dataclass(frozen=True)
class Language:
    name: str  # the profile name, as stored in the database
    label: str  # how pages name it
    # File endings an upload in this language may have, besides .txt (FR-32).
    extensions: tuple[str, ...]
    # The editor's highlighting mode (the bundle, scripts/editor-bundle/src/main.js), "" for plain text.
    highlight: str
    # Whether submissions in it can get hints: its profile names a hint prompt.
    has_hints: bool = False
    # Who prints its crash messages ("python", or "" when no one is named).
    error_style: str = ""
    # Who prints its build errors ("asembler i linker"), "" without a build.
    build_tools: str = ""
    # Below this memory limit its readings give no verdict (D49); 0 when unknown.
    min_memory_limit_mb: int = 0

    def measures_memory_for(self, limit_mb: int | None) -> bool:
        """Whether a run against this memory limit could be judged for memory."""
        return limit_mb is None or limit_mb >= self.min_memory_limit_mb

    @property
    def upload_suffixes(self) -> tuple[str, ...]:
        return (*self.extensions, PLAIN_TEXT_SUFFIX)


def language(settings: Settings, name: str) -> Language:
    """A language as pages show it. A name without a profile (stored before the profile
    was removed) still works: the name as its label, .txt uploads, plain text, no
    hints."""
    profile = settings.languages.get(name)
    if profile is None:
        return Language(name, name, (), "")
    return Language(
        name,
        profile.label,
        tuple(profile.upload_extensions),
        profile.highlight,
        has_hints=bool(profile.hint_prompt),
        error_style=profile.error_style,
        build_tools=profile.build_tools or "",
        min_memory_limit_mb=profile.min_memory_limit_mb,
    )


def configured_names(settings: Settings) -> list[str]:
    """Every language the school can use, in the configured order, of every kind."""
    return configured_languages(settings)


def names_of_kind(settings: Settings, kind: TestKind) -> list[str]:
    """The configured languages whose tests are of this kind (D62), in config order."""
    return [
        name
        for name in configured_languages(settings)
        if settings.languages[name].test_kind == kind
    ]


def profiles_of_kind(settings: Settings, kind: TestKind) -> list[Language]:
    return [language(settings, name) for name in names_of_kind(settings, kind)]


def configured_profiles(settings: Settings) -> list[Language]:
    return [language(settings, name) for name in configured_names(settings)]


def has_choice(settings: Settings) -> bool:
    """True when more than one language is configured: only then do pages name one."""
    return len(configured_names(settings)) > 1


def allowed_languages(
    settings: Settings, class_languages: list[str], kind: TestKind = "stdin"
) -> list[Language]:
    """The languages a class allows for an assignment of this kind, in the configured
    order (FR-52, FR-75).

    An empty list allows every configured language of the kind. Names that are no
    longer configured, or of the other kind, are ignored; a class left with none of its
    languages of this kind falls back to all of them, so its students are never left
    unable to submit.
    """
    of_kind = names_of_kind(settings, kind)
    chosen = [name for name in of_kind if name in class_languages]
    return [language(settings, name) for name in (chosen or of_kind)]


def allowed_for_any_kind(
    settings: Settings, class_languages: list[str]
) -> list[Language]:
    """What the class page lists as allowed now: the allowed languages of both kinds."""
    by_kind = [
        allowed_languages(settings, class_languages, kind) for kind in ("stdin", "http")
    ]
    names = {lang.name for allowed in by_kind for lang in allowed}
    return [
        language(settings, name) for name in configured_names(settings) if name in names
    ]


def read_class_languages(settings: Settings, posted: list[str]) -> list[str] | None:
    """The checked boxes of the class page, in the configured order, or None if one is
    not a configured language (a hand-made request). None checked means all (FR-52)."""
    configured = configured_names(settings)
    if any(name not in configured for name in posted):
        return None
    return [name for name in configured if name in posted]


# What a page draws with when no language can be submitted (a web assignment in a school
# with no web profile): nothing is offered, the page says so.
NO_LANGUAGE = Language("", "", (), "")


def starting_language(allowed: list[Language], latest: str | None) -> Language:
    """Where the picker starts: the latest submission's language if the class still
    allows it, else the first allowed one (FR-53). NO_LANGUAGE when none is allowed."""
    if not allowed:
        return NO_LANGUAGE
    for candidate in allowed:
        if candidate.name == latest:
            return candidate
    return allowed[0]


def submission_language(
    allowed: list[Language], posted: str | None, latest: str | None
) -> Language | None:
    """The language of a new submission (FR-53), or None to refuse it.

    `posted` is the picker's value; None (a form or JSON body without one: one allowed
    language, or a page older than a change to the class) means where the picker would
    have started. A posted language the class does not allow is refused.
    """
    if not allowed:
        return None
    if posted is None:
        return starting_language(allowed, latest)
    return next((lang for lang in allowed if lang.name == posted), None)


def shows_language(settings: Settings, shown: Iterable[str]) -> bool:
    """Whether a teacher page names each submission's language: when more than one is
    configured, or the submissions it shows differ in it."""
    return has_choice(settings) or len(set(shown)) > 1
