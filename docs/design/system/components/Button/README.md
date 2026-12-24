# Button

Every action is a `<button type="submit">` inside a form, or an `<a>` for navigation; both take `hr-btn`.

| Class | Use |
|---|---|
| `hr-btn--primary` | the one main action of the view: Pošalji rešenje, Prijavi se, Sačuvaj zadatak |
| `hr-btn--secondary` | other actions: Zatraži savet, Moji pokušaji, Dodaj test |
| `hr-btn--quiet` | low-weight actions that read as links: Odustani, Ukloni test |
| `hr-btn--danger` | Deaktiviraj kurs, Arhiviraj zadatak: the server answers with a confirmation page first (FR-40) |
| `hr-btn--small` | inside dense rows (rating, test-case header) |
| `hr-btn--block` | full width, for the login form on phones |
| `hr-linkbtn` | a POST that must look like a link: Odjavi se |

Labels are verbs in the imperative, sentence case: „Pošalji rešenje”, not „Slanje” or „POŠALJI”. Student buttons use ti-forms, teacher buttons stay neutral imperatives that work for Vi too („Sačuvaj zadatak” is the established UI convention).

**Disabled:** use `disabled` only when the reason is visible on the button or right next to it („Zadatak je zatvoren”). Text stays 4.5:1 so it is still readable.

**Height:** 44px (`size-control`), small 36px. Icons go before the label, 20px, `aria-hidden`.
