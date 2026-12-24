# TestCaseEditor

One test case in the assignment form (T-3): name, visible or hidden, input and expected output, with the example marker, per-case errors and the locked state.

- `fieldset.hr-case` with `legend.hr-case__legend` („Test N”, tags, „Ukloni test N” button). `id="case-N"` so the error summary can link to it.
- The first visible case gets `hr-case--example`, the tag „Primer za učenike” and `hr-case__example`, a sentence saying students see this case in full. The marker moves when visibility changes, after the next reload.
- Input and expected output are `hr-textarea--io` (mono, no wrap, whitespace exact). Newline after the opening tag, always.
- `hr-case--error` + a tag „1 greška” on the case; each message starts with „Test N:”.
- Locked (any student has submitted): an alert above the list saying why („Učenici su već predali rešenja, pa bi izmena testova promenila rezultate koje su videli.”), each case `hr-case--locked` with `readonly` controls (not `disabled`: readonly text stays readable and copyable), no add/remove buttons.

**Without JavaScript, add and remove post the whole form and reload it.**
- Put a hidden default `<button type="submit" name="action" value="save" hidden>` FIRST in the form. Pressing Enter in any field triggers the first submit button in the form; without this, Enter in a test name would press „Ukloni test 1”.
- After add or remove, show an info alert („Dodat je test 3. Ništa još nije sačuvano.”) and the sticky `hr-savebar` („Nesačuvane izmene” + „Sačuvaj zadatak”), so nobody leaves thinking it is saved.
- Show the count against the maximum next to „Dodaj test”.
