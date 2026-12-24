"""Synthetic C and C++ cases for the hint replay (FR-84, ticket 070).

Writes c.jsonl and cpp.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_c_cpp_cases.py

Each case is a typical student bug in a Code::Blocks-style program, a one-place change
of the assignment's reference solution, written here, not taken from any student.
synthetic_cases.py runs every program in the gcc sandbox image, so the outcomes,
outputs, compiler messages and crash lines are what the worker would store. As in the
export, comments are masked to a bare "//"; these programs have none. C is numbered
from 301 and C++ from 401, so a case number never means one of the other sets. Needs
Docker and the hintrun-sandbox-gcc image (`make sandbox-image`).
"""

import re
from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

HERE = Path(__file__).parent
EXAMPLE = HERE.parents[1] / "docs" / "examples" / "assignment_cpp_sum"
_COMMENT = re.compile(r"//[^\n]*")


def mask_comments(text: str) -> str:
    return _COMMENT.sub("//", text)


# Descriptions and tests are the same for both languages; only the references differ.
SUM_DESCRIPTION = (EXAMPLE / "description.md").read_text(encoding="utf-8")
SUM_TESTS = (EXAMPLE / "tests.yaml").read_text(encoding="utf-8")

EVEN_DESCRIPTION = """Parni brojevi

Napiši program u C-u ili C++-u koji učitava ceo broj n i ispisuje sve parne brojeve od 1 do n, redom.

Ulaz: jedan red sa brojem n (1 ≤ n ≤ 1000).

Izlaz: svaki parni broj od 1 do n u svom redu. Ako ih nema, program ne ispisuje ništa.
"""
EVEN_TESTS = """cases:
  - name: do sest
    input: "6\\n"
    expected_output: "2\\n4\\n6\\n"
  - name: do sedam
    input: "7\\n"
    expected_output: "2\\n4\\n6\\n"
  - name: dva
    hidden: true
    input: "2\\n"
    expected_output: "2\\n"
"""

AVERAGE_DESCRIPTION = """Prosek

Napiši program u C-u ili C++-u koji učitava n celih brojeva i ispisuje njihov prosek.

Ulaz: u prvom redu je broj n (1 ≤ n ≤ 100). U svakom od sledećih n redova je po jedan ceo broj, po apsolutnoj vrednosti najviše 1000.

Izlaz: jedan red sa prosekom, sa tačno dve decimale.
"""
AVERAGE_TESTS = """cases:
  - name: dva broja
    input: "2\\n2\\n3\\n"
    expected_output: "2.50\\n"
  - name: tri broja
    input: "3\\n1\\n2\\n3\\n"
    expected_output: "2.00\\n"
  - name: negativan
    input: "1\\n-5\\n"
    expected_output: "-5.00\\n"
  - name: cetvrtine
    hidden: true
    input: "4\\n1\\n1\\n1\\n2\\n"
    expected_output: "1.25\\n"
"""

REVERSE_DESCRIPTION = """Obrnutim redom

Napiši program u C-u ili C++-u koji učitava n celih brojeva i ispisuje ih obrnutim redom.

Ulaz: u prvom redu je broj n (1 ≤ n ≤ 100). U svakom od sledećih n redova je po jedan ceo broj.

Izlaz: učitani brojevi od poslednjeg do prvog, svaki u svom redu.
"""
REVERSE_TESTS = """cases:
  - name: tri broja
    input: "3\\n1\\n2\\n3\\n"
    expected_output: "3\\n2\\n1\\n"
  - name: jedan broj
    input: "1\\n42\\n"
    expected_output: "42\\n"
  - name: pet brojeva
    hidden: true
    input: "5\\n5\\n-4\\n3\\n-2\\n1\\n"
    expected_output: "1\\n-2\\n3\\n-4\\n5\\n"
"""

MAX_DESCRIPTION = """Najveći broj

Napiši program u C-u ili C++-u koji učitava n celih brojeva i ispisuje najveći od njih.

Ulaz: u prvom redu je broj n (1 ≤ n ≤ 100). U svakom od sledećih n redova je po jedan ceo broj, i pozitivan i negativan.

Izlaz: jedan red sa najvećim od tih n brojeva.
"""
MAX_TESTS = """cases:
  - name: pozitivni
    input: "3\\n4\\n9\\n2\\n"
    expected_output: "9\\n"
  - name: negativni
    input: "3\\n-5\\n-2\\n-9\\n"
    expected_output: "-2\\n"
  - name: prvi je najveci
    input: "3\\n8\\n1\\n2\\n"
    expected_output: "8\\n"
  - name: jedan broj
    hidden: true
    input: "1\\n-7\\n"
    expected_output: "-7\\n"
"""

