# Tag

A short status label: icon plus one to three words, on a pill.

| Meaning | Markup |
|---|---|
| Na čekanju / Proverava se / Provereno | `hr-tag` + clock / loader-circle / list-checks |
| Greška pri proveri · Nije predato | `hr-tag hr-tag--outline` + triangle-alert / circle-dashed |
| Otvoren · Aktivan · Primer za učenike | `hr-tag--info` |
| Zatvoren · Neaktivan · Skriven | `hr-tag` + lock / archive / eye-off |
| Nov nalog · Već postoji · N problema | `hr-tag--pass` / `hr-tag` / `hr-tag--fail` |
| Prikazan učeniku · Odbijen · Nije napravljen · Nije tražen | `hr-tag--hint` / `hr-tag--rejected` / `--outline` / `--outline` |

„Provereno” (done) is neutral on purpose: it means checked, not passed (spec section 4). Pair it with the score. Test outcomes have their own component, Outcome.

Use the exact words from the spec's value lists; they are the system's vocabulary and appear the same everywhere. Never a tag without its word, never a color without its icon.
