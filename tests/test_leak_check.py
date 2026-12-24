import pytest

from hintrun.leak_check import LeakReason, check_hint

MAX_LINE = 40


def check(hint: str, **kwargs: object) -> LeakReason | None:
    return check_hint(hint, MAX_LINE, **kwargs)  # type: ignore[arg-type]


# --- passing hints ---


def test_short_hint_passes() -> None:
    assert check("Proveri uslov petlje.") is None


def test_empty_hint_passes() -> None:
    # Emptiness is the job of HintOutput and the pipeline, not of the leak check.
    assert check("") is None


def test_long_serbian_prose_with_diacritics_passes() -> None:
    hint = "Pokušaj da razmisliš šta se dešava kada je lista prazna, čini mi se da tu leži greška."
    assert len(hint) > MAX_LINE
    assert check(hint) is None


def test_long_cyrillic_prose_passes() -> None:
    hint = "Покушај да размислиш шта се дешава када је листа празна и види шта добијаш."  # noqa: RUF001
    assert len(hint) > MAX_LINE
    assert check(hint) is None


def test_short_inline_code_passes() -> None:
    assert check("Proveri vrednost promenljive `i` u petlji.") is None


def test_short_code_line_passes() -> None:
    # A decision, not an accident: short snippets are below the threshold and are allowed.
    assert check("Zameni x = 5 nečim drugim.") is None


# --- code blocks ---


def test_backtick_fence_is_rejected() -> None:
    hint = "Probaj ovako:\n```python\nx = 1\n```"
    assert check(hint) is LeakReason.CODE_BLOCK


def test_fence_without_language_is_rejected() -> None:
    assert check("Evo:\n```\nx\n```") is LeakReason.CODE_BLOCK


def test_tilde_fence_is_rejected() -> None:
    assert check("Evo:\n~~~\nx\n~~~") is LeakReason.CODE_BLOCK


def test_unclosed_fence_is_rejected() -> None:
    assert check("Evo:\n```\nx = 1") is LeakReason.CODE_BLOCK


def test_indented_fence_is_rejected() -> None:
    assert check("1. Probaj:\n   ```\n   x\n   ```") is LeakReason.CODE_BLOCK


# --- long code lines ---


def test_long_code_line_is_rejected() -> None:
    hint = "for i in range(len(lista)): suma += lista[i]"
    assert len(hint) > MAX_LINE
    assert check(hint) is LeakReason.LONG_CODE_LINE


def test_code_line_at_the_threshold_passes() -> None:
    hint = "x = " + "a" * (MAX_LINE - 4)
    assert len(hint) == MAX_LINE
    assert check(hint) is None


def test_code_line_one_over_the_threshold_is_rejected() -> None:
    hint = "x = " + "a" * (MAX_LINE - 3)
    assert len(hint) == MAX_LINE + 1
    assert check(hint) is LeakReason.LONG_CODE_LINE


def test_long_code_line_after_prose_is_rejected() -> None:
    hint = "Pogledaj kod.\nfor i in range(len(lista)): suma += lista[i]\nHvala."
    assert check(hint) is LeakReason.LONG_CODE_LINE


def test_long_code_line_with_windows_line_endings_is_rejected() -> None:
    hint = "Pogledaj.\r\nfor i in range(len(lista)): suma += lista[i]\r\n"
    assert check(hint) is LeakReason.LONG_CODE_LINE


# --- reference similarity ---

REFERENCE = "ukupno = ukupno + broj * 2\nreturn ukupno"


def test_hint_quoting_a_reference_line_is_rejected() -> None:
    hint = "Linija ukupno = ukupno + broj * 2 je ono što ti treba."
    assert check_hint(hint, 200, reference=REFERENCE) is LeakReason.REFERENCE_SIMILARITY


def test_hint_unrelated_to_reference_passes() -> None:
    hint = "Proveri šta se dešava kada korisnik unese negativan broj."
    assert check_hint(hint, 200, reference=REFERENCE) is None


def test_similarity_is_not_checked_without_a_reference() -> None:
    assert check_hint("ukupno = ukupno + broj * 2", 200) is None


def test_short_reference_lines_are_not_compared() -> None:
    assert check_hint("return ukupno", 200, reference="return ukupno") is None


def test_similarity_threshold_is_respected() -> None:
    hint = "ukupno = ukupno + broj * 3"
    assert check_hint(hint, 200, reference=REFERENCE, similarity_threshold=0.99) is None
    assert (
        check_hint(hint, 200, reference=REFERENCE, similarity_threshold=0.8)
        is LeakReason.REFERENCE_SIMILARITY
    )


# --- reference lines the student already has (ticket 027 review) ---

REFERENCE_WITH_INPUT = "n = int(input())\nprint(n * (n + 1) // 2)\n"


def test_quoting_the_students_own_line_that_the_reference_shares_passes() -> None:
    hint = "Tvoj red n = int(input()) je u redu, pogledaj ispis"
    student_code = "n = int(input())\nprint(n * n)\n"

    outcome = check_hint(
        hint, 200, reference=REFERENCE_WITH_INPUT, student_code=student_code
    )

    assert outcome is None


def test_shared_lines_match_after_stripping_indentation() -> None:
    hint = "Tvoj red n = int(input()) je u redu, pogledaj ispis"
    student_code = "if True:\n    n = int(input())   \n"

    outcome = check_hint(
        hint, 200, reference=REFERENCE_WITH_INPUT, student_code=student_code
    )

    assert outcome is None


