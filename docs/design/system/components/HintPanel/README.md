# HintPanel

The student's hint area on S-6: exactly one of eight states, chosen by the server.

| State | Markup | Copy (meaning) |
|---|---|---|
| can ask | `hr-hint` + form with `hr-btn--secondary` | „Zatraži savet” · „Danas ti je ostalo 17 od 20 saveta.” |
| asked, waiting | Waiting component, page reloads | „Savet se piše…” |
| shown | `hr-hint hr-hint--shown` | hint text (≤500 chars), which test it is about, rating form |
| shown, rated | `hr-hint--shown` + `hr-rate__done` | „Tvoja ocena: pomogao je.” Final, no buttons |
| all passed | `hr-hint hr-hint--quiet` | „Svi testovi su prošli, savet ti ne treba.” |
| already solved | `hr-hint--quiet` | „Ovaj zadatak je već rešen u pokušaju 4.” |
| daily limit | `hr-hint--quiet` | „Svih 20 saveta za danas je iskorišćeno. Novi stižu posle ponoći.” |
| unavailable | `hr-hint--quiet` | „Savet za ovaj pokušaj nije dostupan.” Nothing about why |

**The highlighter is reserved.** `hint-fill` and `hint-mark` paint only a hint the student can actually read. Every other state is a quiet dashed box, so yellow always means „here is your hint”.

**Rating:** one form, two submit buttons with `name="rating"` and values `up`/`down`. After rating, replace the buttons with the choice; it cannot change.

**Which test:** name a visible test („Odnosi se na test 4, „Prazan unos”.”); for a hidden test say only „jedan od skrivenih testova”.

„Zatraži savet” is secondary on purpose: the page's primary action is fixing the code. A hint is help, not the default next step.

**Privacy:** never show a rejected hint, the leak rule, a model error or a budget message to a student. „Unavailable” covers all of them.
