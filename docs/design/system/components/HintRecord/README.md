# HintRecord

The teacher's view of the hint on one submission (T-5b): shown, rejected by the leak check, failed, or not requested.

| State | Markup |
|---|---|
| shown | `hr-hintlog hr-hintlog--shown` + tag `hr-tag--hint` „Prikazan učeniku” + rating tag + test, model, prompt version, time |
| rejected | `hr-hintlog hr-hintlog--rejected` + tag `hr-tag--rejected` „Odbijen, učenik ga nije video” + `hr-hintlog__rule` naming the rule |
| failed | `hr-hintlog hr-hintlog--failed` + „Nije napravljen” + the error reason |
| not requested | `hr-hintlog hr-hintlog--none` + „Nije tražen” |

A rejected hint must be impossible to mistake for one the student saw (spec T-5b), so it never uses the highlighter: dashed vermillion border, hatched ground, its text boxed and muted, and the words „učenik ga nije video” in the tag. Three independent cues, none of them color alone.

Hint text keeps its line breaks (`white-space: pre-wrap`).
