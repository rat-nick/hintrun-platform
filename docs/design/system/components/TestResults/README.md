# TestResults

The student's view of one checked submission (S-6 done state): score, each visible test with its outcome, hidden tests as counts, and the first crash.

- `hr-score` on top.
- `ol.hr-tests` with one `hr-tests__row` per visible test: number, name, Outcome tag. Keep the teacher's order so numbers stay stable between attempts.
- One `hr-tests__row--hidden` row last: „Skriveni testovi: 4” and „3 od 4 prošla”. Nothing else about hidden tests, ever.
- `hr-trace` for the Python error of the first visible test that crashed, cleaned so the file is `resenje.py` and the line numbers are links to `#L-n` in the CodeView below.

Show the submitted code (CodeView) on the same page so failing tests, the error and the hint connect to real lines.
