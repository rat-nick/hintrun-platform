from pathlib import Path

import pytest

from hintrun.tracebacks import (
    build_stopped_message,
    clean_error_message,
    error_line,
    is_own_note,
    names_a_line,
)

SANDBOX_TRACEBACK = """Traceback (most recent call last):
  File "/tmp/hintrun-case-2nsqnyn1/solution.py", line 1, in <module>
    while true:
          ^^^^
NameError: name 'true' is not defined. Did you mean: 'True'?
"""


def test_sandbox_path_becomes_the_file_name() -> None:
    cleaned = clean_error_message(SANDBOX_TRACEBACK)

    assert 'File "solution.py", line 1, in <module>' in cleaned
    assert "hintrun-case" not in cleaned


def test_a_flask_apps_path_becomes_app_py() -> None:
    # FR-73: the Flask profile's source file is app.py.
    cleaned = clean_error_message(SANDBOX_TRACEBACK.replace("solution.py", "app.py"))

    assert 'File "app.py", line 1, in <module>' in cleaned
    assert "hintrun-case" not in cleaned


def test_the_same_error_in_two_cases_cleans_to_the_same_text() -> None:
    other_case = SANDBOX_TRACEBACK.replace("2nsqnyn1", "ohsjn3ll")

    assert clean_error_message(SANDBOX_TRACEBACK) == clean_error_message(other_case)


def test_error_lines_and_caret_are_kept() -> None:
    cleaned = clean_error_message(SANDBOX_TRACEBACK)

    assert "    while true:\n          ^^^^" in cleaned
    assert cleaned.endswith("Did you mean: 'True'?")


def test_syntax_error_path_is_cleaned_too() -> None:
    stderr = (
        '  File "/tmp/hintrun-case-abc/solution.py", line 2\n'
        "    print(x\n"
        "         ^\n"
        "SyntaxError: '(' was never closed\n"
    )

    assert clean_error_message(stderr).startswith('File "solution.py", line 2')


def test_a_path_the_student_wrote_is_left_alone() -> None:
    # Only the sandbox's own temp dir is rewritten, not any path in an error message.
    stderr = (
        "FileNotFoundError: [Errno 2] No such file or directory: '/home/ana/data.txt'"
    )

    assert clean_error_message(stderr) == stderr


# --- FR-55: assembler and linker messages ---------------------------------------------

from hintrun.tracebacks import CrashNotes, exit_message


def test_an_assembler_error_points_at_the_students_line() -> None:
    stderr = "/build/solution.asm:6: error: parser: instruction expected\n"

    assert clean_error_message(stderr) == "red 6: error: parser: instruction expected"


def test_a_linker_error_points_at_the_line_without_container_paths() -> None:
    stderr = (
        "/usr/bin/ld: /build/program.o: in function `main':\n"
        "/build/solution.asm:6:(.text+0x1): undefined reference to `foo'\n"
        "collect2: error: ld returned 1 exit status\n"
    )

    assert clean_error_message(stderr) == (
        "ld: in function `main':\nred 6: undefined reference to `foo'"
    )


def test_a_reference_from_the_data_section_reads_without_paths() -> None:
    # Reproduced in the nasm image: `extern foo` and `ptr dd foo` in section .data.
    stderr = (
        "/build/solution.asm:5: warning: `ptr' is not a NASM keyword [-w+ptr]\n"
        "/usr/bin/ld: /build/program.o:(.data+0x0): undefined reference to `foo'\n"
        "collect2: error: ld returned 1 exit status\n"
    )

    assert clean_error_message(stderr) == (
        "red 5: warning: `ptr' is not a NASM keyword [-w+ptr]\n"
        "ld: undefined reference to `foo'"
    )


def test_a_missing_cmain_reads_without_paths() -> None:
    stderr = (
        "/usr/bin/ld: /usr/lib/gcc/x86_64-linux-gnu/14/../../../../lib32/crt1.o: "
        "in function `__wrap_main':\n"
        "(.text+0x2e): undefined reference to `main'\n"
        "collect2: error: ld returned 1 exit status\n"
    )

    cleaned = clean_error_message(stderr)

    assert cleaned == "ld: in function `__wrap_main':\nundefined reference to `main'"


def test_a_note_about_an_io_inc_macro_names_only_the_file() -> None:
    stderr = "/opt/sasm/include/io.inc:240: ... from macro `PRINT_DEC' defined here\n"

    assert clean_error_message(stderr).startswith("io.inc:240:")


@pytest.mark.parametrize(
    ("exit_code", "expected"),
    [
        (0, None),
        (None, None),
        (3, "Program je završio rad sa izlaznim kodom 3 umesto 0."),
        (-15, "Program je prekinut signalom SIGTERM."),
        (-200, "Program je prekinut signalom 200."),
    ],
)
def test_exit_message(exit_code: int | None, expected: str | None) -> None:
    assert exit_message(exit_code, "", "") == expected


@pytest.mark.parametrize(
    ("crash_notes", "example"),
    [
        ("", ""),
        ("assembly", " (na primer skok usred podataka)"),
        (
            "c",
            (
                " (na primer kraj funkcije koja treba da vrati vrednost, a nema return, "
                "ili deljenje brojem koji je tu uvek nula)"
            ),
        ),
    ],
)
def test_the_sigill_line_names_the_languages_usual_causes(
    crash_notes: CrashNotes, example: str
) -> None:
    # Ticket 070: in C a division by a constant zero is a trap too, and a NASM student
    # was told about C++ functions.
    assert exit_message(-4, "", crash_notes) == (
        "Program je prekinut signalom SIGILL: nedozvoljena instrukcija: procesor je "
        f"naišao na nešto što nije instrukcija{example}."
    )


