"""Held-out Python crash cases for the hint replay (FR-63, ticket 050).

Writes python_crash.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_python_crash_cases.py

Ten typical beginner crashes, written here before prompt v6 and not taken from any
student. Do not tune a prompt on them: they are there to show whether a prompt works on
code it was not written for. synthetic_cases.py runs every program in the python
sandbox image, so the outcomes and tracebacks are what the worker would store.
Numbered from 101, so a case number never means both one of these and one of the export.
Needs Docker and the hintrun-sandbox-python image (`make sandbox-image`).
"""

from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

OUT = Path(__file__).parent / "python_crash.jsonl"
LANGUAGE = "python"
FIRST_NUMBER = 101

ASSIGNMENTS = {
    "grade": Assignment(
        description="""Položio ili pao

Učenik polaže test ako ima bar 50 poena. Napiši program koji učitava broj poena i ispisuje da li je učenik položio.

Ulaz: jedan ceo broj od 0 do 100.

Izlaz: reč `polozio` ili reč `pao`.
""",
        test_file="""cases:
  - name: mnogo poena
    input: "80\\n"
    expected_output: "polozio\\n"
  - name: malo poena
    input: "20\\n"
    expected_output: "pao\\n"
  - name: granica
    hidden: true
    input: "50\\n"
    expected_output: "polozio\\n"
""",
        reference="""poeni = int(input())
if poeni >= 50:
    print("polozio")
else:
    print("pao")
""",
    ),
    "rectangle": Assignment(
        description="""Pravougaonik

Napiši program koji učitava dužine stranica pravougaonika i ispisuje njegov obim i površinu.

Ulaz: u dva reda po jedan ceo broj.

Izlaz: u prvom redu obim, u drugom površina.
""",
        test_file="""cases:
  - name: tri i cetiri
    input: "3\\n4\\n"
    expected_output: "14\\n12\\n"
  - name: kvadrat
    input: "5\\n5\\n"
    expected_output: "20\\n25\\n"
  - name: veliki
    hidden: true
    input: "1000\\n2000\\n"
    expected_output: "6000\\n2000000\\n"
""",
        reference="""a = int(input())
b = int(input())
print(2 * (a + b))
print(a * b)
""",
    ),
    "sum": Assignment(
        description="""Zbir brojeva

Napiši program koji učitava n, pa zatim n celih brojeva, i ispisuje njihov zbir.

Ulaz: u prvom redu je n (1 ≤ n ≤ 1000), u svakom od sledećih n redova po jedan ceo broj.

Izlaz: jedan red oblika `Zbir: z`, gde je z zbir tih brojeva.
""",
        test_file="""cases:
  - name: tri broja
    input: "3\\n1\\n2\\n3\\n"
    expected_output: "Zbir: 6\\n"
  - name: jedan broj
    input: "1\\n42\\n"
    expected_output: "Zbir: 42\\n"
  - name: negativni
    hidden: true
    input: "2\\n-5\\n-7\\n"
    expected_output: "Zbir: -12\\n"
""",
        reference="""n = int(input())
zbir = 0
for i in range(n):
    zbir = zbir + int(input())
print("Zbir:", zbir)
""",
    ),
    "ages": Assignment(
        description="""Razlika godina

Napiši program koji učitava godine dva druga i ispisuje za koliko se razlikuju.

Ulaz: u jednom redu dva cela broja razdvojena razmakom.

Izlaz: apsolutna vrednost razlike tih brojeva.
""",
        test_file="""cases:
  - name: prvi stariji
    input: "17 15\\n"
    expected_output: "2\\n"
  - name: drugi stariji
    input: "14 18\\n"
    expected_output: "4\\n"
  - name: vrsnjaci
    hidden: true
    input: "16 16\\n"
    expected_output: "0\\n"
""",
        reference="""a, b = map(int, input().split())
print(abs(a - b))
""",
    ),
    "growth": Assignment(
        description="""Toplije nego juče

Date su temperature za n dana. Napiši program koji ispisuje koliko puta je dan bio topliji od prethodnog.

Ulaz: u prvom redu n celih brojeva razdvojenih razmakom (1 ≤ n ≤ 365).

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: raste
    input: "10 12 15\\n"
    expected_output: "2\\n"
  - name: mesovito
    input: "20 18 19 17\\n"
    expected_output: "1\\n"
  - name: jedan dan
    hidden: true
    input: "5\\n"
    expected_output: "0\\n"
""",
        reference="""t = list(map(int, input().split()))
broj = 0
for i in range(len(t) - 1):
    if t[i + 1] > t[i]:
        broj += 1
print(broj)
""",
    ),
    "divisors": Assignment(
        description="""Broj delilaca

Napiši program koji učitava prirodan broj n i ispisuje koliko delilaca ima.

Ulaz: jedan prirodan broj n (1 ≤ n ≤ 10000).

Izlaz: broj delilaca broja n, računajući 1 i n.
""",
        test_file="""cases:
  - name: dvanaest
    input: "12\\n"
    expected_output: "6\\n"
  - name: prost
    input: "7\\n"
    expected_output: "2\\n"
  - name: jedan
    hidden: true
    input: "1\\n"
    expected_output: "1\\n"
""",
        reference="""n = int(input())
broj = 0
for d in range(1, n + 1):
    if n % d == 0:
        broj += 1
print(broj)
""",
    ),
    "initials": Assignment(
        description="""Inicijali

Napiši program koji učitava ime osobe, koje može imati jednu ili više reči, i ispisuje prvo slovo svake reči, spojeno.

Ulaz: jedan red, reči su razdvojene razmakom.

Izlaz: inicijali bez razmaka.
""",
        test_file="""cases:
  - name: dve reci
    input: "Petar Petrovic\\n"
    expected_output: "PP\\n"
  - name: tri reci
    input: "Ana Marija Ilic\\n"
    expected_output: "AMI\\n"
  - name: jedna rec
    input: "Sokrat\\n"
    expected_output: "S\\n"
  - name: cetiri reci
    hidden: true
    input: "Jovan Jovanovic Zmaj Mladji\\n"
    expected_output: "JJZM\\n"
""",
        reference="""inicijali = ""
for rec in input().split():
    inicijali += rec[0]
print(inicijali)
""",
    ),
}

