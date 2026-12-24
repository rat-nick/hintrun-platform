# BarList

Labelled horizontal bars with the exact number beside each: per-test pass rate (T-4) and spend per day (A-1).

`ul.hr-bars` › `li` › `hr-bars__label`, `hr-meter` (with `--v`), `hr-bars__value`.

- T-4: one row per test, hardest first, value „6 / 18” (students whose latest attempt passed it). Mark hidden tests with the Skriven tag. Bar `hr-meter--pass`.
- A-1: one row per day, value „412 · 1,87 €” (hints · cost). Add `is-alert` to a day far above the usual (for example more than twice the 14-day median): the bar turns vermillion, the value bold, and a warning icon with hidden text „neuobičajeno” sits on the label.

The number is the data; the bar only makes the outlier visible at a glance.