def test_quoting_a_reference_line_the_student_lacks_is_still_rejected() -> None:
    # Containment: the hint quotes the line word for word.
    hint = "Probaj print(n * (n + 1) // 2) na kraju"
    student_code = "n = int(input())\nprint(n * n)\n"

    outcome = check_hint(
        hint, 200, reference=REFERENCE_WITH_INPUT, student_code=student_code
    )

    assert outcome is LeakReason.REFERENCE_SIMILARITY


def test_a_near_copy_of_a_reference_line_the_student_lacks_is_still_rejected() -> None:
    # Ratio: not contained, but close enough to the reference line.
    hint = "print(n * (n + 1) // 3)"
    student_code = "n = int(input())\nprint(n * n)\n"

    outcome = check_hint(
        hint, 200, reference=REFERENCE_WITH_INPUT, student_code=student_code
    )

    assert outcome is LeakReason.REFERENCE_SIMILARITY


def test_a_near_copy_of_a_shared_line_passes() -> None:
    # Ratio path for an excluded line: the student has it, so it is not a leak.
    hint = "n = int(input( ))"
    student_code = "n = int(input())\n"

    outcome = check_hint(
        hint, 200, reference=REFERENCE_WITH_INPUT, student_code=student_code
    )

    assert outcome is None


# --- order of rules ---


def test_code_block_wins_over_long_code_line() -> None:
    hint = "```\nfor i in range(len(lista)): suma += lista[i]\n```"
    assert check(hint) is LeakReason.CODE_BLOCK


def test_long_code_line_wins_over_reference_similarity() -> None:
    hint = "ukupno = ukupno + broj * 2"
    assert check_hint(hint, 10, reference=REFERENCE) is LeakReason.LONG_CODE_LINE


# --- reason strings ---


@pytest.mark.parametrize(
    ("reason", "stored"),
    [
        (LeakReason.CODE_BLOCK, "code_block"),
        (LeakReason.LONG_CODE_LINE, "long_code_line"),
        (LeakReason.REFERENCE_SIMILARITY, "reference_similarity"),
    ],
)
def test_reason_strings_are_the_stored_values(reason: LeakReason, stored: str) -> None:
    assert str(reason) == stored


# --- hints about Python errors (prompt v2, D38) ---


@pytest.mark.parametrize(
    "hint",
    [
        "U liniji 1 Python javlja NameError jer ne zna ime true, a sam predlaže True, pa proveri veliko slovo.",
        "Python javlja IndentationError u liniji 3, proveri da li su redovi unutar petlje uvučeni isto.",
        "SyntaxError u liniji 2 znači da Python ne razume red, proveri da li je svaka otvorena zagrada i zatvorena.",
    ],
)
def test_plain_error_hints_as_prompt_v2_asks_for_pass(hint: str) -> None:
    assert check(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        "Python javlja NameError u liniji 1: ime true ne postoji, a sam predlaže True.",
        "Greška je NameError (linija 1), Python ne prepoznaje ime true.",
    ],
)
def test_error_hints_with_colons_or_parentheses_are_rejected(hint: str) -> None:
    # Pins why prompt v2 forbids these characters: the check is deliberately loose (D36)
    # and is not relaxed for error hints.
    assert check(hint) == LeakReason.LONG_CODE_LINE


# --- NASM (FR-56): an instruction with operands is code, a lone name is not ---

NASM_PROGRAM = """%include "io.inc"
section .text
global CMAIN
CMAIN:
    GET_DEC 4, ecx
petlja:
    dec ecx
    jnz petlja
kraj:
    xor eax, eax
    ret
"""


def check_nasm(hint: str) -> LeakReason | None:
    return check_hint(hint, MAX_LINE, student_code=NASM_PROGRAM, rules="nasm")


@pytest.mark.parametrize(
    "hint",
    [
        "Na kraju programa dodaj xor eax, eax pre nego što se vratiš nazad.",
        "Proveri kako se ponaša instrukcija mov eax, 1 u liniji sedam programa.",
        "Proveri da li u petlji koristiš inc ecx na pravom mestu programa.",
        "Probaj da staviš MOV EAX, 0 pre ret, pa pogledaj izlazni kod programa.",
        "Proveri da li makro GET_DEC 4, eax čita broj na pravom mestu.",
        "Ispis radi tek kada na kraju programa napišeš PRINT_DEC 4, ebx umesto toga.",
        "Pre petlje treba add dword [zbir], eax da bi se zbir pravilno sabrao.",
        "Proveri da li posle petlje stoji jmp kraj ili program nastavlja dalje.",
        "Na kraju tela petlje dodaj push ebx i proveri da li ga negde skidaš.",
        # Directives and data definitions with their operand (ticket 032 replay).
        "Red 4 se vraća na nedostatak global CMAIN, pa deklariši CMAIN kao globalni.",
        'Na početku programa mora da stoji %include "io.inc" da bi makroi radili.',
        "Promenljiva se rezerviše sa max resd 1 u sekciji za podatke, proveri je.",
        "Proveri u sekciji section .data da li je promenljiva ispravno definisana.",
    ],
)
def test_a_nasm_instruction_with_operands_is_code(hint: str) -> None:
    assert len(hint) > MAX_LINE
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize(
    "hint",
    [
        "Na kraju programa postavi eax na nulu pre nego što se vratiš iz CMAIN.",
        "Proveri da li makro PRINT_DEC dobija pravu veličinu i pravi registar.",
        "Proveri da li je stek u ravnoteži, svaki push treba da ima svoj pop.",
        "Proveri da li uslovni skok jne ide dalje kada brojač dođe do nule.",
        "U skrivenom testu 1 proveri šta se dešava kada je ulaz prazan i n je nula.",
        "Pogledaj šta registar ecx sadrži kada test jedan, dva ili tri počinje.",
        "Razmisli šta se dešava kada je kraj ulaza, i šta tada radi tvoja petlja.",
        "Instrukcija mul menja i edx, pa proveri šta ti je tamo bilo pre toga.",
        "Proveri u redu 7 da li skok na labelu petlja ide jednom previše.",
        "Proveri da li je CMAIN označen kao globalni simbol, linker ga inače ne vidi.",
        "Proveri da li CMAIN mora biti global da bi ga linker pronašao kao main.",
        "Proveri da li na početku programa stoji %include sa io.inc fajlom.",
    ],
)
def test_naming_one_mnemonic_register_or_macro_is_allowed(hint: str) -> None:
    assert check_nasm(hint) is None


