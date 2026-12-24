// The Tema menu of the header (FR-99, FR-100). An enhancement: without this script the
// header shows a plain link (see _theme_menu.html). Safe to run twice: a menu that is
// already set up is skipped. A boosted page change draws a new header: hr:navigated sets it up.
(function () {
  "use strict";

  var COLOR_SCHEME = { system: "light dark", light: "light", dark: "dark" };

  function applyTheme(value) {
    var root = document.documentElement;
    if (value === "system") {
      root.removeAttribute("data-theme");
    } else {
      root.setAttribute("data-theme", value);
    }
    var meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) {
      meta.setAttribute("content", COLOR_SCHEME[value]);
    }
  }

  function save(box, value) {
    var body = new URLSearchParams();
    body.set("theme", value);
    body.set("csrf_token", box.dataset.csrf);
    // Failing to save is not worth interrupting the page: the choice still applies here.
    fetch(box.dataset.saveUrl, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    }).catch(function () {});
  }

  function setup(box) {
    if (box.dataset.ready) {
      return;
    }
    box.dataset.ready = "true";
    var fallback = box.querySelector("[data-theme-fallback]");
    var button = box.querySelector("button[aria-haspopup]");
    var menu = box.querySelector('[role="menu"]');
    var items = Array.prototype.slice.call(menu.querySelectorAll('[role="menuitemradio"]'));
    if (fallback) {
      fallback.hidden = true;
    }
    button.hidden = false;

    function isOpen() {
      return !menu.hidden;
    }

    function open() {
      menu.hidden = false;
      button.setAttribute("aria-expanded", "true");
      var checked = items.filter(function (item) {
        return item.getAttribute("aria-checked") === "true";
      })[0];
      focusItem(checked || items[0]);
    }

    function close(returnFocus) {
      menu.hidden = true;
      button.setAttribute("aria-expanded", "false");
      if (returnFocus) {
        button.focus();
      }
    }

    function focusItem(item) {
      items.forEach(function (other) {
        other.tabIndex = other === item ? 0 : -1;
      });
      item.focus();
    }

    function choose(item) {
      var value = item.dataset.themeValue;
      var label = box.dataset.tipPrefix + ": " + item.dataset.label;
      items.forEach(function (other) {
        other.setAttribute("aria-checked", other === item ? "true" : "false");
      });
      box.dataset.pref = value;
      button.setAttribute("aria-label", label);
      button.dataset.tip = label;
      applyTheme(value);
      save(box, value);
      close(true);
    }

    button.addEventListener("click", function () {
      if (isOpen()) {
        close(false);
      } else {
        open();
      }
    });

    button.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown" && !isOpen()) {
        event.preventDefault();
        open();
      }
    });

    items.forEach(function (item, index) {
      item.addEventListener("click", function () {
        choose(item);
      });
      item.addEventListener("keydown", function (event) {
        var target = null;
        if (event.key === "ArrowDown") {
          target = items[(index + 1) % items.length];
        } else if (event.key === "ArrowUp") {
          target = items[(index - 1 + items.length) % items.length];
        } else if (event.key === "Home") {
          target = items[0];
        } else if (event.key === "End") {
          target = items[items.length - 1];
        }
        if (target) {
          event.preventDefault();
          focusItem(target);
        } else if (event.key === "Tab") {
          close(false);
        }
      });
    });

    box.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && isOpen()) {
        event.preventDefault();
        close(true);
      }
    });

    hrNav.listen(document, "click", function (event) {
      if (isOpen() && !box.contains(event.target)) {
        close(false);
      }
    });
  }

  function init() {
    document.querySelectorAll("[data-theme-menu]").forEach(setup);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  // A boosted visit draws a new header (boost.js).
  document.addEventListener("hr:navigated", init);
})();
