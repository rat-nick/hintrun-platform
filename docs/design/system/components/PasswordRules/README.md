# PasswordRules

The password rules, written for a 15-year-old and shown before the first keystroke; the server marks the rule that broke.

Use on S-2, T-5, A-2, A-3 and the A-1 student-password form. Reference it from the new-password input with `aria-describedby`.

- Default: every rule with a neutral check icon.
- After a refused submit: add `is-broken` to the rule that failed, switch its icon to `circle-x`, and prepend the hidden text „Ovo pravilo nije ispunjeno:”. Also show one plain error at the field („Lozinka ima slovo sa kvačicom. Zameni č sa c…”).

Copy: „slova bez kvačica (ne č, ć, š, ž, đ)” is how students say it; list the forbidden characters as `<kbd>` so a comma is visible. For teachers (T-5, A-2) use the same list with Vi-forms.

Never echo the password back, not even masked with its real length.
