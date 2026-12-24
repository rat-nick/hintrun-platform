"""FR-104: the Napredak grid sorts surnames in the Serbian Latin alphabet."""

from hintrun.napredak import surname_key


def test_surnames_follow_the_serbian_alphabet() -> None:
    names = [
        "Ana Živković",
        "Mira Šarić",
        "Ivan Đorđević",
        "Uroš Čolić",
        "Hana Ćirić",
        "Petar Zorić",
        "Sara Sirić",
        "Luka Cvetić",
        "Dana Dabić",
        "Iva Džaković",
        "Lea Lukić",
        "Mia Ljubić",
        "Nik Nikolić",
        "Jan Njegoš",
        "Ema Avdić",
    ]
    ordered = sorted(names, key=surname_key)
    assert [n.split()[-1] for n in ordered] == [
        "Avdić",
        "Cvetić",
        "Čolić",
        "Ćirić",
        "Dabić",
        "Džaković",
        "Đorđević",
        "Lukić",
        "Ljubić",
        "Nikolić",
        "Njegoš",
        "Sirić",
        "Šarić",
        "Zorić",
        "Živković",
    ]


def test_same_surname_falls_back_to_the_whole_name() -> None:
    names = ["Zoran Petrović", "Ana Petrović"]
    assert sorted(names, key=surname_key) == ["Ana Petrović", "Zoran Petrović"]
