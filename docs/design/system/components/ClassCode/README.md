# ClassCode

The 10-character join code, large enough to read aloud and copy onto the board (T-2), or as a chip in lists (S-3, T-1).

```html
<div class="hr-classcode">
  <p class="hr-classcode__label">Kod za upis u kurs</p>
  <p class="hr-classcode__value"><span class="hr-sr">K 7 Q M 2 X R 4 P D</span><span aria-hidden="true">K7QM2</span><span aria-hidden="true">XR4PD</span></p>
  <p class="hr-classcode__help">Učenici ga upisuju na svojoj početnoj stranici. Velika i mala slova nisu bitna.</p>
</div>
```

- Two groups of five, split with CSS margin only: copying gives the exact 10 characters, no space.
- Atkinson Hyperlegible Mono draws 0, O, 1, I and l differently on purpose; that is why it was chosen.
- The screen-reader copy spells the code letter by letter.
- Inactive class: `hr-classcode--inactive` strikes the code through and says it does not work until reactivated.
- Chip in lists: `<span class="hr-codechip"><span>K7QM2</span><span>XR4PD</span></span>`.