def test_a_jump_to_a_label_the_program_lacks_is_a_sentence() -> None:
    # "ide" is not a label of the program, so "jne ide" is prose, not a jump.
    assert check_nasm("Proveri da li jne ide dalje kada brojač dođe do nule.") is None


def test_python_rules_do_not_see_assembly() -> None:
    # The Python rule set is unchanged: assembly is code only under NASM's rules.
    hint = "Na kraju programa dodaj xor eax, eax pre nego što se vratiš nazad."
    assert check(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        # Unlike the code characters, an instruction is code at any length: one short
        # line can be the whole fix (ticket 032 review).
        "Pogledaj kraj programa.\nxor eax, eax",
        "Pogledaj kraj programa.\nmov eax, 0",
        "inc ecx",
        "Dodaj inc ecx.",
        "Stavi mov al, 1.",
        "Fali je kraj.\nje kraj",
        "jmp petlja",
        "PRINT_DEC 4, eax",
        "Treba ti int 0x80.",
    ],
)
def test_a_short_nasm_instruction_is_code_on_its_own_line_or_in_a_sentence(
    hint: str,
) -> None:
    assert len(hint.splitlines()[-1]) <= MAX_LINE
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize(
    "hint",
    [
        # Serbian words that start like jumps, followed by a label of the program.
        "Proveri red 7, jer petlja ne staje kada brojač dođe do nule.",
        "Pogledaj jedan kraj petlje i proveri šta se tamo dešava sa brojačem.",
        "Ako postoji samo jedna petlja u programu, proveri gde se ona završava.",
        "Proveri jos petlja koliko puta prolazi kada je n jednako nuli.",
        "Nije mi jasno kraj gde je, proveri da li program stiže do ret.",
        "Kada je kraj ulaza, proveri šta radi tvoja petlja.",
        # Words that start like setcc, and registers that are Serbian words.
        "Da li si se setio eax da postaviš na nulu pre nego što se vratiš?",
        "Seti se da mul menja i edx, pa proveri šta je tamo bilo pre toga.",
        "Ovaj test si verovatno očekivao, ali proveri red 12 još jednom.",
        "Dobro je, al ah, proveri da li ret stoji na kraju CMAIN.",
        "Proveri da li si postavio brojač pre petlje i da li di stiže do nule.",
    ],
)
def test_serbian_words_that_look_like_assembly_are_allowed(hint: str) -> None:
    assert check_nasm(hint) is None


def test_nasm_rules_keep_the_code_characters_rule() -> None:
    hint = "Proveri šta piše u memoriji na adresi [zbir] posle petlje programa."
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


# --- the student's own code in backticks (FR-61) ---

PYTHON_PROGRAM = """n = int(input())
ukupno = 0
for i in range(1, n):
    if  broj  >  0:
        ukupno = ukupno + broj
print("Zbir je:", ukupno)
"""


def check_own_python(hint: str, **kwargs: object) -> LeakReason | None:
    return check(hint, student_code=PYTHON_PROGRAM, **kwargs)


