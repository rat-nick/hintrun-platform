import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from hintrun.config import (
    CONFIG_PATH_ENV_VAR,
    Settings,
    configured_languages,
    load_settings,
    sandbox_images,
)
from hintrun.prompt_builder import load_templates

REPO_CONFIG = Path(__file__).parent.parent / "config.toml"


def write_config(tmp_path: Path, **replacements: str) -> Path:
    """Copy the real config.toml and replace the first `key = value` line per key."""
    text = REPO_CONFIG.read_text()
    for key, value in replacements.items():
        text, count = re.subn(
            rf"^{key} = .*$", f"{key} = {value}", text, count=1, flags=re.MULTILINE
        )
        assert count == 1, f"{key} not found in config.toml"
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_committed_config_is_valid() -> None:
    # Guards the real file: a typo or a broken invariant fails CI, not the worker.
    settings = load_settings(REPO_CONFIG)

    assert settings.sandbox.timeout_s > 0


def test_environment_variable_overrides_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config(tmp_path, timeout_s="10")
    monkeypatch.setenv("HINTRUN_SANDBOX__TIMEOUT_S", "7")

    assert load_settings(path).sandbox.timeout_s == 7


def test_toml_value_is_used_without_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, memory_mb="128")

    assert load_settings(path).sandbox.memory_mb == 128


def test_roster_limits_come_from_toml(tmp_path: Path) -> None:
    path = write_config(tmp_path, max_rows="5", max_file_size_kb="64")

    settings = load_settings(path)

    assert settings.roster.max_rows == 5
    assert settings.roster.max_file_size_kb == 64


def test_roster_limit_can_be_overridden_by_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config(tmp_path, max_rows="5")
    monkeypatch.setenv("HINTRUN_ROSTER__MAX_ROWS", "7")

    assert load_settings(path).roster.max_rows == 7


@pytest.mark.parametrize("key", ["max_rows", "max_file_size_kb", "preview_minutes"])
def test_roster_limits_must_be_positive(tmp_path: Path, key: str) -> None:
    path = write_config(tmp_path, **{key: "0"})

    with pytest.raises(ValidationError, match=key):
        load_settings(path)


def test_session_lifetime_comes_from_toml(tmp_path: Path) -> None:
    path = write_config(tmp_path, session_lifetime_h="3")

    assert load_settings(path).auth.session_lifetime_h == 3


def test_session_lifetime_can_be_overridden_by_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config(tmp_path, session_lifetime_h="3")
    monkeypatch.setenv("HINTRUN_AUTH__SESSION_LIFETIME_H", "5")

    assert load_settings(path).auth.session_lifetime_h == 5


def test_session_lifetime_must_be_positive(tmp_path: Path) -> None:
    path = write_config(tmp_path, session_lifetime_h="0")

    with pytest.raises(ValidationError, match="session_lifetime_h"):
        load_settings(path)


def test_config_path_can_come_from_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config(tmp_path, memory_mb="64")
    monkeypatch.setenv(CONFIG_PATH_ENV_VAR, str(path))

    assert load_settings().sandbox.memory_mb == 64


def test_missing_file_fails_with_its_path(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match=r"nope\.toml"):
        load_settings(tmp_path / "nope.toml")


def test_non_numeric_override_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config(tmp_path)
    monkeypatch.setenv("HINTRUN_SANDBOX__TIMEOUT_S", "abc")

    with pytest.raises(ValidationError, match="timeout_s"):
        load_settings(path)


def test_out_of_range_value_fails(tmp_path: Path) -> None:
    path = write_config(tmp_path, memory_mb="0")

    with pytest.raises(ValidationError, match="memory_mb"):
        load_settings(path)


@pytest.mark.parametrize("value", ["-0.1", "2.1"])
def test_temperature_outside_zero_to_two_fails(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, temperature=value)

    with pytest.raises(ValidationError, match="temperature"):
        load_settings(path)


@pytest.mark.parametrize("value", ["0", "2"])
def test_the_ends_of_the_temperature_range_are_accepted(
    tmp_path: Path, value: str
) -> None:
    settings = load_settings(write_config(tmp_path, temperature=value))

    assert settings.llm.temperature == float(value)


def test_temperature_can_be_overridden_by_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HINTRUN_LLM__TEMPERATURE", "0.7")

    assert load_settings(REPO_CONFIG).llm.temperature == 0.7