def test_an_uncaught_cpp_exception_is_named_in_the_abort_line() -> None:
    # FR-83: the C++ runtime says which exception nobody caught, then aborts.
    stderr = (
        "terminate called after throwing an instance of 'std::out_of_range'\n"
        "  what():  vector::_M_range_check: __n (which is 5) >= this->size() "
        "(which is 3)\n"
    )

    assert exit_message(-6, stderr, "c") == (
        "Program je prekinut signalom SIGABRT: izuzetak std::out_of_range je bačen, "
        "a nijedan try/catch ga nije uhvatio."
    )
    assert exit_message(-6, "", "c") == (
        "Program je prekinut signalom SIGABRT: program je sam prekinuo rad (abort)."
    )


# --- FR-83: gcc and g++ messages (sandbox/gcc-build.sh) ------------------------------


def test_a_missing_windows_header_points_at_the_students_line() -> None:
    stderr = (
        "/build/solution.c:2: fatal error: conio.h: No such file or directory\n"
        "    2 | #include <conio.h>\n"
        "      |          ^~~~~~~~~\n"
        "compilation terminated.\n"
    )

    assert clean_error_message(stderr) == (
        "red 2: fatal error: conio.h: No such file or directory\n"
        "    2 | #include <conio.h>\n"
        "      |          ^~~~~~~~~\n"
        "compilation terminated."
    )


def test_a_message_about_the_whole_file_drops_its_path() -> None:
    stderr = (
        "/build/solution.cpp: In function 'int main()':\n"
        "/build/solution.cpp:4: error: expected ',' or ';' before 'std'\n"
    )

    assert clean_error_message(stderr) == (
        "In function 'int main()':\nred 4: error: expected ',' or ';' before 'std'"
    )


def test_a_template_error_names_library_headers_without_their_paths() -> None:
    stderr = (
        "/build/solution.cpp:6:   required from here\n"
        "/usr/include/c++/14/bits/predefined_ops.h:45: error: no match for "
        "'operator<' (operand types are 'P' and 'P')\n"
        "/usr/include/x86_64-linux-gnu/c++/14/bits/stdc++.h:127: note: here\n"
        "/usr/lib/gcc/x86_64-linux-gnu/14/include/stddef.h:1: note: there\n"
        "/usr/include/x86_64-linux-gnu/bits/stdio2.h:86: note: and here\n"
    )

    assert clean_error_message(stderr) == (
        "red 6:   required from here\n"
        "bits/predefined_ops.h:45: error: no match for 'operator<' (operand types are "
        "'P' and 'P')\n"
        "bits/stdc++.h:127: note: here\n"
        "stddef.h:1: note: there\n"
        "bits/stdio2.h:86: note: and here"
    )


def test_an_undefined_function_without_debug_lines_names_no_object_file() -> None:
    stderr = (
        "/usr/bin/ld: /build/ccGgy9IE.o: in function `main':\n"
        "solution.c:(.text.startup+0xa): undefined reference to `foo'\n"
        "collect2: error: ld returned 1 exit status\n"
    )

    assert clean_error_message(stderr) == (
        "ld: in function `main':\nundefined reference to `foo'"
    )


def test_colour_codes_are_removed() -> None:
    stderr = (
        "\x1b[01m\x1b[K/build/solution.c:3:\x1b[m\x1b[K \x1b[01;31merror:\x1b[m x\n"
    )

    assert clean_error_message(stderr) == "red 3: error: x"


def test_a_build_message_names_a_line_only_with_red_n() -> None:
    assert names_a_line("red 2: fatal error: conio.h: No such file or directory")
    assert names_a_line("In function 'int main()':\nred 6: error: expected ';'")
    assert not names_a_line("ld: in function `main':\nundefined reference to `getch'")
    assert not names_a_line(build_stopped_message("memory"))


def test_the_gcc_builds_memory_line_is_hintruns_own() -> None:
    # gcc-build.sh prints this line itself when the kernel kills the compiler; the page
    # must treat it as hintrun's note, not as the compiler's message.
    script = (Path(__file__).parent.parent / "sandbox" / "gcc-build.sh").read_text()

    assert f'echo "{build_stopped_message("memory")}" >&2' in script
    assert is_own_note(build_stopped_message("memory"))


def test_error_line_of_a_python_traceback_is_the_last_frame_in_the_students_file() -> (
    None
):
    text = (
        "Traceback (most recent call last):\n"
        '  File "solution.py", line 9, in <module>\n    f()\n'
        '  File "solution.py", line 4, in f\n    g()\n'
        '  File "/usr/lib/python3.12/json/__init__.py", line 7, in g\n'
        "ValueError: x\n"
    )

    assert error_line(text) == 4


def test_error_line_of_a_syntax_error_and_of_a_build_message() -> None:
    assert error_line('  File "solution.py", line 3\n    x = (\nSyntaxError: ...') == 3
    assert error_line("red 2: fatal error: conio.h: No such file or directory") == 2
    assert error_line("red 6: error: symbol `x' undefined") == 6


def test_error_line_is_none_when_the_message_names_no_line() -> None:
    assert error_line("undefined reference to `foo'") is None
    assert error_line("Program je prekinut signalom 11") is None