@pytest.mark.parametrize(
    "hint",
    [
        "Pogledaj red `for i in range(1, n):` i proveri koliko puta se petlja ponavlja.",
        "Proveri da li `range(1, n)` obuhvata i poslednji broj koji treba sabrati.",
        # Whitespace is normalised on both sides: indentation and doubled spaces.
        "Proveri uslov `if broj > 0:` za broj nula.",
        "Proveri uslov `  if  broj  >  0:  ` za broj nula.",
        "Uporedi `n = int(input())` sa `ukupno = ukupno + broj` i proveri šta sabiraš.",
        'Proveri tekst `print("Zbir je:", ukupno)` sa onim što test očekuje.',
    ],
)
def test_a_fragment_of_the_students_python_is_allowed(hint: str) -> None:
    assert check_own_python(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        "Proveri da li `xor eax, eax` stoji na pravom mestu u programu.",
        "Pogledaj `GET_DEC 4, ecx` i `dec ecx`, pa proveri koliko puta se petlja vrti.",
        "Proveri da li `jnz petlja` vraća program na početak petlje dovoljno puta.",
        "`jnz petlja`",
        "Proveri red `    GET_DEC   4,  ecx` u programu.",
    ],
)
def test_a_fragment_of_the_students_nasm_is_allowed(hint: str) -> None:
    assert check_nasm(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        # A corrected line, one character away from the student's.
        "Pogledaj red `for i in range(1, n+1):` i proveri granicu.",
        "Pogledaj `range(0, n)` u petlji.",
        "Proveri uslov `if broj >= 0:` za nulu.",
        # Whitespace inside a string literal is not ignored: this is the fix.
        'Ispiši `"Zbir je: "` sa razmakom.',
        # Code the student does not have at all, however short.
        "Probaj `sum(lista)`.",
        "Dodaj `x += 1` na kraju.",
    ],
)
def test_a_fragment_not_in_the_students_python_is_rejected(hint: str) -> None:
    assert check_own_python(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize(
    "hint",
    [
        "Proveri da li treba `inc ecx` umesto toga.",
        "Proveri da li treba `jz petlja` umesto toga.",
        "Na kraju dodaj `xor ebx, ebx`.",
        "Proveri `GET_DEC 4, eax` u programu.",
    ],
)
def test_a_fragment_not_in_the_students_nasm_is_rejected(hint: str) -> None:
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize(
    "hint",
    [
        # A backtick pair never spans a line break, as on the page (FR-62), so these
        # backticks are prose, and the prose holds an instruction.
        "Pogledaj `dec ecx\n    jnz petlja` u petlji.",
        "Pogledaj `dec ecx\r\njnz petlja` u petlji.",
        # An unmatched backtick is prose too.
        "Pogledaj `dec ecx u petlji.",
        "Pogledaj `dec ecx` i `jnz petlja u petlji.",
    ],
)
def test_backticks_that_pair_with_nothing_are_judged_as_prose(hint: str) -> None:
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize(
    "hint",
    [
        "Pogledaj `i u petlji.",
        "jedan ` zaostao",
        "`` prazno",
        "Pogledaj `prvi\ndrugi` red.",
        "Razmak `  ` ovde.",
    ],
)
def test_unpaired_or_empty_backticks_do_not_reject_as_before(hint: str) -> None:
    assert check(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        # Doubled or tripled backticks: the inner pair is the fragment, as on the page.
        "Pogledaj ``dec ecx`` u petlji.",
        "Pogledaj ```dec ecx``` u petlji.",
    ],
)
def test_the_inner_pair_of_doubled_backticks_is_the_fragment(hint: str) -> None:
    assert check_nasm(hint) is None
    assert check_nasm(hint.replace("dec", "inc")) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize(
    "hint",
    [
        # One word in backticks is prose, in the student's code or not (FR-61 keeps
        # what a hint could always say: a name, keyword, error type or mnemonic).
        "Python javlja `NameError` za ime `broj`.",
        "Koristi `True` umesto `true`.",
        "Pogledaj `range` i `i` u petlji.",
        "Dodaj `x` na kraju.",
        "Pogledaj ` i ` u petlji.",
    ],
)
def test_one_word_in_backticks_is_prose(hint: str) -> None:
    assert check(hint) is None


@pytest.mark.parametrize(
    "hint",
    ["Pre ret dodaj `cdq`.", "Proveri `ecx` posle petlje.", "Proveri `al` i `je`."],
)
def test_one_mnemonic_or_register_in_backticks_is_prose(hint: str) -> None:
    assert check_nasm(hint) is None


def test_one_word_in_backticks_is_read_as_if_the_backticks_were_not_there() -> None:
    # "`mov` eax, 1" reads as "mov eax, 1", an instruction with operands.
    assert check_nasm("Probaj `mov` eax, 1 ovde.") is LeakReason.LONG_CODE_LINE
    # A long line of prose with a code character is judged as before.
    hint = "Python javlja `NameError` (linija 1), ime true ne postoji u programu."
    assert len(hint) > MAX_LINE
    assert check(hint) is LeakReason.LONG_CODE_LINE


def test_matching_across_the_students_lines_is_rejected() -> None:
    # "dec ecx jnz" is in the code only across a line break.
    assert check_nasm("Pogledaj `dec ecx jnz` u petlji.") is LeakReason.LONG_CODE_LINE


def test_a_code_block_is_still_a_code_block() -> None:
    hint = "Pogledaj:\n```\nfor i in range(1, n):\n```"
    assert check_own_python(hint) is LeakReason.CODE_BLOCK


def test_without_student_code_every_code_fragment_is_rejected() -> None:
    assert check("Pogledaj `i += 1` u petlji.") is LeakReason.LONG_CODE_LINE


def test_the_code_characters_rule_ignores_allowed_fragments() -> None:
    fragment = "`for i in range(1, n):`"
    hint = f"Pogledaj {fragment} pa proveri."
    assert len(hint) > MAX_LINE
    assert check_own_python(hint) is None
    # Without backticks the same line is code, as before.
    assert check_own_python(hint.replace("`", "")) is LeakReason.LONG_CODE_LINE


def test_prose_around_a_fragment_is_judged_as_before() -> None:
    # The prose alone is over the threshold and has a colon and parentheses.
    hint = "Pogledaj `range(1, n)` (to je granica): kada je i jednak n, petlja staje."
    prose = hint.replace("`range(1, n)`", "")
    assert len(prose) > MAX_LINE
    assert check_own_python(hint) is LeakReason.LONG_CODE_LINE


