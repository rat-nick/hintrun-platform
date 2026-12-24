# IOBlock

Program input, expected output, actual output or error output, with every space and line break kept.

```html
<div class="hr-io">
  <div class="hr-io__head"><span class="hr-io__label">Ulaz</span><span class="hr-io__meta">1 red</span></div>
  {% if text %}<pre class="hr-io__body">
{{ text }}</pre>{% else %}<p class="hr-io__empty">(prazno: program ne dobija ulaz)</p>{% endif %}
</div>
```

- **Leading newline:** always put a newline right after `<pre class="hr-io__body">`. The HTML parser removes exactly one there; without it, a test whose input starts with an empty line would lose that line on screen (spec T-3: empty lines at the start matter).
- **Empty is not blank:** an empty value gets `hr-io__empty` in italics outside the `<pre>`, so „nothing” never looks like a rendering bug.
- Put input and expected output side by side with `hr-io-pair`; it stacks on phones.
- On T-5b, wrap the first line where actual output differs from expected in `<mark>` and say „razlika u redu N” in the meta. That is an intentional addition: it saves the teacher a manual diff.
- `hr-io--error` for stderr. Long blocks scroll inside (max 360px tall).

S-5 shows only the first visible test. Never render a hidden test's name, input or output to a student.
