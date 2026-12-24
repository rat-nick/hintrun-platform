# Waiting

The state shown while a submission is queued or running, or a hint is being written; the page reloads itself every 2 to 3 seconds.

```html
{% if submission.status in ('queued', 'running') %}<meta http-equiv="refresh" content="2">{% endif %}
…
<div class="hr-wait" role="status">
  <span class="hr-wait__dots" style="--phase:-{{ now_ms % 1200 }}ms" aria-hidden="true"><i></i><i></i><i></i></span>
  <div>
    <p class="hr-wait__title">Proverava se…</p>
    <p class="hr-wait__text">Obično traje do 10 sekundi. Stranica se sama osvežava.</p>
    <ol class="hr-wait__steps">…Primljeno / Proverava se / Provereno…</ol>
    <p class="hr-wait__refresh"><a href="">Osveži sada</a></p>
  </div>
</div>
```

**Why it stays calm across reloads**
- `--phase` from the server (minus the current time mod 1200 ms) keeps the dots on the same beat after every reload instead of jumping back to the start.
- Same layout in every reload: same height, no content popping in. Chrome keeps the old page painted until the new one is ready, so a fast reload shows no flash.
- The steps list (Primljeno, Proverava se, Provereno) shows where the work is; queued and running only move the `aria-current="step"` marker.

**Slow state (intentional addition):** after 30 s add `hr-wait--slow`, stop the dots, say „duže nego obično” and that the result will wait in Moji pokušaji. After 2 minutes stop the meta refresh and leave only „Osveži sada”, so a stuck submission does not reload a phone forever.

`prefers-reduced-motion` stops the animation. Never use a spinner that restarts on every reload.
