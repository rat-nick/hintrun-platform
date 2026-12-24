# Alert

A short message about the whole page: a confirmation after a redirect, an import result, a system failure.

| Class | When |
|---|---|
| `hr-alert--success` | it worked: „Nastavnik je kreiran.”, „Lozinka je promenjena.” |
| `hr-alert--info` | neutral news: „Samo provera: ništa nije upisano.”, unsaved test cases on T-3 |
| `hr-alert` (neutral) | something failed that is not the user's fault: „Provera nije uspela. Greška nije do tebe.” |
| `hr-alert--error` | a problem the user must fix; add `--strong` when nothing was written (T-6) |

`role="status"` for confirmations, `role="alert"` for errors. Title in `hr-alert__title`, one or two sentences below. Every alert has an icon; the word and icon carry the meaning, the color repeats it.

**Do:** say what happened and what to do next. **Don't:** show internal reasons to students (spec: no reason why a submission failed internally).
