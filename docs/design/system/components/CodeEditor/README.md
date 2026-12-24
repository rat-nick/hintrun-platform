# CodeEditor

Where students write code (S-5) and teachers write the reference solution (T-3): a plain textarea that `editor.js` upgrades with line numbers, Python colors, Tab indenting and auto-indent.

```html
<div class="hr-editor">
  <label class="hr-field__label" for="code">Tvoj kod</label>
  <p class="hr-field__help" id="code-help">Počinje od pokušaja 3. Izmeni ga i pošalji kao novi pokušaj.</p>
  <div class="hr-editor__frame">
    <textarea class="hr-editor__input" id="code" name="code" rows="14" wrap="off" spellcheck="false"
      autocapitalize="off" autocomplete="off" autocorrect="off" data-max="20000" aria-describedby="code-help code-keys">
{{ code }}</textarea>
  </div>
  <p class="hr-editor__bar"><span class="hr-editor__keys" id="code-keys"><kbd>Tab</kbd> uvlači red · <kbd>Esc</kbd> pa <kbd>Tab</kbd> izlazi iz editora</span><span class="hr-editor__count" data-count>Najviše 20.000 znakova</span></p>
</div>
<script src="{{ url_for('static', filename='editor.js') }}" defer></script>
```

(The newline after `<textarea …>` is required: the parser eats exactly one, so a value starting with an empty line survives.)

**Without JavaScript:** a monospace textarea, tab size 4, no wrapping, resizable. Typing works everywhere, phones included.

**With editor.js** (copy `components/CodeEditor/editor.js` into your static folder; no dependencies, about 7 KB):
- gutter with line numbers, IDLE colors drawn in a layer under a transparent textarea. The textarea stays the form field, so the submitted text is the same either way;
- Tab indents to the next multiple of 4 spaces, Shift+Tab unindents, both work on a multi-line selection;
- Enter keeps the indent and adds 4 spaces after a line ending in `:`; Backspace in leading spaces removes one level;
- Esc then Tab leaves the editor. Capturing Tab is otherwise a keyboard trap (WCAG 2.1.2), which the spec's AA requirement forbids; the hint under the editor says how to leave;
- edits go through `execCommand("insertText")`, so Ctrl+Z still works;
- a live character counter against `data-max`.

**Spec rules:** start with the latest submission and say which attempt it is (help text). After a refused submit, put the sent code back. The 20,000 limit is enforced by the server; the counter only warns.