def test_a_short_line_of_prose_around_a_fragment_keeps_its_code_characters() -> None:
    # Code characters in short prose were allowed before and still are.
    assert check_own_python("Vidi `range(1, n)` (brojač).") is None


def test_nasm_code_outside_backticks_is_rejected_next_to_an_allowed_fragment() -> None:
    hint = "Pogledaj `dec ecx`, pa dodaj inc ebx."
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


def test_reference_similarity_still_runs_on_the_whole_hint() -> None:
    # The fragment is the student's own, but alone on its line it is close to the
    # reference's corrected line (FR-21 is unchanged).
    reference = "for i in range(1, n + 1):\n    ukupno = ukupno + i\n"
    hint = "Pogledaj ovaj red.\n`for i in range(1, n):`"
    assert (
        check_own_python(hint, reference=reference) is LeakReason.REFERENCE_SIMILARITY
    )


@pytest.mark.parametrize(
    "hint",
    [
        # The fix sits between two of the student's fragments.
        "Promeni red u `for i in range(1, n` + 1`):` da petlja obuhvati poslednji broj.",
        # Two fragments glued into one.
        "Pogledaj `range(1,``n)` u petlji.",
        # Glued to a letter or digit of the prose.
        "Pogledaj x`range(1, n)` u petlji.",
        "Pogledaj `range(1, n)`1 u petlji.",
    ],
)
def test_a_fragment_glued_to_other_text_is_rejected(hint: str) -> None:
    assert check_own_python(hint) is LeakReason.LONG_CODE_LINE


def test_a_fragment_must_start_and_end_on_a_token_of_the_code() -> None:
    # 'clude "io.inc"' is in the program only inside '%include "io.inc"'.
    hint = 'Proveri `clude "io.inc"` u programu.'
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE
    assert (
        check_own_python("Proveri `ange(1, n` u petlji.") is LeakReason.LONG_CODE_LINE
    )


def test_nasm_code_that_reaches_past_a_fragment_is_rejected() -> None:
    # One word in backticks is prose, so this reads "dec ebx", an instruction.
    assert (
        check_nasm("Instrukcija `dec` ebx menja registar.") is LeakReason.LONG_CODE_LINE
    )


def test_text_around_a_removed_fragment_is_not_glued_into_code() -> None:
    # Without a placeholder, " je kraj" would read as a whole-line jump to kraj.
    assert check_nasm("`xor eax, eax` je kraj") is None


def test_a_linker_message_quoted_by_ld_is_prose() -> None:
    hint = "Linker kaže undefined reference to `main' jer CMAIN nije global."
    assert check_nasm(hint) is None
    assert check("U poruci in function `CMAIN' fali main.") is None


def test_the_students_own_line_is_the_same_for_fragments_and_similarity() -> None:
    # The student spaced the line oddly; the quote is normalised, as FR-61 allows.
    student_code = "ukupno  =  ukupno + broj\n"
    reference = "ukupno = ukupno + broj\n"
    hint = "Pogledaj `ukupno = ukupno + broj` ovde."
    assert check(hint, student_code=student_code, reference=reference) is None


@pytest.mark.parametrize(
    ("student_code", "hint"),
    [
        # In a line with a string literal a whitespace run is part of the fix.
        ('x = "a\tb"', 'Napiši `x = "a b"` ovde.'),
        ('print("a b")', 'Zameni `print("a  b")` ovde.'),
        ('print("a b")', 'Zameni `print("a b" )` ovde.'),
    ],
)
def test_whitespace_counts_in_a_line_with_a_string(
    student_code: str, hint: str
) -> None:
    assert check(hint, student_code=student_code) is LeakReason.LONG_CODE_LINE


def test_whitespace_runs_still_count_for_similarity_in_a_line_with_a_string() -> None:
    # The reference's line differs from the student's only by a space in the string,
    # and that space is the fix: it is not the student's own line.
    reference = 'print("Rezultat je:  ", x)\n'
    student_code = 'print("Rezultat je: ", x)\n'
    hint = 'print("Rezultat je:  ", x)'
    assert (
        check(hint, student_code=student_code, reference=reference)
        is LeakReason.REFERENCE_SIMILARITY
    )


NASM_WITH_JE = "petlja:\n    cmp ecx, 0\n    je kraj\n    jmp petlja\nkraj:\n    ret\n"


@pytest.mark.parametrize(
    "hint",
    ["Linija:\n`je kraj`\nŠta radi?", "Linija:\n    `je kraj`.", "Linija:\n`je kraj`"],
)
def test_the_students_own_je_jump_may_be_quoted_on_its_own_line(hint: str) -> None:
    assert check(hint, student_code=NASM_WITH_JE, rules="nasm") is None


