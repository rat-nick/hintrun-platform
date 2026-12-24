# PageHeader

Breadcrumbs, the page's one h1, a meta line, and the page's main actions.

**Use on** every page. Breadcrumbs answer the student's question „am I in the right class?” (S-4, S-5, S-6, S-7 always show the class name).

```html
<div class="hr-pagehead">
  <nav class="hr-crumbs" aria-label="Putanja"><ol>
    <li><a href="…">Moji razredi</a></li><li><a href="…">{{ course.name }}</a></li>
    <li aria-current="page">{{ assignment.title }}</li>
  </ol></nav>
  <div class="hr-pagehead__row">
    <h1 class="hr-pagehead__title">{{ assignment.title }}</h1>
    <div class="hr-pagehead__actions">…buttons…</div>
  </div>
  <p class="hr-pagehead__meta">…tags and facts…</p>
</div>
```

**Rules:** one `hr-btn--primary` at most, for what the page is for („Popravi ovo rešenje” on S-6, „Novi zadatak” on T-2). The last crumb is the current page and is not a link. Under 600px actions stretch to full width so they stay thumb-sized.