BUGS = [
    Bug(
        "grade",
        "SyntaxError: no colon after the if condition",
        """poeni = int(input())
if poeni >= 50
    print("polozio")
else:
    print("pao")
""",
    ),
    Bug(
        "rectangle",
        "SyntaxError: a parenthesis is never closed",
        """a = int(input())
b = int(input()
obim = 2 * (a + b)
print(obim)
print(a * b)
""",
    ),
    Bug(
        "sum",
        "IndentationError: the body of the for loop is not indented",
        """n = int(input())
zbir = 0
for i in range(n):
broj = int(input())
zbir = zbir + broj
print("Zbir:", zbir)
""",
    ),
    Bug(
        "sum",
        "NameError: the name is written with a capital letter in one place",
        """n = int(input())
zbir = 0
for i in range(n):
    broj = int(input())
    zbir = zbir + broj
print("Zbir:", Zbir)
""",
    ),
    Bug(
        "sum",
        "TypeError: range of the string that input returns",
        """n = input()
zbir = 0
for i in range(n):
    broj = int(input())
    zbir = zbir + broj
print("Zbir:", zbir)
""",
    ),
    Bug(
        "sum",
        "TypeError: a string joined with an int by +",
        """n = int(input())
zbir = 0
for i in range(n):
    zbir += int(input())
print("Zbir: " + zbir)
""",
    ),
    Bug(
        "ages",
        "ValueError: int of a line with two numbers",
        """a = int(input())
b = int(input())
if a > b:
    print(a - b)
else:
    print(b - a)
""",
    ),
    Bug(
        "growth",
        "IndexError: compares the last element with the one after it",
        """t = input().split()
for i in range(len(t)):
    t[i] = int(t[i])
broj = 0
for i in range(len(t)):
    if t[i + 1] > t[i]:
        broj += 1
print(broj)
""",
    ),
    Bug(
        "divisors",
        "ZeroDivisionError: the loop of divisors starts at 0",
        """n = int(input())
broj = 0
for d in range(n + 1):
    if n % d == 0:
        broj += 1
print(broj)
""",
    ),
    Bug(
        "initials",
        "IndexError for one word, next to a wrong output for three words",
        """ime = input().split()
print(ime[0][0] + ime[1][0])
""",
    ),
]


def main() -> None:
    # No program here has a comment, so there is nothing to mask.
    write_cases(
        OUT,
        LANGUAGE,
        ASSIGNMENTS,
        BUGS,
        mask_comments=lambda text: text,
        first_number=FIRST_NUMBER,
    )


if __name__ == "__main__":
    main()