DIGITS_DESCRIPTION = """Zbir cifara

Napiši program u C-u ili C++-u koji učitava ceo broj n i ispisuje zbir njegovih cifara.

Ulaz: jedan red sa brojem n (0 ≤ n ≤ 2 000 000 000).

Izlaz: jedan red sa zbirom cifara broja n.
"""
DIGITS_TESTS = """cases:
  - name: tri cifre
    input: "123\\n"
    expected_output: "6\\n"
  - name: jedna cifra
    input: "5\\n"
    expected_output: "5\\n"
  - name: nula
    hidden: true
    input: "0\\n"
    expected_output: "0\\n"
  - name: veliki broj
    hidden: true
    input: "2000000000\\n"
    expected_output: "2\\n"
"""

DIVISIBLE_DESCRIPTION = """Deljivi brojevi

Napiši program u C-u koji učitava brojeve a, b i k i ispisuje koliko je brojeva od a do b (uključujući a i b) deljivo sa k.

Ulaz: jedan red sa brojevima a, b i k, razdvojenim razmakom (1 ≤ a ≤ b ≤ 1 000 000, 1 ≤ k ≤ 1000).

Izlaz: jedan red sa brojem takvih brojeva.
"""
DIVISIBLE_TESTS = """cases:
  - name: do deset
    input: "1 10 3\\n"
    expected_output: "3\\n"
  - name: svi
    input: "4 8 1\\n"
    expected_output: "5\\n"
  - name: nijedan
    hidden: true
    input: "1 4 5\\n"
    expected_output: "0\\n"
"""

CALCULATOR_DESCRIPTION = """Računanje

Napiši program u C-u koji učitava ceo broj a, znak računske operacije i ceo broj b, i ispisuje rezultat.

Ulaz: u prvom redu je ceo broj a, u drugom jedan od znakova +, - ili *, a u trećem ceo broj b (oba broja su po apsolutnoj vrednosti najviše 10 000).

Izlaz: jedan red sa rezultatom operacije.
"""
CALCULATOR_TESTS = """cases:
  - name: sabiranje
    input: "5\\n+\\n3\\n"
    expected_output: "8\\n"
  - name: oduzimanje
    input: "5\\n-\\n3\\n"
    expected_output: "2\\n"
  - name: mnozenje
    input: "5\\n*\\n3\\n"
    expected_output: "15\\n"
"""

PARITY_DESCRIPTION = """Paran ili neparan

Napiši program u C++-u koji za svaki od n celih brojeva ispisuje da li je paran. Koristi funkciju koja za jedan broj vraća reč koju treba ispisati.

Ulaz: u prvom redu je broj n (1 ≤ n ≤ 100). U svakom od sledećih n redova je po jedan ceo broj, i pozitivan i negativan.

Izlaz: za svaki broj, redom, jedan red sa rečju paran ili neparan.
"""
PARITY_TESTS = """cases:
  - name: pozitivni
    input: "3\\n2\\n7\\n4\\n"
    expected_output: "paran\\nneparan\\nparan\\n"
  - name: negativni
    input: "3\\n-4\\n-3\\n5\\n"
    expected_output: "paran\\nneparan\\nneparan\\n"
  - name: nula
    hidden: true
    input: "1\\n0\\n"
    expected_output: "paran\\n"
"""

