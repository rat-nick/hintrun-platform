# AppHeader

The full-width bar at the top of every page: wordmark, main navigation, who is logged in, theme, and logout. Compact: 56px tall, actions as icons with tooltips.

**Use on** every page, including login and error pages (signed out it shows the wordmark, Tema, „EN” and „Prijava”).

**Layout:** always full width, 16px side padding, at least 56px tall. The wordmark sits in the same place on every page, whatever the width of the content below it. Breadcrumbs and the page title belong to the page (PageHeader), not to the bar.

**The consumer provides:** the role, the user's full name and initials, which nav item is current (or none), and a CSRF token for the logout form.

```html
<header class="hr-header"><div class="hr-header__inner">
  <a class="hr-header__brand" href="{{ url_for('home') }}" aria-label="hintrun, početna">hintrun</a>
  <nav class="hr-header__nav" aria-label="Glavni meni">
    <a href="{{ url_for('teacher.courses') }}" {% if section == 'courses' %}aria-current="page"{% endif %}>Kursevi</a>
    <a href="{{ url_for('teacher.import') }}">Uvoz učenika</a>
    {% if user.is_admin %}<a href="{{ url_for('admin.dashboard') }}">Administracija</a>{% endif %}
  </nav>
  <div class="hr-header__who">
    <a class="hr-header__account hr-tip" href="{{ url_for('account') }}" data-tip="Moj nalog · {{ role_label }}"
       aria-label="Moj nalog: {{ user.name }}, {{ role_label }}" {% if section == 'account' %}aria-current="page"{% endif %}>
      <span class="hr-avatar" aria-hidden="true">{{ user.initials }}</span>
      <span class="hr-header__name">{{ user.name }}</span>
    </a>
    {% if user.is_admin %}<span class="hr-role hr-role--admin">Admin</span>{% endif %}
    {% include "partials/theme_menu.html" %}  {# icon button, see Tema #}
    <form method="post" action="{{ url_for('auth.logout') }}">{{ csrf() }}
      <button class="hr-iconbtn hr-tip" type="submit" data-tip="Odjavi se" aria-label="Odjavi se">{{ icon('log-out') }}</button>
    </form>
  </div>
</div></header>
```

**Icons or words.** Use an icon alone only where the icon is unambiguous on its own: theme (monitor, sun or moon: it shows the current choice), account (the person's initials), logout (the exit arrow). Navigation stays as words, because no icon says „Uvoz učenika”. „Prijava” stays a word for signed-out visitors: it is the page's main action. The language switch is the text „EN” (or „SR” in English), never a flag.

**Tooltips** (`.hr-tip[data-tip]`): shown on hover after 350 ms and at once on keyboard focus, drawn with CSS only, hidden while the button's menu is open. They are a help for sighted mouse and keyboard users, never the only label: every icon button also has `aria-label` with the same words, and nothing that matters is only in a tooltip. Touch screens don't show tooltips, so the icon choice above must work without them. This is the app-wide pattern for icon buttons (code toolbar, row actions), not just the header.

**Who is logged in:** the initials in a circle, followed by the full name on screens wider than 720px. The name matters on shared school PCs: nobody should submit on a classmate's session. The role (Učenik, Nastavnik) is in the account link's tooltip and label; the navigation already shows it. Only the administrator gets a visible filled „Admin” badge, as a warning that this account sees every class.

**Navigation:** students get „Moji predmeti” (with one predmet, the link opens it directly). Teachers: „Kursevi”, „Uvoz učenika”. Admins add „Administracija”. The current item has `primary-soft` fill, `primary` text and a 3px bottom bar.

**Tema:** a 44×44 icon button showing the current choice opens a menu of three options (Kao na uređaju, Svetla, Tamna), each with a one-line hint; the current one is checked. Choosing applies at once, without a reload, and saves in the background. Markup: `button[aria-haspopup=menu][aria-expanded][aria-label="Tema: …"]` + `role=menu` with `role=menuitemradio[aria-checked]`; Esc and a click outside close it, arrow keys move between options. Without JavaScript the button is a link to Moj nalog. Signed-out pages show it too.

**Narrow screens (≤ 720px):** the name hides (initials stay), the navigation moves to a second row and scrolls sideways if it must. Account, Tema and logout always stay on the first row.

**Do:** logout as a visible POST button (a GET link can be triggered by prefetching); every icon button at least 44×44. **Don't:** hide account or logout behind a menu, or use an icon without `aria-label`. Menus are fine for settings such as Tema.
