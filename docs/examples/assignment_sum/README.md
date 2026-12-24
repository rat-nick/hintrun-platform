# Example assignment: sum of numbers

A complete assignment you can copy and edit. Three files:

| File | Goes where | Notes |
|---|---|---|
| `description.md` | what students read | plain text, UTF-8, any language |
| `tests.yaml` | the test cases | validated when you create the assignment |
| `solution.py` | the reference solution | optional, never shown to students |

## Create it

```bash
# Prints the class code. Keep it: students join with it.
uv run hintrun-cli create-class teacher@example.com "10B"

# Prints the new assignment's id. The assignment starts closed.
uv run hintrun-cli create-assignment CLASSCODE "Sum of numbers" \
    docs/examples/assignment_sum/description.md \
    docs/examples/assignment_sum/tests.yaml \
    --reference-file docs/examples/assignment_sum/solution.py

# Check the cases first, then let students submit.
uv run hintrun-cli open-assignment ASSIGNMENT_ID
uv run hintrun-cli close-assignment ASSIGNMENT_ID
```

`--time-limit-ms` and `--memory-limit-mb` default to the sandbox values in
`config.toml`.

## Writing the description

The assignment page shows the description as plain text and keeps its line breaks.
Markdown is not rendered yet, so `#`, `**` and backticks would
show up as typed. Write it as ordinary text, as this example does. The example is in
Serbian because the students' pages are.

## Test file format

Each case has a `name`, an `input` (what the program reads from stdin) and an
`expected_output` (what it must print). `hidden: true` is optional.

- **Quote or use blocks for text.** `|` keeps line breaks and is the easiest way to
  write multi-line input. A bare `5`, `no` or `yes` is read as a number or a boolean
  and the file is rejected.
- **Names** are unique and at most 100 characters.
- **Limits:** at most 100 cases, at most 1000 characters in each input and each
  expected output, at most 256 KB for the whole file.
- **Unknown fields are rejected**, so a typo like `expected_ouput` is an error and
  not a silently ignored line.
- **Hidden cases** show students only that the case failed. Keep at least one, since
  hidden cases are what stops a program that hardcodes the visible answers.

## How output is compared

Forgiven: `\r\n` versus `\n`, trailing spaces on a line and blank lines at the end.
Everything else is exact: letter case, spaces inside a line, number formatting,
blank lines in the middle and indentation. So a trailing newline in
`expected_output` does not matter, but `6.0` does not match `6`.

## After creating

There is no command to edit a test file. If a case is wrong, create a corrected
assignment and leave the old one closed. Check the cases before you open it.
