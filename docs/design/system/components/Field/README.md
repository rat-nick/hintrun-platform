# Field

A labelled text input, password, number with unit, textarea or class-code input, with optional help and error text.

Order inside `hr-field`: label, help (`hr-field__help`), error (`hr-field__error`), control. Link help and error to the control with `aria-describedby`; set `aria-invalid="true"` on error.

```html
<div class="hr-field {% if errors.title %}hr-field--error{% endif %}">
  <label class="hr-field__label" for="title">Naslov zadatka</label>
  <p class="hr-field__help" id="title-help">Učenici ga vide u listi zadataka. Najviše 120 znakova.</p>
  {% if errors.title %}<p class="hr-field__error" id="title-err">{{ icon('circle-alert') }}<span><span class="hr-sr">Greška: </span>{{ errors.title }}</span></p>{% endif %}
  <input class="hr-input" id="title" name="title" value="{{ form.title }}" aria-describedby="title-help{% if errors.title %} title-err{% endif %}" {% if errors.title %}aria-invalid="true"{% endif %}>
</div>
```

**Variants:** `hr-input--code` (class code: mono, uppercase display, the server normalizes case and spaces), `hr-unit` (number + unit label, for ms and MB), `hr-textarea`, `hr-textarea--io` (program input/expected output in T-3: mono, no wrapping, whitespace exact), `hr-input--short`.

**Rules from the spec:** after a failed login the username is NOT filled back in; after other refused submits keep everything except passwords. Never refill a password field. The class code is never refilled either (S-3). Inputs are 16px so phones do not zoom.

**Textarea gotcha:** the HTML parser drops one newline right after `<textarea>`. Always write `<textarea …>` + newline + `{{ value }}</textarea>` so a value that starts with an empty line survives.
