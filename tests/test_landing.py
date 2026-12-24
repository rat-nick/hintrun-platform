"""FR-94 (ticket 109): the landing page a visitor gets at "/"."""

import re
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from pydantic import ValidationError

from hintrun.app import create_app
from hintrun.config import LandingConfig, Settings, load_settings

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"
URL = re.compile(r"""(?:src|href|content)=["'](https?://[^"']+)""")


def test_a_visitor_gets_the_landing_page_not_a_redirect(
    anon_client: FlaskClient,
) -> None:
    response = anon_client.get("/")

    assert response.status_code == 200
    assert 'id="lista-cekanja"' in response.get_data(as_text=True)


def test_login_links_to_the_waitlist(anon_client: FlaskClient) -> None:
    html = anon_client.get("/login").get_data(as_text=True)

    assert 'name="password"' in html
    assert 'href="/#lista-cekanja"' in html


def test_a_logged_in_student_is_still_sent_home(
    logged_in_student: FlaskClient,
) -> None:
    assert logged_in_student.get("/").headers["Location"].endswith("/dashboard")


def test_a_logged_in_teacher_is_still_sent_home(
    logged_in_teacher: FlaskClient,
) -> None:
    assert logged_in_teacher.get("/").headers["Location"].endswith("/teacher/")


def test_the_page_loads_nothing_from_elsewhere(anon_client: FlaskClient) -> None:
    html = anon_client.get("/").get_data(as_text=True)

    own = ("http://localhost/", "https://localhost/")
    assert [u for u in URL.findall(html) if not u.startswith(own)] == []
    assert "<script" in html  # the app's own scripts only, none inline
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)


def test_title_description_and_open_graph_follow_the_language(
    anon_client: FlaskClient,
) -> None:
    serbian = anon_client.get("/").get_data(as_text=True)
    assert "<title>hintrun: vežbanje programiranja" in serbian
    assert '<meta name="description" content="Učenici predaju kod' in serbian
    assert 'property="og:title"' in serbian
    assert 'property="og:description"' in serbian
    assert 'property="og:image" content="https://localhost/static/landing/' in serbian

    anon_client.get("/language/en")
    english = anon_client.get("/").get_data(as_text=True)
    assert "<title>hintrun: programming practice" in english
    assert '<meta name="description" content="Students submit code' in english
    assert 'property="og:locale" content="en_US"' in english
    assert "Prijavite se" not in english


def test_the_landing_images_exist_and_are_small() -> None:
    folder = Path(__file__).parent.parent / "src" / "hintrun" / "static" / "landing"
    images = [p for p in folder.iterdir() if p.suffix in {".png", ".webp"}]

    assert 1 <= len(images) <= 4
    assert all(p.stat().st_size < 200_000 for p in images)


def test_no_video_unless_the_config_names_one(app: Flask) -> None:
    assert "<video" not in app.test_client().get("/").get_data(as_text=True)


def test_a_configured_video_is_shown(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("HINTRUN_LANDING__VIDEO_URL", "/static/landing/demo.mp4")
    app = create_app(load_settings(REPO_CONFIG))

    html = app.test_client().get("/").get_data(as_text=True)

    assert 'src="/static/landing/demo.mp4"' in html


def test_the_video_default_is_empty_and_only_our_own_addresses_pass() -> None:
    settings: Settings = load_settings(REPO_CONFIG)
    assert settings.landing.video_url == ""
    assert LandingConfig(video_url="https://example.org/a.mp4").video_url
    for bad in ("//evil.example/a.mp4", "http://example.org/a.mp4", "javascript:x"):
        with pytest.raises(ValidationError, match="video_url"):
            LandingConfig(video_url=bad)
