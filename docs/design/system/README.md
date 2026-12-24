hintrun is a programming practice tool for gymnasium classes in Serbia: Python, C, C++, NASM and Flask web assignments. Students are 14 to 18, mostly on school PCs (1366×768 up to 1600×900); phones from 360px must keep working but are not a design target yet. The interface should feel like a calm, well-lit classroom: paper-white, one clear blue for actions, a yellow highlighter that only ever means „here is your hint”, and code that looks like IDLE.

Three ideas carry the whole system:

1. **Every state is a word first.** Color and icon repeat it, never replace it.
2. **Yellow is the hint.** `hint-fill` and `hint-mark` paint only a hint the student can read.
3. **Plain HTML first.** Every page and action works as a server-rendered form with JavaScript off. JavaScript is allowed for enhancements (htmx, the editor, menus such as the header's Tema menu), as long as the page still works without it.

## How to use this system

- The pages are Flask + Jinja templates. There are no React components here: each component is a set of CSS classes (prefix `hr-`) in `components/bundle.css`, with the exact markup in its card's guidelines.
- Load order in the base template: `tokens.css` (generated from `tokens.json`), then `bundle.css`. Serve the two fonts in `fonts/` yourself (see Type) and `components/CodeEditor/editor.js` on pages with an editor.
- Type style classes from `tokens.json` are prefixed `t-` (`t-title`, `t-code`) so they never collide with your own class names.
- Every value in `bundle.css` comes from a token. Change a color in `tokens.json`, never in a template.
- **Theme** is a per-user setting with three values: Kao na uređaju (default), Svetla, Tamna. It must be one action away: the **Tema** menu in the header applies the choice at once (sets `data-theme` on `<html>`, no reload) and saves it on the user in the background (a cookie for anyone not logged in). The Moj nalog page has the same setting as a plain form, which is also where the header button leads with JavaScript off. Render `<html lang="sr-Latn" data-theme="light|dark">` when the user chose one, and no `data-theme` for „Kao na uređaju”. After `tokens.css`, add the dark block twice: once as `[data-theme="dark"] { … }` and once wrapped as `@media (prefers-color-scheme: dark) { :root:not([data-theme]) { … } }`.

## Content fundamentals

**Language.** Serbian, Latin script, every visible word, including errors, empty states, `aria-label`s and the page `<title>`. Use Serbian quotation marks „like this” and decimal commas: `12,40 €`, `20.000 znakova`, `danas u 10:42`, `pon 16. 11.`

**Students: ti. Teachers and admins: Vi.** „Pošalji rešenje”, „Danas ti je ostalo 17 od 20 saveta.” versus „Kliknite „Uvezi” da napravite naloge.” Login (S-1) is shared before anyone is known, so it is impersonal: „Korisničko ime, e-pošta ili lozinka nisu tačni.”

**No gendered verb forms aimed at a student.** Serbian past participles carry gender (iskoristio / iskoristila). Rephrase so the sentence has no gender:

| Avoid | Write |
|---|---|
| Iskoristio si sve savete. | Svih 20 saveta za danas je iskorišćeno. |
| Već si rešio ovaj zadatak. | Ovaj zadatak je već rešen u pokušaju 4. |
| Još nisi upisan ni u jedan predmet. | Još nemaš nijedan predmet. |
| Nisi ti kriv. | Greška nije do tebe. |

Role names (Učenik, Nastavnik, Administrator) are institutional titles and stay as the spec writes them. Teacher copy uses Vi with plural participles („Uneli ste”), which is neutral already.

**Voice.** Short sentences, sentence case, verbs on buttons („Zatraži savet”, „Sačuvaj zadatak”). Say what happened, then what to do next. No exclamation marks except a single „Hvala!” after a rating. No emoji.

**Never blame, never leak.** A failed check is „Provera nije uspela. Greška nije do tebe. Pošalji isto rešenje ponovo; ako se ponovi, javi nastavniku.” Students never see a reason for a missing hint or a failed check; teachers do (T-5b).

**Fixed vocabulary.** These words appear identically on every screen, as the spec defines them:

| Value | Words |
|---|---|
| Submission | Na čekanju · Proverava se · Provereno · Greška pri proveri · Nije predato |
| Test outcome | Prošao · Pao · Greška u programu · Prekoračeno vreme · Prekoračena memorija · Previše ispisa |
| Assignment / class | Otvoren · Zatvoren / Aktivan · Neaktivan |
| Naming of a class | Teacher pages: kurs · Student pages: predmet · Both: kod predmeta (what the teacher says out loud must match what students read) |
| Hint (teacher) | Prikazan učeniku · Odbijen, učenik ga nije video · Nije napravljen · Nije tražen |
| Rating | Pomogao je · Nije pomogao |
| Import line | Nov nalog · Već postoji · N problema |

„Provereno” means checked, not passed: never show it green and never without the score.

**Privacy in copy.** A student never sees a hidden test's name, input or output (only „Skriveni testovi: 4 · 3 od 4 prošla”), never another student's work, never a rejected hint. Passwords are never displayed or refilled. A failed login never refills the username and never says which field was wrong. A-1 shows no student names or usernames. Never ask students for email, phone or anything personal.

## Visual foundations

**Color roles.** Ground is `page`; content sits on `surface` panels; code and program I/O sit on `surface-sunken`. Text is `ink`, secondary text `ink-muted`. `primary` (cobalt) is the one interactive color: links, the primary button, current nav, selected choices; text on it is `on-primary`. Every text pair passes 4.5:1 in both themes; control borders (`line-strong`) and the focus ring pass 3:1.

**Results in three families**, so a student learns where to look:

| Family | Token pair | Meaning |
|---|---|---|
| pass | `pass` / `pass-soft` | the test passed; the assignment is solved |
| fail | `fail` / `fail-soft` | wrong output; also form errors and the stuck-queue alarm (`danger` aliases it) |
| halt | `halt` / `halt-soft` | the program did not finish normally: crash, time, memory, output limit |

Teal, vermillion and plum stay distinguishable for red-green color blindness (teal reads grey-blue, vermillion olive, plum blue), and every result also has its own icon and word. Neutral states (queued, running, done, closed, inactive) use `pending-soft` with `ink`.

**The highlighter.** `hint-fill` (panel) and `hint-mark` (6px edge bar, lightbulb badge) appear on exactly two things: a hint the student can read, and the wordmark chip. Waiting, unavailable, limit-reached and all-passed states are quiet dashed boxes. A rejected hint on the teacher's side is dashed vermillion and hatched, never yellow. Text and icons on `hint-mark` use `on-hint`.

**Type.** Atkinson Hyperlegible Next for everything, Atkinson Hyperlegible Mono for code, program I/O, usernames and class codes. Both were made for the Braille Institute so that look-alike characters differ: 0/O, 1/l/I, rn/m. That matters for students on blurry monitors, for reading code and for copying a class code off the board. The zero carries a slash in both faces; that is intended. Both cover č ć đ š ž. They are variable fonts (weights 200 to 800) in `fonts/`, 74 KB together; self-host them rather than loading from Google Fonts, so students' IP addresses are not sent to a third party. Fallbacks are Segoe UI and Consolas, which every school Windows PC has.

Scale: `t-title` 28/34 bold (24/30 on phones), `t-heading` 20/28, `t-subheading` 17/24, `t-body` 16/24, `t-small` 14/20 (the smallest size anywhere), `t-figure` 32/36 for scores, `t-code` 15/22, `t-code-small` 14/20, `t-class-code` 32/40 with wide tracking. Inputs are never under 16px, so phones do not zoom.

**Spacing and size.** A 4px base: `space-1` 4 through `space-8` 64. Panels pad `space-5` (`space-4` on phones), sections sit `space-5` apart. Controls are at least `size-control` (44px) tall; so is every link outside running text (header, crumbs, table links, action links), grown by padding, not font size, and a card that leads to one place is that link as a whole (NFR-15; checked by the page audit, `tests/e2e/test_page_audit.py`, which also checks horizontal scroll and WCAG 2.1 AA with axe-core; spacing and colours outside the tokens are checked by `tests/test_design_rules.py`, whose list of old exceptions only shrinks). Student reading pages max out at `size-narrow` (760px), teacher and admin pages at `size-page` (1120px), login and password forms at `size-form` (440px). Two named exceptions use the full width: the student workspace (task and result left, code right, movable divider) and the teacher's Napredak grid. The header is always full width with 16px side padding and 56px tall, so the wordmark never moves between pages. Icon buttons (header, toolbars, row actions) use an icon alone only when it is unambiguous, always with `aria-label` and a CSS tooltip (`.hr-tip`) on hover and focus; see AppHeader.

**Shape.** `radius-md` (8px) for buttons, inputs, code blocks and alerts; `radius-lg` (12px) for panels and list rows; `radius-pill` for tags and the role badge; `radius-sm` for chips and checkboxes.

**Borders, not shadows.** Weak school monitors flatten shadows, so every surface has a `line` border; `shadow-panel` is a faint extra. Form controls use `line-strong`.

**Focus.** Every focusable thing gets a solid 3px `focus` ring with a 2px offset: ink-black in light, white in dark, so it is never mistaken for cobalt selection. Never remove it.

**Motion.** One animation in the whole system: the three waiting dots. They respect `prefers-reduced-motion`. Nothing else moves.

**Layout rule.** The page never scrolls sideways at 360px. Code, program I/O and error messages scroll inside their own block; tables become labelled cards under 700px; headers, actions and tags wrap.

## Iconography

Lucide 1.66.0 (ISC license, `licenses/LICENSE-lucide.txt`): 24px grid, 2px round stroke. The 36 icons the system uses are in the Icons asset group. Inline them in templates (a Jinja macro that reads the SVG once at startup) so they inherit `currentColor`; add `class="hr-icon"` (20px) or `hr-icon hr-icon--sm` (16px), `aria-hidden="true"` and `focusable="false"`. An icon is never the only carrier of meaning: it always sits next to its word. No emoji anywhere.

| Meaning | Icon |
|---|---|
| Prošao · Pao | circle-check · circle-x |
| Greška u programu · vreme · memorija · ispis | octagon-alert · hourglass · memory-stick · scroll-text |
| Na čekanju · Proverava se · Provereno | clock · loader-circle · list-checks |
| Greška pri proveri · Nije predato | triangle-alert · circle-dashed |
| Savet · ocena | lightbulb · thumbs-up / thumbs-down |
| Odbijen savet · nije napravljen · nije tražen | shield-x · circle-slash · minus |
| Otvoren / Zatvoren · Neaktivan | lock-open / lock · archive |
| Vidljiv / Skriven test | eye / eye-off |
| Zaglavljeno (alarm) | siren |

## Working without JavaScript

These rules come from the spec's technology constraint and are easy to get wrong:

- **Every action is a form.** Logout is a POST (`hr-linkbtn`). Rating is one form with two submit buttons (`name="rating"`). Add or remove a test case posts the whole T-3 form.
- **Default button first.** In any form with several submit buttons, put a hidden save button first: Enter triggers the first submit button in the form.
- **Waiting pages** use `<meta http-equiv="refresh" content="2">` and the Waiting component with a server-computed `--phase`. Stop refreshing after about 2 minutes and leave „Osveži sada”.
- **Refused forms** show the ErrorSummary first and prefix the `<title>` with „Greška: ”, because without JavaScript focus cannot be moved to the errors.
- **One newline after `<pre>` and `<textarea>`.** The HTML parser eats exactly one newline after these opening tags. Always write one before the content, or text that starts with an empty line loses it.
- **Pygments with `stripnl=False`.** Its default strips leading empty lines and shifts every line number away from Python's error message (CodeView has the recipe).
- **Native over custom:** `<details>` for expandable tests and the file-upload fallback, native checkboxes and radios, native file input.
- **htmx is the one enhancement layer.** `hx-boost` on `<body>` turns links and forms into swaps without a full reload; with JavaScript off they are ordinary links and forms. Set `htmx.config.historyCacheSize = 0` so Back always fetches fresh data from the server.
- **Poll a part, never the page.** Live areas (the teacher's Napredak grid, a hint being written, a check in progress) poll their own fragment with `hx-trigger="every Ns [document.visibilityState=='visible']"`. `<meta http-equiv="refresh">` stays only inside `<noscript>`, as the fallback. Never reload a page that holds an editor: typed code would be lost.
- **Student code drafts** are saved on the server every 10 seconds while typing, as the current draft for that student and assignment. Never in browser storage: school PCs are shared.
- **Optional, with JavaScript:** disable a submit button for a moment after a click to avoid the 10-second rate limit on double clicks. Everything must still work without it.

## Screen map

| Spec screen | Built from |
|---|---|
| S-1 Prijava | `hr-main--form`, Field, Button (block), Alert (error) |
| S-2 Izaberi svoju lozinku | PasswordRules, Field, ErrorSummary |
| S-3 Moji predmeti | ItemList (`--link`), ClassCode chip, Field (`hr-input--code`), EmptyState |
| S-4 Zadaci | PageHeader, ItemList, Tag, Score (inline), EmptyState |
| S-5 Zadatak | `hr-plain` description, IOBlock pair (example), CodeEditor, Choices (file), DataTable (attempts); see ScreenAssignment |
| S-6 Rezultat provere | Waiting, Alert (failed check), TestResults, HintPanel, CodeView; see ScreenResult |
| E-404 Stranica ne postoji | AppHeader for the current role (or signed out), icon, „Greška 404”, h1, one sentence, one primary button to the role's home, one help line. Also served for pages the user may not open, so the copy never says why. |
| N-1 Moj nalog | Izgled (theme, three radio cards), Jezik (teachers only), Lozinka (link to S-2 / T-5) |
| S-7 Moji pokušaji | DataTable, Score (inline), Tag, EmptyState |
| T-1 Kursevi | ItemList or DataTable, ClassCode chip, Field |
| T-2 Kurs (tab Napredak) | Full width. Live bar (Uživo, osveženo pre N s, Osvežavanje select, „Ko zapinje prvi” switch), legend, progress grid (today's assignments as columns, earlier ones summed in one „Ranije” column), side rail (Zapelo sada / Rešilo sve / Još ništa nije predalo, then the „Zapeli sada” list). Cell states: Nije počeo · Radi · Zapeo (3+ attempts, best passed tests not rising; `fail-soft` cell, `fail` bar) · Rešeno (1–3 attempts, solid `pass` bar) · Rešeno uz muku (4+ attempts, hatched `pass` bar, attempt count bold). Students never see these labels. |
| T-2 Kurs (other tabs) | ClassCode (large), DataTable ×2, Button (danger for deactivate), EmptyState |
| T-3 Novi zadatak | Field, CodeEditor (reference solution), TestCaseEditor, ErrorSummary, `hr-savebar` |
| T-4 Zadatak (nastavnik) | Metrics, BarList, DataTable |
| T-5 / A-2 Nova lozinka | PasswordRules, Field, Alert |
| T-5b Predaja | TestDetails, HintRecord, CodeView, DataTable (attempts), Waiting |
| T-6 Uvoz učenika | Choices (file, classes), ImportReport |
| A-1 Administracija | Metrics (spend, alarm), BarList (per day), DataTable, Field forms, Alert |
| A-3 Novi učenik | Field, Choices (classes), PasswordRules |

## Intentional additions beyond the spec

Each is small and can be dropped: the slow-waiting state and refresh cut-off (Waiting); line links from the error message into the code (CodeView); the first-difference mark in actual output (IOBlock, T-5b); the error summary with linked messages (ErrorSummary); the steps list while waiting; the sticky unsaved-changes bar on T-3.
