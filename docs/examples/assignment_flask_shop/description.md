Prodavnica: Flask aplikacija

Napiši Flask aplikaciju u jednom fajlu, `app.py`, u kojem postoji objekat `app`. Baza je SQLite fajl `app.db` u radnom folderu; napravljena je iz SQL-a ispod (možeš ga preuzmeti kao `schema.sql`). Ne pravi bazu sama.

Aplikacija ima četiri rute:

- `POST /login`: forma sa poljima `username` i `password`. Ako se slažu sa redom u tabeli `users`, upiši korisničko ime u `session["user"]` i preusmeri na `/me`. Inače vrati status 401 i JSON `{"error": "pogresna lozinka"}`.
- `GET /me`: za prijavljenog korisnika vrati JSON `{"username": ..., "admin": false}`. Bez prijave status 401 i `{"error": "nisi prijavljen"}`.
- `GET /api/items`: zahteva zaglavlje `X-Api-Key: tajni-kljuc`, inače status 401 i `{"error": "nedostaje kljuc"}`. Vraća JSON spisak `{"name", "price"}` po redosledu unosa; parametar upita `limit` (podrazumevano 10) ograničava broj redova.
- `POST /register`: forma sa poljima `username` i `password`. Lozinka mora imati bar 6 znakova, inače status 400 i JSON sa ključem `error`. Inače upiši korisnika u `users` i vrati tekst `registrovan` sa statusom 201.

Lozinke se u ovom zadatku čuvaju kao običan tekst, samo da vežba ostane kratka. U pravoj aplikaciji se čuvaju heširane.
