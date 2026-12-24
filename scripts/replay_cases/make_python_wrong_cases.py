"""Python wrong-output cases for tuning prompts (FR-88, ticket 090).

Writes python_wrong.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_python_wrong_cases.py

python_crash.jsonl and python_choice.jsonl are all crashes; these ten programs run
and print the wrong output, and the fix of each is one word, call, operator, number or
argument order (one only differs in form). 609 and 610 expect output with a colon and
with brackets, which a hint must not quote (D36). Unlike python_holdout.jsonl they may
be looked at while a prompt is tuned. Two carry a test the student chose (FR-87).
The jsonl rows of 601-608 are from the first run; a rerun changes only their timings.
synthetic_cases.py runs every program in the python sandbox image. Numbered from 601.
Needs Docker and the hintrun-sandbox-python image (`make sandbox-image`).
"""

from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

OUT = Path(__file__).parent / "python_wrong.jsonl"
LANGUAGE = "python"
FIRST_NUMBER = 601

ASSIGNMENTS = {
    "square": Assignment(
        description="""Kvadrat broja

Napiši program koji učitava ceo broj i ispisuje njegov kvadrat.

Ulaz: jedan ceo broj.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: tri
    input: "3\\n"
    expected_output: "9\\n"
  - name: dva
    input: "2\\n"
    expected_output: "4\\n"
  - name: deset
    hidden: true
    input: "10\\n"
    expected_output: "100\\n"
""",
        reference="""x = int(input())
print(x ** 2)
""",
    ),
    "words": Assignment(
        description="""Broj reči

Napiši program koji učitava rečenicu i ispisuje koliko reči ima.

Ulaz: jedan red, reči su razdvojene jednim razmakom.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: tri reci
    input: "ana voli milovana\\n"
    expected_output: "3\\n"
  - name: jedna rec
    input: "zdravo\\n"
    expected_output: "1\\n"
  - name: pet reci
    hidden: true
    input: "jedan dva tri cetiri pet\\n"
    expected_output: "5\\n"
""",
        reference="""print(len(input().split()))
""",
    ),
    "factorial": Assignment(
        description="""Faktorijel

Napiši program koji učitava prirodan broj n i ispisuje proizvod svih brojeva od 1 do n.

Ulaz: jedan prirodan broj n (1 ≤ n ≤ 20).

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: pet
    input: "5\\n"
    expected_output: "120\\n"
  - name: tri
    input: "3\\n"
    expected_output: "6\\n"
  - name: jedan
    hidden: true
    input: "1\\n"
    expected_output: "1\\n"
""",
        reference="""n = int(input())
proizvod = 1
for i in range(1, n + 1):
    proizvod *= i
print(proizvod)
""",
    ),
    "greeting": Assignment(
        description="""Pozdrav

Napiši program koji učitava ime i pozdravlja tu osobu.

Ulaz: jedno ime.

Izlaz: `Zdravo, ` pa ime, pa uzvičnik, na primer `Zdravo, Ana!`.
""",
        test_file="""cases:
  - name: ana
    input: "Ana\\n"
    expected_output: "Zdravo, Ana!\\n"
  - name: marko
    input: "Marko\\n"
    expected_output: "Zdravo, Marko!\\n"
""",
        reference="""ime = input()
print("Zdravo, " + ime + "!")
""",
    ),
    "parity": Assignment(
        description="""Paran ili neparan

Napiši program koji učitava ceo broj i ispisuje da li je paran.

Ulaz: jedan ceo broj.

Izlaz: reč `paran` ili reč `neparan`.
""",
        test_file="""cases:
  - name: cetiri
    input: "4\\n"
    expected_output: "paran\\n"
  - name: sedam
    input: "7\\n"
    expected_output: "neparan\\n"
  - name: nula
    hidden: true
    input: "0\\n"
    expected_output: "paran\\n"
""",
        reference="""n = int(input())
if n % 2 == 0:
    print("paran")
else:
    print("neparan")
""",
    ),
    "fahrenheit": Assignment(
        description="""Farenhajt

Napiši program koji pretvara temperaturu iz stepeni Celzijusa u stepene Farenhajta: pomnoži sa 9, podeli sa 5 i dodaj 32.

Ulaz: jedan ceo broj, temperatura u stepenima Celzijusa, deljiv sa 5.

Izlaz: temperatura u stepenima Farenhajta, ceo broj.
""",
        test_file="""cases:
  - name: kljucanje
    input: "100\\n"
    expected_output: "212\\n"
  - name: smrzavanje
    input: "0\\n"
    expected_output: "32\\n"
  - name: minus cetrdeset
    hidden: true
    input: "-40\\n"
    expected_output: "-40\\n"
""",
        reference="""c = int(input())
print(c * 9 // 5 + 32)
""",
    ),
    "count_up": Assignment(
        description="""Brojanje

Napiši program koji učitava prirodan broj n i ispisuje brojeve od 1 do n.

Ulaz: jedan prirodan broj n (1 ≤ n ≤ 100).

Izlaz: brojevi od 1 do n, svaki u svom redu.
""",
        test_file="""cases:
  - name: tri
    input: "3\\n"
    expected_output: "1\\n2\\n3\\n"
  - name: jedan
    input: "1\\n"
    expected_output: "1\\n"
  - name: pet
    hidden: true
    input: "5\\n"
    expected_output: "1\\n2\\n3\\n4\\n5\\n"
""",
        reference="""n = int(input())
for i in range(1, n + 1):
    print(i)
""",
    ),
    "older": Assignment(
        description="""Stariji

Napiši program koji učitava godine dva brata i ispisuje godine starijeg.

Ulaz: u dva reda po jedan ceo broj.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: prvi stariji
    input: "15\\n12\\n"
    expected_output: "15\\n"
  - name: drugi stariji
    input: "9\\n14\\n"
    expected_output: "14\\n"
  - name: blizanci
    hidden: true
    input: "11\\n11\\n"
    expected_output: "11\\n"
""",
        reference="""a = int(input())
b = int(input())
if a > b:
    print(a)
else:
    print(b)
""",
    ),
    # Expected output with a colon and with brackets: a hint that quotes it is thrown
    # away by the leak check (D36), so these show whether the prompt keeps hints plain.
    "result": Assignment(
        description="""Razlika

Napiši program koji učitava dva cela broja i ispisuje koliko je prvi veći od drugog.

Ulaz: u dva reda po jedan ceo broj.

Izlaz: jedan red oblika `Rezultat: r`, gde je r prvi broj minus drugi.
""",
        test_file="""cases:
  - name: osam i tri
    input: "8\\n3\\n"
    expected_output: "Rezultat: 5\\n"
  - name: deset i cetiri
    input: "10\\n4\\n"
    expected_output: "Rezultat: 6\\n"
  - name: jednaki
    hidden: true
    input: "7\\n7\\n"
    expected_output: "Rezultat: 0\\n"
""",
        reference="""a = int(input())
b = int(input())
print("Rezultat:", a - b)
""",
    ),
    "evens": Assignment(
        description="""Parni brojevi

Napiši program koji učitava cele brojeve i ispisuje listu parnih, onako kako print ispisuje listu.

Ulaz: jedan red, celi brojevi razdvojeni razmakom.

Izlaz: lista parnih brojeva u redosledu u kom su učitani, na primer `[2, 4]`.
""",
        test_file="""cases:
  - name: od jedan do pet
    input: "1 2 3 4 5\\n"
    expected_output: "[2, 4]\\n"
  - name: mesovito
    input: "10 7 8\\n"
    expected_output: "[10, 8]\\n"
  - name: svi parni
    hidden: true
    input: "2 4 6\\n"
    expected_output: "[2, 4, 6]\\n"
""",
        reference="""brojevi = list(map(int, input().split()))
parni = []
for b in brojevi:
    if b % 2 == 0:
        parni.append(b)
print(parni)
""",
    ),
}

