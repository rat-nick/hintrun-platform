# ErrorSummary

A box at the top of a refused form listing every error as a link to its field.

Use on every form with more than two fields (T-3, T-6, A-1 create teacher, A-3). Put it first inside `<main>`, before the page header's h1 is fine too. Each link points to the field's `id` (`#case-2-name`), and the same text appears again at the field.

Without JavaScript the page cannot move focus to the summary, so also prefix the page `<title>` with „Greška: ” on a refused submit. Screen readers announce the title on every page load.

For T-3, name the test case in every per-case message („Test 2: …”) so the teacher knows which case it belongs to (spec T-3).
