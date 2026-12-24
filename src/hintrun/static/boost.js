// NFR-20: moving between pages does not reload the document (htmx hx-boost on <body>), and
// Back asks the server again. Loaded in <head> after htmx, before every other script.
//
// A boosted visit swaps the content of <body>. Scripts inside the new body run again
// (htmx evaluates them, in order); scripts in <head> never do. So:
//   - a script that serves one page sits in the body and sets itself up on every run;
//   - what it puts on document, window or <body> goes through hrNav.listen / hrNav.every,
//     which are undone before the next page is swapped in, so nothing runs twice;
//   - what it must do before the user leaves (save a draft) goes through hrNav.beforeLeave
//     (a link waits for it) and hrNav.onLeave (sent at once, no waiting).
// A script that keeps one instance for the whole session (draft.js) passes persist: true.
(function () {
  "use strict";
  if (!window.htmx) return;

  var WAIT_MS = 3000;
  window.htmx.config.historyCacheSize = 0;

  var page = { cleanups: [], gates: [], leaves: [] };
  var kept = { gates: [], leaves: [] };

  function keep(list, fn, options) {
    (options && options.persist ? kept[list] : page[list]).push(fn);
  }

  function attempt(fn) {
    try { return fn(); } catch (e) { return null; }
  }

  window.hrNav = {
    // addEventListener that is removed again when the page is left.
    listen: function (target, type, fn, options) {
      target.addEventListener(type, fn, options);
      page.cleanups.push(function () { target.removeEventListener(type, fn, options); });
    },
    every: function (fn, ms) {
      var id = window.setInterval(fn, ms);
      page.cleanups.push(function () { window.clearInterval(id); });
    },
    // fn() may return a promise: a link followed from the page waits for it (at most 3 s).
    beforeLeave: function (fn, options) { keep("gates", fn, options); },
    // fn() runs when the page is left by any way: link, form, Back.
    onLeave: function (fn, options) { keep("leaves", fn, options); },
    // A script that takes over a submit and repeats it later (requestSubmit) calls this on
    // the first one, from a capture listener on document: htmx, which listens on the form,
    // never sees it, so it sends the repeat once and still knows which button was pressed.
    defer: function (event) { event.stopPropagation(); },
  };

  function leave() {
    page.leaves.concat(kept.leaves).forEach(attempt);
  }

  function cleanup() {
    page.cleanups.forEach(attempt);
    page = { cleanups: [], gates: [], leaves: [] };
  }

  var here = location.pathname + location.search;

  // A link waits for the page's saves (draft, form autosave) before the next page is asked.
  document.addEventListener("htmx:confirm", function (event) {
    var link = event.detail.elt;
    if (!link || link.tagName !== "A" || link.hasAttribute("hx-get")) return;
    var waits = page.gates.concat(kept.gates).map(attempt);
    if (waits.length === 0) return;
    event.preventDefault();
    var timeout = new Promise(function (resolve) { window.setTimeout(resolve, WAIT_MS); });
    Promise.race([Promise.all(waits), timeout]).then(function () {
      event.detail.issueRequest(true);
    });
  });

  // A browser drops the page it was loading when another link is followed; htmx would let
  // both answers arrive and show whichever came last. The newer visit replaces the older.
  var visiting = null;

  document.addEventListener("htmx:beforeRequest", function (event) {
    var detail = event.detail;
    if (!detail.boosted) return;
    if (visiting) visiting.abort();
    visiting = detail.xhr;
  });

  document.addEventListener("htmx:afterRequest", function (event) {
    if (visiting === event.detail.xhr) visiting = null;
  });

  // The root's own attributes are not part of what htmx swaps: copy the ones that differ
  // from page to page (the theme, the language, the page's body class).
  function syncRoot(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var root = document.documentElement;
    ["data-theme", "lang"].forEach(function (name) {
      var value = doc.documentElement.getAttribute(name);
      if (value === null) root.removeAttribute(name);
      else root.setAttribute(name, value);
    });
    // The early workspace classes (workspace-early.js) belong to the page just left.
    root.classList.remove("hr-pre-task", "hr-pre-side");
    document.body.className = doc.body.className;
    var meta = document.querySelector('meta[name="color-scheme"]');
    var next = doc.querySelector('meta[name="color-scheme"]');
    if (meta && next) meta.setAttribute("content", next.getAttribute("content") || "");
  }

  document.addEventListener("htmx:beforeSwap", function (event) {
    var detail = event.detail;
    // Only a boosted visit replaces the page; htmx.ajax and polls aimed at <body> do not.
    if (!detail.boosted) return;
    // A newer visit was started while this answer was on its way: that one is the page.
    if (visiting && visiting !== detail.xhr) {
      event.preventDefault();
      return;
    }
    var type = detail.xhr ? detail.xhr.getResponseHeader("Content-Type") || "" : "";
    if (!detail.shouldSwap && type.indexOf("text/html") === 0 && detail.serverResponse) {
      // A refused form (400, 403, 404, 500) is a page too: show it as the browser would.
      detail.shouldSwap = true;
      detail.isError = false;
    }
    if (!detail.shouldSwap) return;
    leave();
    cleanup();
    syncRoot(detail.serverResponse);
  });

  // Back and Forward: htmx asks the server (history cache off) and swaps the body without
  // htmx:beforeSwap. popstate has already sent what the page had left to send.
  document.addEventListener("htmx:historyCacheMissLoad", function (event) {
    cleanup();
    syncRoot(event.detail.serverResponse);
  });

  function arrived() {
    here = location.pathname + location.search;
    document.dispatchEvent(new Event("hr:navigated"));
  }

  document.addEventListener("htmx:afterSettle", function (event) {
    if (event.detail.boosted && event.detail.target === document.body) arrived();
  });
  document.addEventListener("htmx:historyRestore", arrived);

  // Back and Forward: the page is about to be replaced; a hash change is not that.
  window.addEventListener("popstate", function () {
    if (location.pathname + location.search !== here) leave();
  });

  // The server could not be reached: let the browser show what it would have shown.
  document.addEventListener("htmx:sendError", function (event) {
    var info = event.detail.pathInfo;
    if (info && event.detail.boosted && event.detail.requestConfig.verb === "get" && info.requestPath) location.assign(info.requestPath);
  });
})();
