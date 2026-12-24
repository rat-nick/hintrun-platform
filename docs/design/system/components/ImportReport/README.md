# ImportReport

The result of checking or importing a roster CSV (T-6): one unmistakable sentence about whether anything was written, then a row per file line.

Top of the result, exactly one of:
- `hr-alert--error hr-alert--strong`: „Ništa nije upisano.” + how many lines have problems.
- `hr-alert--info`: „Samo provera: ništa nije upisano.” + whether the file is ready.
- `hr-alert--success`: „Uvoz je završen.” + counts (new accounts, existing students added to classes).

Whole-file problems (encoding, missing columns, size, too many rows) are the alert's body; then no table.

Table (DataTable, stacked on phones): Red, Korisničko ime, Ime i prezime, Rezultat (Nov nalog / Već postoji / N problema with the list), Kursevi. Lines with problems get `is-problem`. Passwords from the file never appear, not even as a column.

Before the upload, the form's help text states the format: CSV, UTF-8, columns `username`, `firstname`, `lastname`, `password` in any order and case, comma or semicolon, max rows and size, existing usernames are left unchanged, all or nothing.
