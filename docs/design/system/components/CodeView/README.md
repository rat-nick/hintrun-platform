# CodeView

Read-only Python with line numbers and IDLE-style colors, for the student's submitted code (S-6) and the teacher's view (T-5b).

Render with Pygments on the server. No JavaScript.

```python
from pygments import highlight
from pygments.lexers import PythonLexer
from pygments.formatters import HtmlFormatter
from markupsafe import Markup

def code_html(src: str) -> Markup:
    # stripnl=False: Pygments drops leading empty lines by default, which shifts every
    # line number away from the line numbers in Python's error message.
    html = highlight(src, PythonLexer(stripnl=False), HtmlFormatter(linespans="L", wrapcode=True))
    return Markup(html[html.index("<code>"):html.rindex("</code>") + 7])
```

```html
<pre class="hr-code" tabindex="0" aria-label="Tvoj kod, pokušaj {{ n }}">{{ code_html(sub.code) }}</pre>
```

- Every line gets `id="L-n"`. Link the line numbers in an error message to `#L-n`: the browser scrolls there and `:target` highlights the line. Add `is-marked` to the line the first crash points at, so it is marked even without a click.
- Line numbers are CSS counters: copying the code never copies them. They stay pinned while the code scrolls sideways.
- The block scrolls horizontally inside itself; the page never does. `tabindex="0"` lets keyboard users scroll it.
- Tabs render 4 wide; spaces, tabs and empty lines are shown exactly as submitted.

Colors follow IDLE (keywords orange, builtins purple, strings green, comments red, def names blue) because that is what students read at school; each is darkened to 4.5:1.
