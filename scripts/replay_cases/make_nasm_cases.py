"""Synthetic NASM cases for the hint replay (FR-56, ticket 032): writes nasm.jsonl.

    uv run --env-file .env python scripts/replay_cases/make_nasm_cases.py

Each case is a typical student bug in a SASM-style program, written here, not taken
from any student. synthetic_cases.py runs every program in the nasm sandbox image, so
the outcomes, outputs and messages are what the worker would store.

The output has the shape of scripts/hint_replay_export.sql, with no production hint
(`shown_hint` null) and the bug in `picked_because`. As in the export, comments are
masked to a bare ";", so the code shows what a student's would after export.
Needs Docker and the hintrun-sandbox-nasm image (`make sandbox-image`).
"""

import re
from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

HERE = Path(__file__).parent
OUT = HERE / "nasm.jsonl"
EXAMPLE = HERE.parents[1] / "docs" / "examples" / "assignment_nasm_sum"
LANGUAGE = "nasm"
_COMMENT = re.compile(r";[^\n]*")


def mask_comments(text: str) -> str:
    return _COMMENT.sub(";", text)


HEADER = """%include "io.inc"

section .text
global CMAIN
CMAIN:
    mov ebp, esp; for correct debugging
"""

ASSIGNMENTS = {
    "sum": Assignment(
        description=(EXAMPLE / "description.md").read_text(encoding="utf-8"),
        test_file=(EXAMPLE / "tests.yaml").read_text(encoding="utf-8"),
        reference=(EXAMPLE / "solution.asm").read_text(encoding="utf-8"),
    ),
    "max": Assignment(
        description="""Najveći broj

Napiši NASM program (32-bitni, kao u SASM-u, sa `io.inc`) koji učitava n celih brojeva i ispisuje najveći od njih.

Ulaz: u prvom redu je broj n (1 ≤ n ≤ 100). U svakom od sledećih n redova je po jedan ceo broj, i pozitivan i negativan.

Izlaz: jedan red sa najvećim od tih n brojeva.
""",
        test_file="""cases:
  - name: pozitivni
    input: "3\\n4\\n9\\n2\\n"
    expected_output: "9\\n"
  - name: mesani znaci
    input: "3\\n-3\\n4\\n1\\n"
    expected_output: "4\\n"
  - name: negativni
    input: "3\\n-5\\n-2\\n-9\\n"
    expected_output: "-2\\n"
  - name: jedan broj
    input: "1\\n7\\n"
    expected_output: "7\\n"
  - name: najveci na kraju
    hidden: true
    input: "4\\n1\\n2\\n3\\n10\\n"
    expected_output: "10\\n"
  - name: veliki i mali
    hidden: true
    input: "4\\n-1000000\\n1000000\\n0\\n5\\n"
    expected_output: "1000000\\n"
""",
        reference=HEADER
        + """    GET_DEC 4, ecx
    GET_DEC 4, ebx
    dec ecx
next:
    cmp ecx, 0
    jle done
    GET_DEC 4, eax
    cmp eax, ebx
    jle skip
    mov ebx, eax
skip:
    dec ecx
    jmp next
done:
    PRINT_DEC 4, ebx
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    "factorial": Assignment(
        description="""Faktorijel

Napiši NASM program (32-bitni, kao u SASM-u, sa `io.inc`) koji učitava ceo broj n (0 ≤ n ≤ 12) i ispisuje n! (proizvod brojeva od 1 do n). Po definiciji je 0! = 1.

Ulaz: jedan red sa brojem n.

Izlaz: jedan red sa vrednošću n!.
""",
        test_file="""cases:
  - name: pet
    input: "5\\n"
    expected_output: "120\\n"
  - name: jedan
    input: "1\\n"
    expected_output: "1\\n"
  - name: nula
    input: "0\\n"
    expected_output: "1\\n"
  - name: deset
    hidden: true
    input: "10\\n"
    expected_output: "3628800\\n"
  - name: dvanaest
    hidden: true
    input: "12\\n"
    expected_output: "479001600\\n"
""",
        reference=HEADER
        + """    GET_DEC 4, ecx
    mov eax, 1
next:
    cmp ecx, 1
    jle done
    mul ecx
    dec ecx
    jmp next
done:
    PRINT_DEC 4, eax
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    "division": Assignment(
        description="""Količnik i ostatak

Napiši NASM program (32-bitni, kao u SASM-u, sa `io.inc`) koji učitava dva cela broja a i b (b nije nula, a može biti negativan) i ispisuje celobrojni količnik a / b i ostatak, kao što ih računa instrukcija za deljenje označenih brojeva.

Ulaz: u prvom redu je a, u drugom b.

Izlaz: u prvom redu količnik, u drugom ostatak.
""",
        test_file="""cases:
  - name: pozitivni
    input: "17\\n5\\n"
    expected_output: "3\\n2\\n"
  - name: deljivo
    input: "20\\n4\\n"
    expected_output: "5\\n0\\n"
  - name: negativan deljenik
    input: "-17\\n5\\n"
    expected_output: "-3\\n-2\\n"
  - name: veliki
    hidden: true
    input: "2000000000\\n7\\n"
    expected_output: "285714285\\n5\\n"
  - name: deljenje jedinicom
    hidden: true
    input: "9\\n1\\n"
    expected_output: "9\\n0\\n"
""",
        reference=HEADER
        + """    GET_DEC 4, eax
    GET_DEC 4, ebx
    cdq
    idiv ebx
    PRINT_DEC 4, eax
    NEWLINE
    PRINT_DEC 4, edx
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    "reverse": Assignment(
        description="""Obrnuti redosled

Napiši NASM program (32-bitni, kao u SASM-u, sa `io.inc`) koji učitava n celih brojeva i ispisuje ih obrnutim redom, svaki u svom redu. Koristi stek.

Ulaz: u prvom redu je n (1 ≤ n ≤ 100), u svakom od sledećih n redova po jedan ceo broj.

Izlaz: n redova, brojevi od poslednjeg do prvog.
""",
        test_file="""cases:
  - name: tri broja
    input: "3\\n1\\n2\\n3\\n"
    expected_output: "3\\n2\\n1\\n"
  - name: jedan broj
    input: "1\\n42\\n"
    expected_output: "42\\n"
  - name: negativni
    input: "2\\n-1\\n-2\\n"
    expected_output: "-2\\n-1\\n"
  - name: pet brojeva
    hidden: true
    input: "5\\n10\\n20\\n30\\n40\\n50\\n"
    expected_output: "50\\n40\\n30\\n20\\n10\\n"
""",
        reference=HEADER
        + """    GET_DEC 4, ecx
    mov esi, ecx
read:
    cmp ecx, 0
    jle print
    GET_DEC 4, eax
    push eax
    dec ecx
    jmp read
print:
    cmp esi, 0
    jle done
    pop eax
    PRINT_DEC 4, eax
    NEWLINE
    dec esi
    jmp print
done:
    xor eax, eax
    ret
""",
    ),
}

# The sum loop of the example solution, the base of most "sum" bugs below.
SUM_LOOP = """read_next:
    cmp ecx, 0
    jle done
    GET_DEC 4, eax
    add ebx, eax
    dec ecx
    jmp read_next
done:
"""

BUGS = [
    Bug(
        "sum",
        "eax is not zero at ret (missing xor eax, eax)",
        HEADER
        + "    GET_DEC 4, ecx\n    xor ebx, ebx\n"
        + SUM_LOOP
        + "    PRINT_DEC 4, ebx\n    NEWLINE\n    ret\n",
    ),
    Bug(
        "sum",
        "missing ret at the end of CMAIN",
        HEADER
        + "    GET_DEC 4, ecx\n    xor ebx, ebx\n"
        + SUM_LOOP
        + "    PRINT_DEC 4, ebx\n    NEWLINE\n    xor eax, eax\n",
    ),
    Bug(
        "sum",
        "PRINT_DEC with size 1 for a 32-bit sum",
        HEADER
        + "    GET_DEC 4, ecx\n    xor ebx, ebx\n"
        + SUM_LOOP
        + "    PRINT_DEC 1, ebx\n    NEWLINE\n    xor eax, eax\n    ret\n",
    ),
    Bug(
        "sum",
        "prints eax (the last number read) instead of the sum in ebx",
        HEADER
        + "    GET_DEC 4, ecx\n    xor ebx, ebx\n"
        + SUM_LOOP
        + "    PRINT_DEC 4, eax\n    NEWLINE\n    xor eax, eax\n    ret\n",
    ),
    Bug(
        "sum",
        "off by one: jl instead of jle, reads one number too many",
        HEADER
        + """    GET_DEC 4, ecx
    xor ebx, ebx
read_next:
    cmp ecx, 0
    jl done
    GET_DEC 4, eax
    add ebx, eax
    dec ecx
    jmp read_next
done:
    PRINT_DEC 4, ebx
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "sum",
        "the counter ecx is overwritten by reading each number into it",
        HEADER
        + """    GET_DEC 4, ecx
    xor ebx, ebx
read_next:
    cmp ecx, 0
    jle done
    GET_DEC 4, ecx
    add ebx, ecx
    dec ecx
    jmp read_next
done:
    PRINT_DEC 4, ebx
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "sum",
        "compile error: misspelled label in the jump",
        HEADER
        + """    GET_DEC 4, ecx
    xor ebx, ebx
read_next:
    cmp ecx, 0
    jle done
    GET_DEC 4, eax
    add ebx, eax
    dec ecx
    jmp read_nxt
done:
    PRINT_DEC 4, ebx
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "sum",
        "compile error: GET_DEC 4 into the 8-bit register al",
        HEADER
        + """    GET_DEC 4, ecx
    xor ebx, ebx
read_next:
    cmp ecx, 0
    jle done
    GET_DEC 4, al
    add ebx, eax
    dec ecx
    jmp read_next
done:
    PRINT_DEC 4, ebx
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "sum",
        "link error: CMAIN is not declared global",
        HEADER.replace("global CMAIN\n", "")
        + "    GET_DEC 4, ecx\n    xor ebx, ebx\n"
        + SUM_LOOP
        + "    PRINT_DEC 4, ebx\n    NEWLINE\n    xor eax, eax\n    ret\n",
    ),
    Bug(
        "sum",
        "the sum register ebx is never set to zero",
        HEADER
        + "    GET_DEC 4, ecx\n"
        + SUM_LOOP
        + "    PRINT_DEC 4, ebx\n    NEWLINE\n    xor eax, eax\n    ret\n",
    ),
]


def _variant(assignment: str, old: str, new: str) -> str:
    """The assignment's reference solution with one change: the bug."""
    reference = ASSIGNMENTS[assignment].reference
    if old not in reference:
        raise ValueError(f"not in the {assignment} reference: {old!r}")
    return reference.replace(old, new)


BUGS += [
    Bug(
        "max",
        "unsigned jump jbe instead of the signed jle",
        _variant("max", "jle skip", "jbe skip"),
    ),
    Bug(
        "max",
        "the maximum starts at 0 instead of the first number",
        _variant(
            "max",
            "    GET_DEC 4, ecx\n    GET_DEC 4, ebx\n    dec ecx\n",
            "    GET_DEC 4, ecx\n    xor ebx, ebx\n",
        ),
    ),
    Bug(
        "max",
        "the comparison jumps the wrong way and keeps the minimum",
        _variant("max", "jle skip", "jge skip"),
    ),
    Bug(
        "max",
        "stack imbalance: push ecx in the loop, pop only when a new maximum is found",
        _variant(
            "max",
            """    GET_DEC 4, eax
    cmp eax, ebx
    jle skip
    mov ebx, eax
skip:""",
            """    push ecx
    GET_DEC 4, eax
    cmp eax, ebx
    jle skip
    mov ebx, eax
    pop ecx
skip:""",
        ),
    ),
    Bug(
        "max",
        "compile error: a memory operand without a size (mov [max], 0)",
        """%include "io.inc"

section .bss
max resd 1

section .text
global CMAIN
CMAIN:
    mov ebp, esp; for correct debugging
    GET_DEC 4, ecx
    mov [max], 0
    mov ebx, -2147483648
    mov [max], ebx
next:
    cmp ecx, 0
    jle done
    GET_DEC 4, eax
    cmp eax, [max]
    jle skip
    mov [max], eax
skip:
    dec ecx
    jmp next
done:
    PRINT_DEC 4, [max]
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "factorial",
        "loop instruction with ecx = 0 runs about four billion times",
        HEADER
        + """    GET_DEC 4, ecx
    mov eax, 1
next:
    mul ecx
    loop next
    PRINT_DEC 4, eax
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "factorial",
        "the counter is in edx, which mul overwrites",
        _variant("factorial", "GET_DEC 4, ecx", "GET_DEC 4, edx")
        .replace("cmp ecx, 1", "cmp edx, 1")
        .replace("mul ecx", "mul edx")
        .replace("dec ecx", "dec edx"),
    ),
    Bug(
        "factorial",
        "the product starts at 0 instead of 1",
        _variant("factorial", "mov eax, 1", "mov eax, 0"),
    ),
    Bug(
        "factorial",
        "PRINT_DEC with size 2: the larger factorials are cut",
        _variant("factorial", "PRINT_DEC 4, eax", "PRINT_DEC 2, eax"),
    ),
    Bug(
        "factorial",
        "the loop jumps back above the input, so it reads again and never ends",
        HEADER
        + """next:
    GET_DEC 4, ecx
    mov eax, 1
    cmp ecx, 1
    jle done
    mul ecx
    dec ecx
    jmp next
done:
    PRINT_DEC 4, eax
    NEWLINE
    xor eax, eax
    ret
""",
    ),
    Bug(
        "division",
        "edx is not prepared before idiv (missing cdq)",
        _variant("division", "    cdq\n", ""),
    ),
    Bug(
        "division",
        "unsigned div with edx set to zero, wrong for a negative dividend",
        _variant(
            "division", "    cdq\n    idiv ebx\n", "    xor edx, edx\n    div ebx\n"
        ),
    ),
    Bug(
        "division",
        "prints the divisor ebx as the remainder",
        _variant("division", "PRINT_DEC 4, edx", "PRINT_DEC 4, ebx"),
    ),
    Bug(
        "division",
        "compile error: idiv with a number as its operand",
        _variant(
            "division",
            "    GET_DEC 4, ebx\n    cdq\n    idiv ebx\n",
            "    cdq\n    idiv 5\n",
        ),
    ),
    Bug(
        "division",
        "the divisor is read into edx, which cdq then overwrites",
        _variant("division", "GET_DEC 4, ebx", "GET_DEC 4, edx").replace(
            "idiv ebx", "idiv edx"
        ),
    ),
    Bug(
        "reverse",
        "stack imbalance: pops one number fewer than it pushed",
        _variant("reverse", "    mov esi, ecx\n", "    mov esi, ecx\n    dec esi\n"),
    ),
    Bug(
        "reverse",
        "pops into ebx but prints eax",
        _variant(
            "reverse",
            "    pop eax\n    PRINT_DEC 4, eax\n",
            "    pop ebx\n    PRINT_DEC 4, eax\n",
        ),
    ),
    Bug(
        "reverse",
        "missing NEWLINE: all numbers on one line",
        _variant(
            "reverse", "    PRINT_DEC 4, eax\n    NEWLINE\n", "    PRINT_DEC 4, eax\n"
        ),
    ),
]


def main() -> None:
    write_cases(
        OUT, LANGUAGE, ASSIGNMENTS, BUGS, mask_comments=mask_comments, first_number=1
    )


if __name__ == "__main__":
    main()
