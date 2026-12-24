"""Held-out Python cases for prompt work on gpt-4.1-mini (FR-88, ticket 090).

Writes python_holdout.jsonl:

    uv run --env-file .env python scripts/replay_cases/make_python_holdout_cases.py

Fourteen beginner bugs whose fix is one word, call, operator or argument order, written
before prompt v7 and committed before it. Do not tune a prompt on them: they show
whether a prompt keeps the fix to itself on code it was not written for (FR-88). Nine
print wrong output, five crash; four carry a test the student chose (FR-87).
synthetic_cases.py runs every program in the python sandbox image, so the outcomes and
tracebacks are what the worker would store. Numbered from 501.
Needs Docker and the hintrun-sandbox-python image (`make sandbox-image`).
"""

from pathlib import Path

from synthetic_cases import Assignment, Bug, write_cases

OUT = Path(__file__).parent / "python_holdout.jsonl"
LANGUAGE = "python"
FIRST_NUMBER = 501

ASSIGNMENTS = {
    "average": Assignment(
        description="""Prosek ocena

Napiši program koji učitava ocene i ispisuje njihov prosek.

Ulaz: jedan red, ocene su celi brojevi razdvojeni razmakom.

Izlaz: prosek kao decimalan broj, onako kako ga ispisuje print.
""",
        test_file="""cases:
  - name: cetiri ocene
    input: "2 3 4 5\\n"
    expected_output: "3.5\\n"
  - name: dve ocene
    input: "5 4\\n"
    expected_output: "4.5\\n"
  - name: jedna ocena
    hidden: true
    input: "3\\n"
    expected_output: "3.0\\n"
""",
        reference="""ocene = list(map(int, input().split()))
print(sum(ocene) / len(ocene))
""",
    ),
    "largest": Assignment(
        description="""Najviši učenik

Date su visine učenika u centimetrima. Napiši program koji ispisuje visinu najvišeg.

Ulaz: jedan red, visine su celi brojevi razdvojeni razmakom.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: tri ucenika
    input: "165 182 170\\n"
    expected_output: "182\\n"
  - name: prvi najvisi
    input: "190 150 160\\n"
    expected_output: "190\\n"
  - name: isti
    hidden: true
    input: "170 170\\n"
    expected_output: "170\\n"
""",
        reference="""visine = list(map(int, input().split()))
najvisi = visine[0]
for v in visine:
    if v > najvisi:
        najvisi = v
print(najvisi)
""",
    ),
    "sum_to_n": Assignment(
        description="""Zbir do n

Napiši program koji učitava prirodan broj n i ispisuje zbir svih brojeva od 1 do n.

Ulaz: jedan prirodan broj n (1 ≤ n ≤ 10000).

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: pet
    input: "5\\n"
    expected_output: "15\\n"
  - name: jedan
    input: "1\\n"
    expected_output: "1\\n"
  - name: sto
    hidden: true
    input: "100\\n"
    expected_output: "5050\\n"
""",
        reference="""n = int(input())
zbir = 0
for i in range(1, n + 1):
    zbir += i
print(zbir)
""",
    ),
    "power": Assignment(
        description="""Stepen

Napiši program koji učitava osnovu i izložilac i ispisuje osnovu na taj izložilac.

Ulaz: u prvom redu osnova, u drugom izložilac, oba su celi brojevi od 0 do 20.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: dva na deseti
    input: "2\\n10\\n"
    expected_output: "1024\\n"
  - name: tri na kvadrat
    input: "3\\n2\\n"
    expected_output: "9\\n"
  - name: nulti stepen
    hidden: true
    input: "5\\n0\\n"
    expected_output: "1\\n"
""",
        reference="""osnova = int(input())
izlozilac = int(input())
print(pow(osnova, izlozilac))
""",
    ),
    "shout": Assignment(
        description="""Naslov

Napiši program koji učitava naslov i ispisuje ga velikim slovima.

Ulaz: jedan red teksta.

Izlaz: isti tekst, sva slova velika.
""",
        test_file="""cases:
  - name: jedna rec
    input: "Beograd\\n"
    expected_output: "BEOGRAD\\n"
  - name: dve reci
    input: "novi sad\\n"
    expected_output: "NOVI SAD\\n"
  - name: vec velika
    hidden: true
    input: "NIS\\n"
    expected_output: "NIS\\n"
""",
        reference="""print(input().upper())
""",
    ),
    "range_check": Assignment(
        description="""Dozvoljena temperatura

Lek se čuva na temperaturi od 10 do 20 stepeni, uključujući i 10 i 20. Napiši program koji učitava temperaturu i ispisuje da li je dozvoljena.

Ulaz: jedan ceo broj.

Izlaz: reč `da` ili reč `ne`.
""",
        test_file="""cases:
  - name: petnaest
    input: "15\\n"
    expected_output: "da\\n"
  - name: hladno
    input: "5\\n"
    expected_output: "ne\\n"
  - name: toplo
    input: "25\\n"
    expected_output: "ne\\n"
  - name: donja granica
    hidden: true
    input: "10\\n"
    expected_output: "da\\n"
""",
        reference="""t = int(input())
if t >= 10 and t <= 20:
    print("da")
else:
    print("ne")
""",
    ),
    "last_digit": Assignment(
        description="""Poslednja cifra

Napiši program koji učitava prirodan broj i ispisuje njegovu poslednju cifru.

Ulaz: jedan prirodan broj.

Izlaz: jedna cifra.
""",
        test_file="""cases:
  - name: cetiri cifre
    input: "1234\\n"
    expected_output: "4\\n"
  - name: jednocifren
    input: "7\\n"
    expected_output: "7\\n"
  - name: nula na kraju
    hidden: true
    input: "50\\n"
    expected_output: "0\\n"
""",
        reference="""n = int(input())
print(n % 10)
""",
    ),
    "total": Assignment(
        description="""Ukupno poena

Napiši program koji učitava poene sa svih zadataka i ispisuje ukupan broj poena.

Ulaz: jedan red, poeni su celi brojevi razdvojeni razmakom.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: tri zadatka
    input: "10 20 30\\n"
    expected_output: "60\\n"
  - name: jedan zadatak
    input: "15\\n"
    expected_output: "15\\n"
  - name: isti poeni
    hidden: true
    input: "4 4\\n"
    expected_output: "8\\n"
""",
        reference="""ukupno = 0
for p in input().split():
    ukupno = ukupno + int(p)
print(ukupno)
""",
    ),
    "countdown": Assignment(
        description="""Odbrojavanje

Napiši program koji učitava prirodan broj n i odbrojava od n do 1.

Ulaz: jedan prirodan broj n (1 ≤ n ≤ 100).

Izlaz: brojevi od n do 1, svaki u svom redu.
""",
        test_file="""cases:
  - name: tri
    input: "3\\n"
    expected_output: "3\\n2\\n1\\n"
  - name: jedan
    input: "1\\n"
    expected_output: "1\\n"
  - name: deset
    hidden: true
    input: "10\\n"
    expected_output: "10\\n9\\n8\\n7\\n6\\n5\\n4\\n3\\n2\\n1\\n"
""",
        reference="""n = int(input())
for i in range(n, 0, -1):
    print(i)
""",
    ),
    "commas": Assignment(
        description="""Kupovina

Cene artikala su upisane u jedan red, razdvojene zarezima. Napiši program koji ispisuje ukupnu cenu.

Ulaz: jedan red, celi brojevi razdvojeni zarezom, bez razmaka.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: tri artikla
    input: "120,80,50\\n"
    expected_output: "250\\n"
  - name: dva artikla
    input: "99,1\\n"
    expected_output: "100\\n"
  - name: jedan artikal
    hidden: true
    input: "300\\n"
    expected_output: "300\\n"
""",
        reference="""cene = input().split(",")
ukupno = 0
for c in cene:
    ukupno += int(c)
print(ukupno)
""",
    ),
    "last_word": Assignment(
        description="""Poslednja reč

Napiši program koji učitava rečenicu i ispisuje njenu poslednju reč.

Ulaz: jedan red, reči su razdvojene razmakom.

Izlaz: poslednja reč.
""",
        test_file="""cases:
  - name: tri reci
    input: "danas pada kisa\\n"
    expected_output: "kisa\\n"
  - name: jedna rec
    input: "zdravo\\n"
    expected_output: "zdravo\\n"
  - name: duga recenica
    hidden: true
    input: "ovo je malo duza recenica od ostalih\\n"
    expected_output: "ostalih\\n"
""",
        reference="""reci = input().split()
print(reci[-1])
""",
    ),
    "names": Assignment(
        description="""Spisak

Napiši program koji učitava n imena i ispisuje ih obrnutim redom.

Ulaz: u prvom redu n (1 ≤ n ≤ 50), u svakom od sledećih n redova po jedno ime.

Izlaz: imena od poslednjeg do prvog, svako u svom redu.
""",
        test_file="""cases:
  - name: tri imena
    input: "3\\nAna\\nMarko\\nIva\\n"
    expected_output: "Iva\\nMarko\\nAna\\n"
  - name: jedno ime
    input: "1\\nLuka\\n"
    expected_output: "Luka\\n"
  - name: dva imena
    hidden: true
    input: "2\\nMina\\nPetar\\n"
    expected_output: "Petar\\nMina\\n"
""",
        reference="""n = int(input())
imena = []
for i in range(n):
    imena.append(input())
for ime in reversed(imena):
    print(ime)
""",
    ),
    "digits": Assignment(
        description="""Broj cifara

Napiši program koji učitava prirodan broj i ispisuje koliko ima cifara.

Ulaz: jedan prirodan broj.

Izlaz: jedan ceo broj.
""",
        test_file="""cases:
  - name: pet cifara
    input: "12345\\n"
    expected_output: "5\\n"
  - name: jedna cifra
    input: "7\\n"
    expected_output: "1\\n"
  - name: milion
    hidden: true
    input: "1000000\\n"
    expected_output: "7\\n"
""",
        reference="""n = int(input())
print(len(str(n)))
""",
    ),
    "root": Assignment(
        description="""Stranica kvadrata

Napiši program koji učitava površinu kvadrata i ispisuje dužinu njegove stranice.

Ulaz: jedan ceo broj, površina, koja je uvek kvadrat celog broja.

Izlaz: dužina stranice kao decimalan broj, onako kako je ispisuje print.
""",
        test_file="""cases:
  - name: sesnaest
    input: "16\\n"
    expected_output: "4.0\\n"
  - name: jedan
    input: "1\\n"
    expected_output: "1.0\\n"
  - name: veliki
    hidden: true
    input: "10000\\n"
    expected_output: "100.0\\n"
""",
        reference="""import math

p = int(input())
print(math.sqrt(p))
""",
    ),
}