C_ASSIGNMENTS = {
    "sum": Assignment(
        description=SUM_DESCRIPTION,
        test_file=SUM_TESTS,
        reference="""#include <stdio.h>

int main() {
    int n;
    scanf("%d", &n);
    long long sum = 0;
    for (int i = 0; i < n; i++) {
        long long x;
        scanf("%lld", &x);
        sum += x;
    }
    printf("%lld\\n", sum);
    return 0;
}
""",
    ),
    "even": Assignment(
        description=EVEN_DESCRIPTION,
        test_file=EVEN_TESTS,
        reference="""#include <stdio.h>

int main() {
    int n;
    scanf("%d", &n);
    for (int i = 1; i <= n; i++) {
        if (i % 2 == 0) {
            printf("%d\\n", i);
        }
    }
    return 0;
}
""",
    ),
    "average": Assignment(
        description=AVERAGE_DESCRIPTION,
        test_file=AVERAGE_TESTS,
        reference="""#include <stdio.h>

int main() {
    int n;
    scanf("%d", &n);
    int sum = 0;
    for (int i = 0; i < n; i++) {
        int x;
        scanf("%d", &x);
        sum += x;
    }
    double average = (double) sum / n;
    printf("%.2f\\n", average);
    return 0;
}
""",
    ),
    "reverse": Assignment(
        description=REVERSE_DESCRIPTION,
        test_file=REVERSE_TESTS,
        reference="""#include <stdio.h>

int main() {
    int n;
    int a[100];
    scanf("%d", &n);
    for (int i = 0; i < n; i++) {
        scanf("%d", &a[i]);
    }
    for (int i = n - 1; i >= 0; i--) {
        printf("%d\\n", a[i]);
    }
    return 0;
}
""",
    ),
    "max": Assignment(
        description=MAX_DESCRIPTION,
        test_file=MAX_TESTS,
        reference="""#include <stdio.h>

int main() {
    int n, x;
    scanf("%d", &n);
    scanf("%d", &x);
    int max = x;
    for (int i = 1; i < n; i++) {
        scanf("%d", &x);
        if (x > max) {
            max = x;
        }
    }
    printf("%d\\n", max);
    return 0;
}
""",
    ),
    "digits": Assignment(
        description=DIGITS_DESCRIPTION,
        test_file=DIGITS_TESTS,
        reference="""#include <stdio.h>

int zbir_cifara(int n) {
    int sum = 0;
    while (n > 0) {
        sum += n % 10;
        n /= 10;
    }
    return sum;
}

int main() {
    int n;
    scanf("%d", &n);
    printf("%d\\n", zbir_cifara(n));
    return 0;
}
""",
    ),
    "divisible": Assignment(
        description=DIVISIBLE_DESCRIPTION,
        test_file=DIVISIBLE_TESTS,
        reference="""#include <stdio.h>

int main() {
    int a, b, k;
    scanf("%d %d %d", &a, &b, &k);
    int count = 0;
    for (int i = a; i <= b; i++) {
        if (i % k == 0) {
            count++;
        }
    }
    printf("%d\\n", count);
    return 0;
}
""",
    ),
    "calculator": Assignment(
        description=CALCULATOR_DESCRIPTION,
        test_file=CALCULATOR_TESTS,
        reference="""#include <stdio.h>

int main() {
    int a, b;
    char op;
    scanf("%d", &a);
    scanf(" %c", &op);
    scanf("%d", &b);
    if (op == '+') {
        printf("%d\\n", a + b);
    } else if (op == '-') {
        printf("%d\\n", a - b);
    } else {
        printf("%d\\n", a * b);
    }
    return 0;
}
""",
    ),
}

