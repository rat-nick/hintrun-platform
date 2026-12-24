# ItemList

A list of rows for classes (S-3, T-1) and assignments (S-4).

- `ul.hr-items` › `li.hr-item` › `hr-item__main` (h3 `hr-item__title` with the link, `hr-item__meta`) + `hr-item__side` (tags, chevron).
- `hr-item--link`: the whole row is one link (S-3 classes). Only when the row has exactly one link.
- S-4 rows carry several links (assignment, latest result, attempts), so no `--link`: the title opens S-5, „Poslednji pokušaj: 5/8 testova” opens S-6, „Moji pokušaji (3)” opens S-7.
- `hr-item--muted` for closed assignments.

S-3: show the class name, the teacher's name and the class code on every row (spec: the student must be sure they picked the right class). Sort by name.