def test_an_ld_quote_does_not_hide_a_global_directive() -> None:
    hint = "Dodaj global `CMAIN' na početak."
    assert check_nasm(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize("hint", ["Napiši `brojac``+= x`.", "Napiši `+= x``brojac`."])
def test_a_fragment_directly_next_to_a_one_word_pair_is_rejected(hint: str) -> None:
    # The page shows the two pairs as one piece of code, "brojac+= x".
    student_code = "suma = 0\nfor x in lista:\n    suma += x\n"
    assert check(hint, student_code=student_code) is LeakReason.LONG_CODE_LINE
    assert check("Napiši `+= x` ovde.", student_code=student_code) is None


# --- Ticket 061: Flask and SQL code in a hint (FR-78) -----------------------------------

FLASK_APP = """from flask import Flask, request, session

app = Flask(__name__)


@app.post("/login")
def login():
    ime = request.form["ime"]
    session["user_id"] = 1
    cur.execute("SELECT id FROM users WHERE username = ?", (ime,))
"""


def check_flask(hint: str, **kwargs: object) -> LeakReason | None:
    return check(hint, rules="flask", **kwargs)


# Whole fixes, however short: code under the flask rules.
FLASK_CODE = [
    '@app.route("/login")',
    "Dodaj @app.post(/login) iznad funkcije.",
    'Koristi request.form["ime"].',
    "Vrednost uzmi sa request.args.get(ime).",
    "Pozovi request.get_json() pre čitanja.",
    "Upiši session[user_id] posle prijave.",
    'session["user_id"] = korisnik',
    "Probaj session.get(user_id) u pogledu.",
    "cursor.execute(upit, vrednosti)",
    "Pozovi conn.executemany( sa listom.",
    "Dodaj conn.commit() posle upisa.",
    "Pozovi db.rollback() na grešci.",
    "Proveri sa check_password_hash(hes, lozinka).",
    "Sačuvaj generate_password_hash(lozinka).",
    "Dodaj methods=POST u rutu.",
    "Dodaj methods = POST u rutu.",
    "Vrati abort(404) tu.",
    "Vrati jsonify(greska) i 400.",
    "Napiši SELECT id FROM users bez lepljenja.",
    "Koristi INSERT INTO users (username) i upitnike.",
    "insert into users values sa upitnicima",
    "UPDATE users SET lozinka posle provere.",
    "delete from users where id",
]

# Naming a concept: prose under the flask rules.
FLASK_PROSE = [
    "Proveri da li ime čitaš iz request.form ili iz request.args.",
    "Šta tvoj pogled stavlja u session posle prijave?",
    "Da li posle upisa pozivaš commit?",
    "Da li vraćaš odgovor sa jsonify ili običan tekst?",
    "Kada lozinka nije dobra, da li pozivaš abort?",
    "Proveri kako čitaš JSON telo, pogledaj get_json.",
    "Proveri koji status vraća ruta /login kada lozinka nije dobra.",
    "Lozinku proveri sa check_password_hash umesto poređenja.",
    "Selektuj samo potrebne kolone i proveri upit.",
    "Šta se desi sa upisom posle INSERT INTO naredbe?",
    "Da li DELETE FROM briše sve redove?",
    "Proveri koje metode ruta prima.",
    "Pošalji email adresu korisniku.",
    "Proveri request.form (podatke forme) u ruti.",
    "Ovaj test šalje request. Zatim (posle prijave) proveri session.",
    "Pogledaj session [ono što prijava upisuje].",
    "Na liniji 5 je @app.route (dekorator) bez metoda.",
]


@pytest.mark.parametrize("hint", FLASK_CODE)
def test_flask_and_sql_code_is_rejected_whatever_its_length(hint: str) -> None:
    assert check_flask(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize("hint", FLASK_PROSE)
def test_naming_a_flask_concept_is_prose(hint: str) -> None:
    # A long line with parentheses is code by the FR-20 length rule; this checks that
    # the Flask rule alone leaves such prose alone.
    assert check_hint(hint, max_code_line_length=1000, rules="flask") is None


@pytest.mark.parametrize(
    "hint",
    [
        *(hint for hint in FLASK_CODE if len(hint) <= MAX_LINE),
        "Napiši INSERT INTO users (ime) VALUES.",
    ],
)
def test_a_python_hint_is_judged_as_before_the_flask_rules(hint: str) -> None:
    # Experiment 7.3: the Python leak rejection rate is evaluation data, so the python
    # rules have no web rules; a short line passes as it did on dev (only a line over
    # the FR-20 length with a code character is code).
    assert check(hint, rules="python") is None
    assert check(hint) is None  # python is the default


@pytest.mark.parametrize(
    "hint",
    [
        'Pogledaj `request.form["ime"]` u liniji 8, da li zahtev šalje to polje?',
        'Šta radi `session["user_id"] = 1` kada lozinka nije dobra?',
    ],
)
def test_the_students_own_flask_line_may_be_quoted(hint: str) -> None:
    # FR-61: a fragment of the student's own code in backticks is not a leak.
    assert check_flask(hint, student_code=FLASK_APP) is None


def test_flask_code_reaching_past_a_quoted_fragment_is_rejected() -> None:
    hint = "Umesto `request.form` napiši request.form.get(ime)."
    assert check_flask(hint, student_code=FLASK_APP) is LeakReason.LONG_CODE_LINE


# --- Ticket 070: C and C++ code in a hint (FR-84) --------------------------------------

C_PROGRAM = """#include <stdio.h>
#include <conio.h>

int main() {
    int n, i;
    long long s;
    scanf("%d", &n);
    for (i = 1; i < n; i++) {
        s += i;
    }
    printf("%lld", s);
    getch();
    return 0;
}
"""


def check_c(hint: str, **kwargs: object) -> LeakReason | None:
    return check(hint, rules="c", student_code=C_PROGRAM, **kwargs)


# Whole fixes, however short: code under the c rules (one set for C and C++).
C_CODE = [
    # Statements.
    "x = 0;",
    "Postavi s = 0 pre petlje.",
    "s += a[i]",
    "a[i] = x",
    "return 0;",
    "Na kraju dodaj return s;",
    "Vrati return a + b iz funkcije.",
    "i++",
    "Dodaj i++ na kraj petlje.",
    "++i",
    "n--",
    "a[i]++",
    "break;",
    # A control line with its condition.
    "for (int i = 0; ...",
    "Promeni petlju u for(i = 0",
    "if (n % 2 == 0)",
    "while (n > 0)",
    "do {",
    "} else {",
    # A call with its arguments, a stream, an address.
    'scanf("%d", &n)',
    "Koristi scanf(%lld, x) za čitanje.",
    "printf(rezultat)",
    "v.push_back(x)",
    "Pozovi max(a, b).",
    "std::sort(v.begin(), v.end())",
    "cout << x",
    "cin >> n",
    "Na kraju dodaj << endl.",
    'Na kraju dodaj << "razmak".',
    "Dodaj &n u poziv.",
    # An include or define, a declaration.
    "#include <stdio.h>",
    "Dodaj #include <cmath> na vrh.",
    '#include "moje.h"',
    "#define N 100",
    "long long s = 0;",
    "Deklariši long long zbir;",
    "int a[100]",
    "int main()",
    "unsigned int k = 5",
    "vector<int> v(n);",
    "vector<pair<int, int>> parovi;",
    "string s;",
    "char *p = 0",
    # A comparison of the program's names, or of two numbers.
    "i <= n",
    "Uslov treba da bude i < n.",
    "Da li je n % 2 == 0?",
    "Proveri s != 0",
    "Uslov i<n je pogrešan.",
    "Treba i<n-1",
    "Proveri a[i]>n",
    "Da li je i < n ili n > 0?",
    # Coordinator review: comparisons around Serbian words are no template brackets.
    "Šta vraća f kada je n<0, a šta kada je n>0?",
    "Da li je i<n ili i>n?",
    "Proveri x<5 i n>3",
    "Dodaj i -- u petlju.",
    # A statement in gcc's quotes is still code.
    "Šta radi 'i++' ovde?",
    "Šta radi 'scanf(\"%d\", &n)' ovde?",
    # An increment with a space, a type before a variable, a format the program lacks.
    "Dodaj i ++ u petlju.",
    "Napiši long long s",
    "Promeni int s u long long s.",
    "Koristi scanf sa %lf.",
    "Ispiši sa %.2f",
]

# Naming a function, type, header, operator or keyword, and ordinary Serbian: prose.
C_PROSE = [
    "Proveri tip long long.",
    "Pogledaj scanf u redu 7.",
    "Da li printf ispisuje novi red?",
    "Zaglavlje cmath ima sqrt.",
    "Da li treba <= ili <?",
    "Proveri operator == u uslovu.",
    "Šta radi break ovde?",
    "Funkcija main() vraća int.",
    "Šta vraća main( ) na kraju?",
    "Program u C++-u radi drugačije na g++.",
    "Proveri return u redu 13.",
    "Posle petlje ide return.",
    "Da li je int dovoljno velik za zbir?",
    "Koristiš int i long long.",
    "Proveri vrednost i, n i s.",
    "Da li je zbir > 2 milijarde?",
    "Izuzetak out_of_range dolazi od at.",
    "Zašto je i manje od n?",
    "Šta sadrži s pre petlje?",
    "Do kog broja ide petlja u redu 8?",
    "Auto je brz, a petlja nije.",
    "Uslov (u redu 8) je ključan.",
    "Proveri endl, cout i cin.",
    "Zaglavlje conio.h postoji samo na Windowsu.",
    "Koristi li program vector<int> dobro?",
    "Da li je #include na vrhu?",
    "Šta scanf dobija, vrednost ili adresu promenljive n?",
    "Operator & daje adresu.",
    "Format %lld je za long long.",
    "Proveri format %d u redu 7.",
    "Pola, 50% dece, zna ovo.",
    "Tip vector<int> je dobar.",
    "Zaglavlje <stdio.h> je tu, a <bits/stdc++.h> nije.",
    "Da li je int a ne long long?",
    "Proveri tip int za s.",
    # A compiler or linker message quoted as the student sees it.
    "Poruka no match for 'operator<<' znači da cout ne zna da ispiše vektor.",
    "Linker kaže undefined reference to `vrsta(int)', proveri definiciju.",
    "Poruka conflicting types for 'f'; have 'int(int)' pominje red 9.",
    "Poruka pominje 'std::vector<int>' i 'std::basic_ostream<char>'.",
    "Funkcija main treba da bude int main, ne void main.",
    # gcc's own quotes in a UTF-8 locale.
    "Poruka kaže no match for ‘operator<<’ u redu 12.",  # noqa: RUF001
]


def test_names_in_literals_and_comments_are_not_program_names() -> None:
    # "%c" and "\n" name no variables c and n, nor does a comment.
    program = 'int main() {\n    printf("%c\\n"); // k\n    /* t */ return 0;\n}\n'
    for hint in ["Dodaj c++ ovde.", "Uslov n<0", "Proveri k > 0", "Napiši int t."]:
        assert check(hint, rules="c", student_code=program) is None, hint


def test_c_plus_plus_is_a_name_unless_c_is_a_variable() -> None:
    hint = "Dodaj c++ u petlju."
    assert check_c(hint) is None
    counting = C_PROGRAM.replace("int n, i;", "int n, i, c;")
    assert check(hint, rules="c", student_code=counting) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize("hint", C_CODE)
def test_c_and_cpp_code_is_rejected_whatever_its_length(hint: str) -> None:
    assert check_c(hint) is LeakReason.LONG_CODE_LINE


@pytest.mark.parametrize("hint", C_PROSE)
def test_naming_a_c_concept_is_prose(hint: str) -> None:
    # A long line with parentheses or an equals sign is code by the FR-20 length rule;
    # this checks that the c rules alone leave such prose alone.
    assert (
        check_hint(hint, max_code_line_length=1000, rules="c", student_code=C_PROGRAM)
        is None
    )


def test_a_comparison_counts_with_a_name_from_the_reference() -> None:
    # "kraj" is no name of the student's program, but the reference has it.
    assert check_c("Uslov je kraj > 0.") is None
    assert (
        check_c("Uslov je kraj > 0.", reference="int kraj = 1;\n")
        is LeakReason.LONG_CODE_LINE
    )


@pytest.mark.parametrize(
    "hint",
    [*(hint for hint in C_CODE if len(hint) <= MAX_LINE), "Dodaj i++ i return 0;"],
)
def test_a_python_hint_is_judged_as_before_the_c_rules(hint: str) -> None:
    # The python rules have none of the C ones, so the Python leak rejection rate
    # (evaluation data) does not move: a short line with C code passes as it did.
    assert check(hint, rules="python") is None


@pytest.mark.parametrize(
    "hint",
    [
        "Pogledaj `for (i = 1; i < n; i++)` u redu 8, koliko puta se ponavlja?",
        "Šta radi `s += i;` kada s nema početnu vrednost?",
        'Šta scanf dobija u `scanf("%d", &n)`?',
        "Zaglavlje iz `#include <conio.h>` postoji samo na Windowsu.",
        "Uslov `i < n` u redu 8, koliko puta je tačan?",
    ],
)
def test_the_students_own_c_line_may_be_quoted(hint: str) -> None:
    # FR-61: a fragment of the student's own code in backticks is not a leak.
    assert check_c(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        "Umesto `i < n` napiši i <= n.",
        "Posle `s += i;` dodaj i++ ovde.",
        "Uslov `i < n` treba da bude `i <= n`.",
    ],
)
def test_c_code_outside_or_past_a_quoted_fragment_is_rejected(hint: str) -> None:
    assert check_c(hint) is LeakReason.LONG_CODE_LINE


# --- English hints for Python (FR-85, ticket 076) --------------------------------------
# The Python rules look for code characters, fences, fragments and reference lines, never
# for Serbian words, so English hints face the same rules unchanged. These pin that
# English prose passes and English hints with code do not.


@pytest.mark.parametrize(
    "hint",
    [
        (
            "Think about what happens when the list is empty, because that's where "
            "your program doesn't print anything."
        ),
        (
            "Python reports a NameError in line 1 because it doesn't know the name "
            "true, and it suggests True instead."
        ),
        (
            "For the input 5 the expected output is 120, but your program prints 24. "
            "What was the loop in line 3 meant to do?"
        ),
        (
            "Your program prints the text Result before the number, but only the "
            "number is expected."
        ),
        (
            "What happens if the input is a negative number, and is there a case in "
            "your if statement for it?"
        ),
        (
            "Hidden test 1 may use a very large number, so think about how long your "
            "loop runs for it."
        ),
        (
            "Look at the value of `ukupno` after the loop and compare it with what "
            "the test expects."
        ),
        (
            "Check `ukupno`'s value after the loop in line 3 finishes, it’s not "  # noqa: RUF001
            "what you expect."
        ),
        (
            'The expected output is "the numbers 1 2 3, each on its own line", and '
            "yours prints them on one line."
        ),
    ],
)
def test_plain_english_hints_pass(hint: str) -> None:
    assert len(hint) > MAX_LINE
    assert check_own_python(hint) is None


def test_an_english_hint_may_quote_the_students_own_line() -> None:
    hint = "Look at `for i in range(1, n):` and count how many times the loop runs."
    assert check_own_python(hint) is None


@pytest.mark.parametrize(
    "hint",
    [
        "Change line 2 to print(a - b) so negative numbers come out right.",
        "Try writing total = total + number inside the loop in line 4.",
        "Your loop should be for i in range(1, n + 1) so that it reaches n.",
        "Python reports a NameError in line 1: the name true does not exist here.",
        "At the end, use `print(sum(numbers))` to print the total.",
        "Look at `for i in range(1, n):` and write for i in range(1, n + 1): there.",
    ],
)
def test_english_hints_with_python_code_are_rejected(hint: str) -> None:
    assert check_own_python(hint) is LeakReason.LONG_CODE_LINE


def test_an_english_hint_with_a_code_block_is_rejected() -> None:
    hint = "Try this:\n```python\nprint(a - b)\n```"
    assert check_own_python(hint) is LeakReason.CODE_BLOCK


def test_an_english_hint_quoting_a_reference_line_is_rejected() -> None:
    # No code characters, so only FR-21 sees it.
    reference = "n = int(input())\nreturn total * factor\n"
    hint = "At the end write return total * factor and nothing else."
    assert check_own_python(hint) is None
    assert check_own_python(hint, reference=reference) is (
        LeakReason.REFERENCE_SIMILARITY
    )