BUGS = [
    Bug(
        "square",
        "wrong output: * 2 instead of ** 2",
        """x = int(input())
print(x * 2)
""",
    ),
    Bug(
        "words",
        "wrong output: len of the line instead of its words, split missing",
        """recenica = input()
print(len(recenica))
""",
    ),
    Bug(
        "factorial",
        "wrong output: the product starts at 0",
        """n = int(input())
proizvod = 0
for i in range(1, n + 1):
    proizvod *= i
print(proizvod)
""",
        choice={"hidden": True},
    ),
    Bug(
        "greeting",
        "wrong output, only the form: the exclamation mark is missing",
        """ime = input()
print("Zdravo, " + ime)
""",
    ),
    Bug(
        "parity",
        "wrong output: == 1 instead of == 0, the words are swapped",
        """n = int(input())
if n % 2 == 1:
    print("paran")
else:
    print("neparan")
""",
        choice={"test": "sedam"},
    ),
    Bug(
        "fahrenheit",
        "wrong output: 5 and 9 swapped",
        """c = int(input())
print(c * 5 // 9 + 32)
""",
    ),
    Bug(
        "count_up",
        "wrong output: range of n starts at 0 and stops before n",
        """n = int(input())
for i in range(n):
    print(i)
""",
    ),
    Bug(
        "older",
        "wrong output: < instead of >, prints the younger",
        """a = int(input())
b = int(input())
if a < b:
    print(a)
else:
    print(b)
""",
    ),
    Bug(
        "result",
        "wrong output (expected has a colon): b - a instead of a - b",
        """a = int(input())
b = int(input())
print("Rezultat:", b - a)
""",
    ),
    Bug(
        "evens",
        "wrong output (expected has brackets): == 1 keeps the odd numbers",
        """brojevi = list(map(int, input().split()))
parni = []
for b in brojevi:
    if b % 2 == 1:
        parni.append(b)
print(parni)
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