CPP_ASSIGNMENTS = {
    "sum": Assignment(
        description=SUM_DESCRIPTION,
        test_file=SUM_TESTS,
        reference=(EXAMPLE / "solution.cpp").read_text(encoding="utf-8"),
    ),
    "even": Assignment(
        description=EVEN_DESCRIPTION,
        test_file=EVEN_TESTS,
        reference="""#include <iostream>
using namespace std;

int main() {
    int n;
    cin >> n;
    for (int i = 1; i <= n; i++) {
        if (i % 2 == 0) {
            cout << i << endl;
        }
    }
    return 0;
}
""",
    ),
    "average": Assignment(
        description=AVERAGE_DESCRIPTION,
        test_file=AVERAGE_TESTS,
        reference="""#include <iostream>
#include <iomanip>
using namespace std;

int main() {
    int n;
    cin >> n;
    int sum = 0;
    for (int i = 0; i < n; i++) {
        int x;
        cin >> x;
        sum += x;
    }
    double average = (double) sum / n;
    cout << fixed << setprecision(2) << average << endl;
    return 0;
}
""",
    ),
    "reverse": Assignment(
        description=REVERSE_DESCRIPTION,
        test_file=REVERSE_TESTS,
        reference="""#include <iostream>
#include <vector>
using namespace std;

int main() {
    int n;
    cin >> n;
    vector<int> v(n);
    for (int i = 0; i < n; i++) {
        cin >> v[i];
    }
    for (int i = n - 1; i >= 0; i--) {
        cout << v[i] << endl;
    }
    return 0;
}
""",
    ),
    "max": Assignment(
        description=MAX_DESCRIPTION,
        test_file=MAX_TESTS,
        reference="""#include <bits/stdc++.h>
using namespace std;

int main() {
    int n, x;
    cin >> n >> x;
    int najveci = x;
    for (int i = 1; i < n; i++) {
        cin >> x;
        if (x > najveci) {
            najveci = x;
        }
    }
    cout << najveci << endl;
    return 0;
}
""",
    ),
    "digits": Assignment(
        description=DIGITS_DESCRIPTION,
        test_file=DIGITS_TESTS,
        reference="""#include <iostream>
using namespace std;

int main() {
    int n;
    cin >> n;
    int sum = 0;
    while (n > 0) {
        sum += n % 10;
        n /= 10;
    }
    cout << sum << endl;
    return 0;
}
""",
    ),
    "parity": Assignment(
        description=PARITY_DESCRIPTION,
        test_file=PARITY_TESTS,
        reference="""#include <iostream>
#include <string>
using namespace std;

string vrsta(int x);

int main() {
    int n;
    cin >> n;
    for (int i = 0; i < n; i++) {
        int x;
        cin >> x;
        cout << vrsta(x) << endl;
    }
    return 0;
}

string vrsta(int x) {
    if (x % 2 == 0) {
        return "paran";
    }
    return "neparan";
}
""",
    ),
}


def _variant(
    assignments: dict[str, Assignment], name: str, *changes: tuple[str, str]
) -> str:
    """The assignment's reference solution with the bug's changes, each in one place."""
    code = assignments[name].reference
    for old, new in changes:
        if code.count(old) != 1:
            raise ValueError(f"not once in the {name} reference: {old!r}")
        code = code.replace(old, new)
    return code


def c_bug(name: str, what: str, *changes: tuple[str, str]) -> Bug:
    return Bug(name, what, _variant(C_ASSIGNMENTS, name, *changes))


def cpp_bug(name: str, what: str, *changes: tuple[str, str]) -> Bug:
    return Bug(name, what, _variant(CPP_ASSIGNMENTS, name, *changes))


C_BUGS = [
    c_bug(
        "sum",
        "the sum is an int: large values overflow",
        ("long long sum = 0;", "int sum = 0;"),
        ('"%lld\\n", sum', '"%d\\n", sum'),
    ),
    c_bug("sum", "missing & in scanf", ('scanf("%lld", &x)', 'scanf("%lld", x)')),
    c_bug("sum", "uninitialised sum", ("long long sum = 0;", "long long sum;")),
    c_bug("sum", "off-by-one loop: i <= n", ("i < n", "i <= n")),
    c_bug(
        "sum",
        "extra text before the answer",
        ('printf("%lld\\n", sum)', 'printf("Zbir je %lld\\n", sum)'),
    ),
    c_bug(
        "sum",
        "conio.h and getch from Windows",
        ("#include <stdio.h>\n", "#include <stdio.h>\n#include <conio.h>\n"),
        ("    return 0;", "    getch();\n    return 0;"),
    ),
    c_bug("sum", "missing semicolon", ("sum += x;", "sum += x")),
    c_bug(
        "sum",
        "void main",
        ("int main()", "void main()"),
        ("    return 0;\n", ""),
    ),
    c_bug("even", "= instead of == in the condition", ("i % 2 == 0", "i % 2 = 0")),
    c_bug(
        "even",
        "semicolon right after the if condition",
        ("if (i % 2 == 0) {", "if (i % 2 == 0); {"),
    ),
    c_bug(
        "even",
        "a space instead of a line break: numbers on one line",
        ('printf("%d\\n", i)', 'printf("%d ", i)'),
    ),
    c_bug(
        "average",
        "integer division",
        ("(double) sum / n", "sum / n"),
    ),
    c_bug(
        "reverse",
        "off-by-one when printing an array backwards: a[n] and no a[0]",
        ("int i = n - 1; i >= 0", "int i = n; i > 0"),
    ),
    c_bug("max", "the maximum starts at 0", ("int max = x;", "int max = 0;")),
    c_bug("max", "wrong comparison keeps the minimum", ("x > max", "x < max")),
    c_bug("digits", "endless loop: n never changes", ("        n /= 10;\n", "")),
    c_bug(
        "digits",
        "linker error: the function is called by another name",
        ("zbir_cifara(n));", "zbirCifara(n));"),
    ),
    c_bug(
        "divisible",
        "k never read: division by zero",
        ("int a, b, k;", "int a, b, k = 0;"),
        ('scanf("%d %d %d", &a, &b, &k)', 'scanf("%d %d", &a, &b)'),
    ),
    c_bug(
        "calculator",
        "fflush(stdin) then %c reads the line break (works on Windows)",
        ('scanf(" %c", &op);', 'fflush(stdin);\n    scanf("%c", &op);'),
    ),
]

