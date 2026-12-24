# TestDetails

The teacher's view of every test in one submission (T-5b), hidden ones included, each expandable without JavaScript.

`<details class="hr-testcase">` with a `<summary>`: number and name, Vidljiv/Skriven tag, Outcome tag, duration. The body holds IOBlocks: Ulaz, Očekivani ispis, Dobijeni ispis (first difference marked), and stderr.

Render failed and crashed tests with the `open` attribute so the teacher lands on the problems; passed ones stay closed. `<details>` is native: keyboard and screen readers handle it, no script needed.