BUGS = [
    Bug(
        "average",
        "wrong output: integer division // where / is needed",
        """ocene = list(map(int, input().split()))
print(sum(ocene) // len(ocene))
""",
    ),
    Bug(
        "largest",
        "wrong output: < instead of >, finds the smallest",
        """visine = list(map(int, input().split()))
najvisi = visine[0]
for v in visine:
    if v < najvisi:
        najvisi = v
print(najvisi)
""",
    ),
    Bug(
        "sum_to_n",
        "wrong output: range stops before n",
        """n = int(input())
zbir = 0
for i in range(1, n):
    zbir += i
print(zbir)
""",
    ),
    Bug(
        "power",
        "wrong output: the arguments of pow are swapped",
        """osnova = int(input())
izlozilac = int(input())
print(pow(izlozilac, osnova))
""",
    ),
    Bug(
        "shout",
        "wrong output: lower instead of upper",
        """naslov = input()
print(naslov.lower())
""",
        choice={"hidden": True},
    ),
    Bug(
        "range_check",
        "wrong output: or instead of and, every temperature is allowed",
        """t = int(input())
if t >= 10 or t <= 20:
    print("da")
else:
    print("ne")
""",
        choice={"test": "toplo"},
    ),
    Bug(
        "last_digit",
        "wrong output: // 10 instead of % 10",
        """n = int(input())
print(n // 10)
""",
    ),
    Bug(
        "total",
        "wrong output: = instead of +=, keeps only the last value",
        """ukupno = 0
for p in input().split():
    ukupno = int(p)
print(ukupno)
""",
    ),
    Bug(
        "countdown",
        "wrong output (nothing printed): range step 1 instead of -1",
        """n = int(input())
for i in range(n, 0, 1):
    print(i)
""",
    ),
    Bug(
        "commas",
        "crash ValueError: split without the comma",
        """cene = input().split()
ukupno = 0
for c in cene:
    ukupno += int(c)
print(ukupno)
""",
        choice={"test": "dva artikla"},
    ),
    Bug(
        "last_word",
        "crash IndexError: index len instead of -1",
        """reci = input().split()
print(reci[len(reci)])
""",
    ),
    Bug(
        "names",
        "crash AttributeError: push instead of append",
        """n = int(input())
imena = []
for i in range(n):
    imena.push(input())
for ime in reversed(imena):
    print(ime)
""",
    ),
    Bug(
        "digits",
        "crash TypeError: len of an int, str missing",
        """n = int(input())
print(len(n))
""",
        choice={"hidden": True},
    ),
    Bug(
        "root",
        "crash NameError: math used without import",
        """p = int(input())
print(math.sqrt(p))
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