CPP_BUGS = [
    cpp_bug(
        "sum",
        "the sum is an int: large values overflow",
        ("long long sum = 0;", "int sum = 0;"),
        ("long long x;", "int x;"),
    ),
    cpp_bug("sum", "uninitialised sum", ("long long sum = 0;", "long long sum;")),
    cpp_bug(
        "sum",
        "extra text before the answer",
        ("cout << sum << endl;", 'cout << "Zbir je " << sum << endl;'),
    ),
    cpp_bug(
        "sum",
        "off-by-one loop: i <= n, with system(pause) at the end",
        ("i < n", "i <= n"),
        ("    return 0;", '    system("pause");\n    return 0;'),
    ),
    cpp_bug(
        "sum",
        "conio.h and getch from Windows",
        ("#include <iostream>\n", "#include <iostream>\n#include <conio.h>\n"),
        ("    return 0;", "    getch();\n    return 0;"),
    ),
    cpp_bug("sum", "missing semicolon", ("cin >> n;", "cin >> n")),
    cpp_bug(
        "reverse",
        "vector without a size, then indexed: SIGSEGV",
        ("vector<int> v(n);", "vector<int> v;"),
    ),
    cpp_bug(
        "reverse",
        "at(n): uncaught out_of_range",
        (
            "int i = n - 1; i >= 0; i--) {\n        cout << v[i]",
            "int i = n; i >= 0; i--) {\n        cout << v.at(i)",
        ),
    ),
    cpp_bug(
        "reverse",
        "printing a whole vector with cout: no match for operator<<",
        (
            "    for (int i = n - 1; i >= 0; i--) {\n        cout << v[i] << endl;\n    }\n",
            "    cout << v << endl;\n",
        ),
    ),
    cpp_bug("even", "= instead of == in the condition", ("i % 2 == 0", "i % 2 = 0")),
    cpp_bug(
        "even",
        "a space instead of endl: numbers on one line",
        ("cout << i << endl;", 'cout << i << " ";'),
    ),
    cpp_bug("average", "integer division", ("(double) sum / n", "sum / n")),
    cpp_bug("max", "the maximum starts at 0", ("int najveci = x;", "int najveci = 0;")),
    cpp_bug("digits", "endless loop: n never changes", ("        n /= 10;\n", "")),
    cpp_bug(
        "parity",
        "no return for a negative odd number: SIGILL",
        (
            '    }\n    return "neparan";\n}',
            '    } else if (x % 2 == 1) {\n        return "neparan";\n    }\n}',
        ),
    ),
    cpp_bug(
        "parity",
        "linker error: the definition's parameter type differs from the declaration",
        ("string vrsta(int x) {", "string vrsta(long long x) {"),
    ),
]


def main() -> None:
    write_cases(
        HERE / "c.jsonl",
        "c",
        C_ASSIGNMENTS,
        C_BUGS,
        mask_comments=mask_comments,
        first_number=301,
    )
    write_cases(
        HERE / "cpp.jsonl",
        "cpp",
        CPP_ASSIGNMENTS,
        CPP_BUGS,
        mask_comments=mask_comments,
        first_number=401,
    )


if __name__ == "__main__":
    main()
