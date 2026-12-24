# Score

How many tests passed out of all tests, as a big number with a bar, or inline in a table.

Big (`hr-score`): S-6 top of the Testovi panel. Inline (`hr-score--inline`): S-7, T-4, T-5b attempt lists.

The text is the information („5 / 8, testova je prošlo”); the bar is a glance aid, `role="img"` with an aria-label repeating the sentence, or `aria-hidden` when the number is right beside it. Set the fill with `style="--v:62.5%"`.

All passed: say it in words („Svi testovi su prošli. Zadatak je rešen.”). Hidden tests count in the total, as the spec asks.

If your Content-Security-Policy blocks inline styles, render the width as a class from a fixed set (`--v` in 5% steps) instead.
