"""The app for tests/e2e/test_student_english.py: every page in English.

Until ticket 073 a student's language is always Serbian; replacing the one decision
function forces English the way the class rule will. Not used by any other test.
"""

from flask import Flask

from hintrun import i18n
from hintrun.app import create_app


def create_english_app() -> Flask:
    i18n._decide_language = lambda: "en"
    return create_app()
