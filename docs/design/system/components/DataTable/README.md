# DataTable

A real `<table>` for teacher and admin data, which turns every row into a labelled card on phones.

```html
<div class="hr-table-wrap">
<table class="hr-table hr-table--stack">
  <caption class="hr-sr">Napredak učenika</caption>
  <thead><tr><th scope="col">Učenik</th><th scope="col" class="hr-num">Pokušaji</th>…</tr></thead>
  <tbody><tr><td data-label="Učenik">Ana Jovanović<span class="hr-table__sub hr-mono">2425-3a-13</span></td>
             <td data-label="Pokušaji" class="hr-num">3</td>…</tr></tbody>
</table>
</div>
```

- Every `td` repeats its column name in `data-label`; under 700px wide the header hides and each row becomes a card with labels on the left. The page never scrolls sideways (spec section 3).
- `hr-num` right-aligns numbers with tabular figures.
- `tr.is-problem` tints a row (import lines with problems); the row also carries a fail tag and the problem list.
- Safari can drop table semantics when table elements get `display: block`. If screen-reader testing shows that, add `role="table"`, `role="row"`, `role="cell"` and `role="columnheader"` explicitly.

Used on T-1, T-2 (assignments, students), T-4 (per student), T-5b and S-7 (attempts), T-6 (import result), A-1 (teachers).