def test_a_config_without_a_temperature_fails(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    path.write_text(
        re.sub(r"^temperature = .*\n", "", path.read_text(), flags=re.MULTILINE)
    )

    with pytest.raises(ValidationError, match="temperature"):
        load_settings(path)


def test_unknown_key_fails(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    path.write_text(path.read_text() + "\n[sandbox_typo]\nx = 1\n")

    with pytest.raises(ValidationError, match="sandbox_typo"):
        load_settings(path)


def test_missing_key_fails(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    path.write_text(
        re.sub(r"^memory_mb = .*\n", "", path.read_text(), flags=re.MULTILINE)
    )

    with pytest.raises(ValidationError, match="memory_mb"):
        load_settings(path)


def test_lease_must_outlast_sandbox_run(tmp_path: Path) -> None:
    path = write_config(tmp_path, job_timeout_s="14", lease_margin_s="5")

    with pytest.raises(ValidationError, match="job_timeout_s"):
        load_settings(path)


def test_the_lease_margin_must_cover_a_fork_servers_start(tmp_path: Path) -> None:
    # D65: startup margin 3 s + the flask server's 1 s start and 0.5 s reply = 4.5 s.
    too_short = write_config(
        tmp_path, lease_margin_s="4", fork_server_start_timeout_ms="1000"
    )
    with pytest.raises(ValidationError, match="lease_margin_s"):
        load_settings(too_short)

    slower_server = write_config(tmp_path, fork_server_start_timeout_ms="2000")
    with pytest.raises(ValidationError, match="lease_margin_s"):
        load_settings(slower_server)

    assert load_settings(write_config(tmp_path, fork_server_start_timeout_ms="1400"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("fork_server_start_timeout_ms", "50"),
        ("fork_server_start_timeout_ms", "60000"),
        ("fork_server_reply_timeout_ms", "0"),
        ("fork_server_reply_timeout_ms", "9000"),
    ],
)
def test_fork_server_timeouts_have_sane_ranges(
    tmp_path: Path, key: str, value: str
) -> None:
    with pytest.raises(ValidationError, match=key):
        load_settings(write_config(tmp_path, **{key: value}))


@pytest.mark.parametrize(
    "missing", ["fork_server_start_timeout_ms", "fork_server_reply_timeout_ms"]
)
def test_a_fork_server_needs_both_timeouts(tmp_path: Path, missing: str) -> None:
    path = write_config(tmp_path)
    path.write_text(
        re.sub(rf"^{missing} = .*\n", "", path.read_text(), flags=re.MULTILINE)
    )

    with pytest.raises(ValidationError, match="must be set together"):
        load_settings(path)


def test_lease_exactly_at_the_minimum_is_accepted(tmp_path: Path) -> None:
    # Without a language that builds: sandbox.timeout_s 10 + lease 5.
    path = python_only_config(tmp_path, job_timeout_s="15", lease_margin_s="5")

    assert load_settings(path).worker.job_timeout_s == 15


def test_settings_are_immutable() -> None:
    settings = load_settings(REPO_CONFIG)

    with pytest.raises(ValidationError):
        settings.sandbox.timeout_s = 1


def test_settings_class_has_no_code_defaults() -> None:
    # config.toml must stay the only place defaults live.
    with pytest.raises(ValidationError):
        Settings()  # type: ignore[call-arg]


def test_auth_config_is_required(tmp_path: Path) -> None:
    path = write_config(tmp_path)
    path.write_text(
        re.sub(r"^session_lifetime_h = .*\n?", "", path.read_text(), flags=re.MULTILINE)
    )

    with pytest.raises(ValidationError, match="session_lifetime_h"):
        load_settings(path)


def test_worker_needs_at_least_one_job_thread(tmp_path: Path) -> None:
    path = write_config(tmp_path, concurrency="0")

    with pytest.raises(ValidationError, match="concurrency"):
        load_settings(path)


def test_runner_overhead_must_be_positive(tmp_path: Path) -> None:
    path = write_config(tmp_path, runner_overhead_mb="0")

    with pytest.raises(ValidationError, match="runner_overhead_mb"):
        load_settings(path)


def test_reference_solution_share_comes_from_toml(tmp_path: Path) -> None:
    path = write_config(tmp_path, reference_solution_share="0.25")

    assert load_settings(path).hints.reference_solution_share == 0.25


def test_committed_reference_solution_share_is_half() -> None:
    # FR-50: experiment 7.3 runs from the deploy on, with the accepted default.
    assert load_settings(REPO_CONFIG).hints.reference_solution_share == 0.5


@pytest.mark.parametrize("share", ["-0.1", "1.5"])
def test_reference_solution_share_outside_zero_to_one_fails(
    tmp_path: Path, share: str
) -> None:
    path = write_config(tmp_path, reference_solution_share=share)

    with pytest.raises(
        ValidationError, match=r"reference_solution_share[\s\S]*equal to"
    ):
        load_settings(path)


def test_reference_solution_share_override_outside_range_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_config(tmp_path)
    monkeypatch.setenv("HINTRUN_HINTS__REFERENCE_SOLUTION_SHARE", "2")

    with pytest.raises(ValidationError, match="reference_solution_share"):
        load_settings(path)


def test_old_send_reference_solution_key_is_refused(tmp_path: Path) -> None:
    # Removed in ticket 027. A config that still sets it must fail, not be ignored.
    path = write_config(
        tmp_path,
        reference_solution_share="0.5\nsend_reference_solution = true",
    )

    with pytest.raises(ValidationError, match="send_reference_solution"):
        load_settings(path)


# --- Language profiles (FR-51, D55) ----------------------------------------------------

# The committed nasm profile starts here; everything above it is the python profile.
NASM_SECTION = "\n\n# FR-55: 32-bit x86 NASM"


def config_with(tmp_path: Path, extra: str, **replacements: str) -> Path:
    """The real config.toml with more TOML at the end of [languages.python]."""
    path = write_config(tmp_path, **replacements)
    head, section, tail = path.read_text().partition(NASM_SECTION)
    assert section, "the nasm profile moved in config.toml"
    path.write_text(head + "\n" + extra + section + tail)
    return path


def python_only_config(tmp_path: Path, **replacements: str) -> Path:
    """The real config.toml without the nasm profile: Python alone, no build."""
    path = write_config(tmp_path, **replacements)
    head, section, _ = path.read_text().partition(NASM_SECTION)
    assert section, "the nasm profile moved in config.toml"
    path.write_text(head + "\n")
    return path


def test_the_committed_python_profile_runs_without_a_build() -> None:
    python = load_settings(REPO_CONFIG).languages["python"]

    assert python.source_file == "solution.py"
    assert python.image == "hintrun-sandbox-python"
    assert python.run_command == ["python3", "{source}"]
    assert python.build_command is None
    assert python.build_time_limit_s is None


def test_configured_languages_are_the_profile_names() -> None:
    settings = load_settings(REPO_CONFIG)

    assert configured_languages(settings) == ["python", "nasm", "c", "cpp", "flask"]
    # c and cpp share one image, checked and built once.
    assert sandbox_images(settings) == [
        "hintrun-sandbox-python",
        "hintrun-sandbox-nasm",
        "hintrun-sandbox-gcc",
        "hintrun-sandbox-flask",
    ]


def test_the_committed_flask_profile_runs_the_harness_on_app_py() -> None:
    # FR-73, D62: the harness is the run command; tests are http, not stdin; Python's
    # look and leak rules, no hints before ticket 061.
    settings = load_settings(REPO_CONFIG)
    flask = settings.languages["flask"]

    assert flask.test_kind == "http"
    assert flask.source_file == "app.py"
    assert flask.image == "hintrun-sandbox-flask"
    assert flask.run_command == ["python3", "/sandbox/flask_harness.py", "{source}"]
    assert flask.baseline_command == [
        "python3",
        "/sandbox/flask_harness.py",
        "--baseline",
    ]
    # D65, ticket 083: Flask is imported once per submission, not once per case.
    assert flask.fork_server_command == [
        "python3",
        "/sandbox/flask_harness.py",
        "--fork-server",
    ]
    assert flask.program().fork_server_command == flask.fork_server_command
    assert flask.program().fork_server_start_timeout_ms == 1000
    assert flask.program().fork_server_reply_timeout_ms == 500
    assert settings.languages["python"].program().fork_server_command is None
    assert flask.build_command is None
    assert flask.upload_extensions == [".py"]
    assert flask.highlight == "python"
    assert flask.hint_prompt == "flask-v2"  # FR-78, ticket 061; FR-87, ticket 081
    assert flask.leak_rules == "flask"
    assert flask.error_style == "python"
    assert flask.min_memory_limit_mb == settings.sandbox.min_memory_limit_mb
    assert settings.languages["python"].test_kind == "stdin"
    assert settings.languages["nasm"].test_kind == "stdin"


@pytest.mark.parametrize("test_kind", [None, "", "web", "STDIN"])
def test_a_profile_needs_a_known_test_kind(test_kind: str | None) -> None:
    python = load_settings(REPO_CONFIG).languages["python"]
    data = python.model_dump()
    if test_kind is None:
        del data["test_kind"]
    else:
        data["test_kind"] = test_kind

    with pytest.raises(ValidationError, match="test_kind"):
        type(python).model_validate(data)


def test_the_committed_nasm_profile_builds_in_the_build_directory() -> None:
    # FR-55: the image's SASM build script assembles and links; the program runs from
    # /build, the only directory that allows exec (NFR-14).
    nasm = load_settings(REPO_CONFIG).languages["nasm"]

    assert nasm.source_file == "solution.asm"
    assert nasm.build_command == ["/opt/sasm/build", "{source}", "{build_dir}/program"]
    assert nasm.build_time_limit_s == 10
    assert nasm.run_command == ["{build_dir}/program"]
    assert nasm.upload_extensions == [".asm"]
    assert nasm.highlight == "nasm"
    assert nasm.build_tools == "asembler i linker"


@pytest.mark.parametrize(
    ("name", "label", "source_file", "extensions", "word"),
    [
        ("c", "C", "solution.c", [".c"], "c"),
        ("cpp", "C++", "solution.cpp", [".cpp", ".cc", ".cxx"], "c++"),
    ],
)
def test_the_committed_c_and_cpp_profiles_build_with_gcc(
    name: str, label: str, source_file: str, extensions: list[str], word: str
) -> None:
    # FR-83: one image, the build script's language word picks gcc or g++; a native
    # program's crash names no one.
    profile = load_settings(REPO_CONFIG).languages[name]

    assert profile.label == label
    assert profile.test_kind == "stdin"
    assert profile.source_file == source_file
    assert profile.upload_extensions == extensions
    assert profile.image == "hintrun-sandbox-gcc"
    assert profile.build_command == [
        "/opt/gcc/build",
        word,
        "{source}",
        "{build_dir}/program",
    ]
    assert profile.build_time_limit_s == 10
    assert profile.run_command == ["{build_dir}/program"]
    # Hints: test_the_c_and_cpp_profiles_name_their_prompt_and_the_c_leak_rules (070).
    assert profile.highlight == name
    assert profile.error_style == ""
    assert profile.build_tools == "prevodilac i linker"
    assert profile.min_memory_limit_mb == 16


def test_each_committed_profile_names_the_crash_notes_of_its_language() -> None:
    # Ticket 070: a NASM student is not told about C++ functions under SIGILL.
    languages = load_settings(REPO_CONFIG).languages

    assert {name: profile.crash_notes for name, profile in languages.items()} == {
        "python": "",
        "nasm": "assembly",
        "c": "c",
        "cpp": "c",
        "flask": "",
    }


# --- Ticket 032: the hint prompt and leak rules are per language (FR-56) -------------


def test_each_committed_language_has_its_own_prompt_and_leak_rules() -> None:
    languages = load_settings(REPO_CONFIG).languages

    # Python's prompt family keeps its folders and plain names (v7, prompts/v7).
    assert languages["python"].hint_prompt == "v7"
    assert languages["python"].leak_rules == "python"
    # NASM has its own family, stored under its full name.
    assert languages["nasm"].hint_prompt == "nasm-v2"
    assert languages["nasm"].leak_rules == "nasm"


def test_only_python_has_an_english_prompt() -> None:
    # FR-85, D64: English classes get English Python hints; every other language
    # keeps its Serbian prompt until it has an English one.
    languages = load_settings(REPO_CONFIG).languages

    assert {name: p.hint_prompt_en for name, p in languages.items()} == {
        "python": "python-en-v3",
        "nasm": "",
        "c": "",
        "cpp": "",
        "flask": "",
    }


@pytest.mark.parametrize(
    ("ui_language", "hint_prompt_en", "chosen"),
    [
        ("en", "python-en-v3", "python-en-v3"),
        ("sr", "python-en-v3", "v7"),
        ("en", "", "v7"),  # no English prompt: the Serbian one
        ("sr", "", "v7"),
    ],
)
def test_the_hint_prompt_follows_the_class_language(
    ui_language: str, hint_prompt_en: str, chosen: str
) -> None:
    python = load_settings(REPO_CONFIG).languages["python"]
    profile = python.model_copy(update={"hint_prompt_en": hint_prompt_en})

    assert profile.hint_prompt_for(ui_language) == chosen


@pytest.mark.parametrize("version", ['"v99"', '"python-en-v99"', '"en-v1"', '"../v1"'])
def test_an_english_prompt_that_does_not_exist_stops_startup(
    tmp_path: Path, version: str
) -> None:
    path = write_config(tmp_path, hint_prompt_en=version)

    with pytest.raises(ValidationError, match="hint_prompt_en"):
        load_settings(path)


def test_an_english_prompt_needs_the_serbian_one(tmp_path: Path) -> None:
    path = write_config(tmp_path, hint_prompt='""')

    with pytest.raises(ValidationError, match="hint_prompt_en needs hint_prompt"):
        load_settings(path)


@pytest.mark.parametrize("version", ['"v99"', '"nasm-v99"', '"python"', '"../v4"'])
def test_a_hint_prompt_that_does_not_exist_stops_startup(
    tmp_path: Path, version: str
) -> None:
    path = write_config(tmp_path, hint_prompt=version)

    with pytest.raises(ValidationError, match="hint_prompt"):
        load_settings(path)


def test_a_profile_without_a_hint_prompt_is_valid(tmp_path: Path) -> None:
    path = write_config(tmp_path, hint_prompt='""', hint_prompt_en='""')

    assert load_settings(path).languages["python"].hint_prompt == ""


def write_python_profile_without_leak_rules(tmp_path: Path, hint_prompt: str) -> Path:
    text = write_config(
        tmp_path, hint_prompt=hint_prompt, hint_prompt_en='""'
    ).read_text()
    # Only the python profile's (the first); the flask profile has the same line.
    text, count = re.subn(
        r'^leak_rules = "python"\n', "", text, count=1, flags=re.MULTILINE
    )
    assert count == 1
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_leak_rules_are_required_when_the_language_has_hints(tmp_path: Path) -> None:
    path = write_python_profile_without_leak_rules(tmp_path, '"v4"')

    with pytest.raises(ValidationError, match="leak_rules"):
        load_settings(path)


def test_a_language_without_hints_needs_no_leak_rules(tmp_path: Path) -> None:
    path = write_python_profile_without_leak_rules(tmp_path, '""')

    assert load_settings(path).languages["python"].leak_rules is None


def test_unknown_leak_rules_stop_startup(tmp_path: Path) -> None:
    path = write_config(tmp_path, leak_rules='"java"')

    with pytest.raises(ValidationError, match="leak_rules"):
        load_settings(path)


def test_the_old_global_prompt_version_is_refused(tmp_path: Path) -> None:
    # The version moved into the language profiles; a leftover setting must not be
    # silently ignored, or someone would change it and wonder why nothing happens.
    path = write_config(tmp_path, timeout_s='20\nprompt_version = "v4"')

    with pytest.raises(ValidationError, match="prompt_version"):
        load_settings(path)


def test_a_profile_without_a_required_field_stops_startup(tmp_path: Path) -> None:
    path = write_config(tmp_path, source_file='"solution.py"\n#')
    text = path.read_text().replace('image = "hintrun-sandbox-python"\n', "")
    path.write_text(text)

    with pytest.raises(ValidationError, match=r"languages\.python\.image"):
        load_settings(path)


def test_an_unknown_profile_key_stops_startup(tmp_path: Path) -> None:
    path = config_with(tmp_path, 'compile_command = ["gcc"]\n')

    with pytest.raises(ValidationError, match="compile_command"):
        load_settings(path)


@pytest.mark.parametrize("source_file", ['"../x.py"', '"a/b.py"', '""', '".hidden"'])
def test_the_source_file_must_be_a_plain_file_name(
    tmp_path: Path, source_file: str
) -> None:
    path = write_config(tmp_path, source_file=source_file)

    with pytest.raises(ValidationError, match="source_file"):
        load_settings(path)


@pytest.mark.parametrize("command", ["[]", '["python3", ""]', '"python3 {source}"'])
def test_a_run_command_must_be_a_list_of_arguments(
    tmp_path: Path, command: str
) -> None:
    path = write_config(tmp_path, run_command=command)

    with pytest.raises(ValidationError, match="run_command"):
        load_settings(path)


def test_a_build_command_needs_its_time_limit(tmp_path: Path) -> None:
    path = config_with(tmp_path, 'build_command = ["make"]\n')

    with pytest.raises(ValidationError, match="build_time_limit_s"):
        load_settings(path)


def test_a_build_needs_the_name_of_its_tools(tmp_path: Path) -> None:
    path = config_with(tmp_path, 'build_command = ["make"]\nbuild_time_limit_s = 5\n')

    with pytest.raises(ValidationError, match="build_tools"):
        load_settings(path)


def test_build_tools_without_a_build_stop_startup(tmp_path: Path) -> None:
    path = config_with(tmp_path, 'build_tools = "prevodilac"\n')

    with pytest.raises(ValidationError, match="build_tools"):
        load_settings(path)


def test_the_build_directory_needs_a_build(tmp_path: Path) -> None:
    path = write_config(tmp_path, run_command='["{build_dir}/program"]')

    with pytest.raises(ValidationError, match="build_dir"):
        load_settings(path)


@pytest.mark.parametrize("name", ["Python", "c++", "1st", "a b"])
def test_a_language_name_must_be_plain(tmp_path: Path, name: str) -> None:
    path = write_config(tmp_path)
    path.write_text(
        path.read_text().replace("[languages.nasm]", f'[languages."{name}"]')
    )

    with pytest.raises(ValidationError, match="language name"):
        load_settings(path)


def test_the_lease_must_also_outlast_the_longest_build(tmp_path: Path) -> None:
    # timeout_s 10 + lease 5 is enough without a build; the nasm profile's 10 s build
    # and its margin (runner.STEP_MARGIN_S, rounded up) need 12 s more.
    path = write_config(tmp_path, job_timeout_s="26")

    with pytest.raises(ValidationError, match="longest build"):
        load_settings(path)

    assert load_settings(write_config(tmp_path, job_timeout_s="27"))


def test_a_profile_value_can_be_overridden_by_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HINTRUN_LANGUAGES__PYTHON__IMAGE", "img-override")

    settings = load_settings(write_config(tmp_path))

    assert settings.languages["python"].image == "img-override"
    assert settings.languages["python"].source_file == "solution.py"


@pytest.mark.parametrize(
    "parts",
    [
        'shared = "v7"\n[slots]\nlanguage = "x"\n',  # the shared part does not exist
        'shared = "v1"\n[slots]\n',  # the shared part has a slot the file does not fill
    ],
)
def test_a_prompt_that_does_not_fit_its_shared_part_stops_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parts: str
) -> None:
    root = tmp_path / "prompts"
    (root / "shared" / "v1").mkdir(parents=True)
    (root / "shared" / "v1" / "system.txt").write_text("Rules.\n{{language}}\n")
    (root / "demo" / "v1").mkdir(parents=True)
    (root / "demo" / "v1" / "system.toml").write_text(parts)
    (root / "demo" / "v1" / "user.txt").write_text("{code}")
    monkeypatch.setattr("hintrun.prompt_builder.PROMPTS_DIR", root)
    load_templates.cache_clear()
    path = write_config(tmp_path, hint_prompt='"demo-v1"')

    with pytest.raises(ValidationError, match="hint_prompt"):
        load_settings(path)
    load_templates.cache_clear()


def test_draft_reports_must_show_a_whole_expected_output(tmp_path: Path) -> None:
    # The draft agent stores a reported output as a hidden case's expected output.
    path = write_config(tmp_path, output_max_chars="500")

    with pytest.raises(ValidationError, match="output_max_chars"):
        load_settings(path)


@pytest.mark.parametrize(
    ("replacements", "message"),
    [
        ({"visible_counts": "[2, 7]"}, "smallest test count"),
        ({"test_counts": "[0, 8]"}, "at least 1"),
        ({"visible_counts": "[-1]"}, "at least 0"),
    ],
)
def test_ai_test_counts_must_be_usable_together(
    tmp_path: Path, replacements: dict[str, str], message: str
) -> None:
    path = write_config(tmp_path, **replacements)

    with pytest.raises(ValidationError, match=message):
        load_settings(path)
