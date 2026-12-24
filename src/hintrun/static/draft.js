/* hintrun draft.js (FR-110, ticket 147): saves the code typed in the student editor as
   the student's draft on the server, so it comes back on S-5 and S-6 on any PC. Nothing
   is kept in browser storage: school PCs are shared.
   The editor's textarea names the save route (data-draft-url), how often it may be
   called (data-draft-every, ms) and how long leaving waits for a save (data-draft-wait,
   ms), both from config, and the latest submission the page knows (data-draft-after):
   the server refuses a save that arrives after a newer submission, so a slow save can
   never come back as a draft over the code just submitted.
   A change starts two timers: one restarted by every change (data-draft-pause, ~1 s,
   so a reload after a pause finds the code saved) and one that is not (data-draft-every,
   10 s, while typing goes on). Whichever fires first sends the code and the picked
   language, if they differ from what was sent last. A 409 naming a newer submission
   (this page was drawn before the latest submit) is answered by one more save naming it.
   Leaving the page: a form (asking for a hint, logging out, ...) or a link on this site
   waits for the save first, because a save sent while the page unloads arrives after
   the next page was drawn (or after the logout). The code form only waits for a save
   already under way; it carries the code itself. Anything else that unloads the page
   (a reload, Back, closing the tab) sends a keepalive save at beforeunload, and a
   beacon at pagehide if that was not possible.
   The note next to "Tvoj kod" ([data-draft-note]) says how it went.
   Loaded by the code_field macro; a swap that brings the editor (ticket 122) may run
   it again, so it sets itself up once and only binds new editors after that. */
(function () {
  "use strict";
  if (window.hrDraft) { window.hrDraft.attach(); return; }

  // A browser refuses a keepalive request or a beacon over 64 KiB.
  var KEEPALIVE_MAX_CHARS = 16000;
  var state = null;
  var resubmitting = false;

  function formValues(s) {
    return { code: s.ta.value, language: s.select ? s.select.value : "" };
  }

  function same(a, b) {
    return !!a && !!b && a.code === b.code && a.language === b.language;
  }

  function body(s, values) {
    var data = new FormData();
    data.append("csrf_token", s.csrf ? s.csrf.value : "");
    data.append("code", values.code);
    data.append("after", s.after);
    if (s.select) data.append("language", values.language);
    return data;
  }

  function show(s, kind) {
    var note = s.note;
    if (!note) return;
    var text = note.querySelector("[data-draft-text]");
    var icon = note.querySelector("[data-draft-icon]");
    var words = "";
    var iconClass = "i-check";
    if (kind === "saving") {
      words = note.getAttribute("data-saving");
      iconClass = "i-loader";
    } else if (kind === "failed") {
      words = note.getAttribute("data-failed");
      iconClass = "i-circle-alert";
    } else if (s.savedAt !== null) {
      var seconds = Math.max(0, Math.floor((Date.now() - s.savedAt) / 1000));
      words = seconds < 60
        ? note.getAttribute("data-saved").replace("{n}", String(seconds))
        : note.getAttribute("data-saved-min").replace("{n}", String(Math.floor(seconds / 60)));
    }
    if (!words) return;
    if (text && text.textContent !== words) text.textContent = words;
    if (icon) icon.className = "hr-icon hr-icon--sm i " + iconClass;
    note.setAttribute("data-state", kind);
    note.hidden = false;
  }

  function refreshNote(s) {
    if (s.inFlight) show(s, "saving");
    else if (s.failed) show(s, "failed");
    else if (s.savedAt !== null) show(s, "saved");
    else if (s.note) {
      // Nothing saved on this page and nothing wrong: nothing to say.
      s.note.hidden = true;
      s.note.removeAttribute("data-state");
    }
  }

  // A save goes once typing pauses (data-draft-pause), and at the latest
  // data-draft-every after the first change, however long the typing goes on.
  // `retrying`: after a failure only the long timer, so a server in trouble gets a
  // save every data-draft-every, not every pause.
  function schedule(s, retrying) {
    if (s.submitting) return;
    if (!retrying) {
      if (s.pauseTimer !== null) window.clearTimeout(s.pauseTimer);
      s.pauseTimer = window.setTimeout(fire, s.pause);
    }
    if (s.timer === null) s.timer = window.setTimeout(fire, s.every);
    function fire() {
      cancelTimer(s);
      save(s);
    }
  }

  function cancelTimer(s) {
    if (s.timer !== null) window.clearTimeout(s.timer);
    if (s.pauseTimer !== null) window.clearTimeout(s.pauseTimer);
    s.timer = null;
    s.pauseTimer = null;
  }

  function dirty(s) {
    return s.timer !== null || !!s.inFlight || !same(formValues(s), s.sent);
  }

  // Sends the current code unless it is what was sent last. The promise ends when the
  // server answered (or failed): leaving the page waits for it.
  function save(s) {
    if (s.inFlight) {
      // One save at a time; the next waits for this one and sends what is there then.
      return s.inFlight.then(function () { return save(s); });
    }
    var values = formValues(s);
    if (same(values, s.sent)) {
      // Changed back to what the server holds: nothing is missing any more.
      if (s.failed) { s.failed = false; refreshNote(s); }
      return Promise.resolve();
    }
    var retry = false;
    var retryNow = false;
    s.inFlight = fetch(s.url, {
      method: "POST",
      body: body(s, values),
      credentials: "same-origin",
      // A logged-out session is redirected to the login page: that is not a save.
      redirect: "manual",
    }).then(function (response) {
      if (response.ok) return null;
      // Only a server error is worth repeating; a refusal (closed, too long, logged
      // out) stays one until the code changes.
      retry = response.status >= 500;
      if (response.status !== 409) throw new Error("draft " + response.status);
      // 409 with the newest submission: this page was drawn before the student's
      // latest submit (Back, a second tab). Its code is still what they are typing:
      // save it once more, naming that submission.
      return response.json().catch(function () { return null; }).then(function (answer) {
        if (answer && answer.newer_submission && !s.retriedAfter) {
          s.after = String(answer.newer_submission);
          s.retriedAfter = true;
          retryNow = true;
        }
        throw new Error("draft 409");
      });
    }).then(function () {
      s.sent = values;
      s.savedAt = Date.now();
      s.failed = false;
      s.retriedAfter = false;
    }).catch(function (error) {
      if (error instanceof TypeError) retry = true;  // the network
      s.failed = !retryNow;
    }).then(function () {
      s.inFlight = null;
      if (retryNow) return save(s);  // a form waiting on this save waits for that one too
      refreshNote(s);
      // Typed while the save was under way, or a failure worth repeating.
      var changedSince = !same(formValues(s), values);
      if (changedSince) schedule(s);
      else if (s.failed && retry) schedule(s, true);
    });
    refreshNote(s);
    return s.inFlight;
  }

  // The page is unloading without having waited (a reload, Back, closing the tab).
  function sendOnLeave(s, how) {
    if (s.submitting) return;
    var values = formValues(s);
    if (same(values, s.sent) || same(values, s.leftWith)) return;
    if (values.code.length > KEEPALIVE_MAX_CHARS) return;  // the last timed save stays
    try {
      if (how === "keepalive") {
        fetch(s.url, {
          method: "POST", body: body(s, values), credentials: "same-origin",
          redirect: "manual", keepalive: true,
        }).catch(function () { /* the page is gone */ });
      } else if (!navigator.sendBeacon || !navigator.sendBeacon(s.url, body(s, values))) {
        return;
      }
      s.leftWith = values;
    } catch (e) { /* refused by the browser: the last timed save stays */ }
  }

  function within(promise, ms) {
    return Promise.race([
      promise,
      new Promise(function (resolve) { window.setTimeout(resolve, ms); }),
    ]);
  }

  // A form whose own script sends it (htmx: rating a hint) does not leave the page.
  function leavesThePage(form) {
    return !form.hasAttribute("hx-post") && !form.hasAttribute("hx-get");
  }

  function onSubmit(event) {
    var s = state;
    var form = event.target;
    if (!s || resubmitting || event.defaultPrevented || !form.requestSubmit) return;
    if (!leavesThePage(form)) return;
    var isCodeForm = form === s.ta.form;
    var waitFor = null;
    if (isCodeForm) {
      cancelTimer(s);
      waitFor = s.inFlight;
      s.submitting = true;
    } else if (dirty(s)) {
      cancelTimer(s);
      waitFor = save(s);
    }
    if (!waitFor) return;
    event.preventDefault();
    window.hrNav.defer(event);
    var submitter = event.submitter || null;
    within(waitFor, s.wait).then(function () {
      resubmitting = true;
      try {
        if (submitter) form.requestSubmit(submitter); else form.requestSubmit();
      } finally {
        resubmitting = false;
      }
    });
  }

  // A link to another page: the save goes first. boost.js holds the link back until this
  // is settled (at most a few seconds), so the next page shows the saved draft.
  function beforeLeave() {
    var s = state;
    if (!s || !dirty(s)) return null;
    cancelTimer(s);
    return within(save(s), s.wait);
  }

  // The page is replaced without an unload (a boosted visit, Back): send what is left, and
  // forget the editor that is going away.
  function leave() {
    if (!state) return;
    cancelTimer(state);
    sendOnLeave(state, "keepalive");
    state = null;
  }

  function bind(ta) {
    var form = ta.form;
    var s = {
      ta: ta,
      url: ta.getAttribute("data-draft-url"),
      every: Math.max(1000, parseInt(ta.getAttribute("data-draft-every"), 10) || 10000),
      pause: Math.max(200, parseInt(ta.getAttribute("data-draft-pause"), 10) || 1000),
      pauseTimer: null,
      retriedAfter: false,
      wait: Math.max(0, parseInt(ta.getAttribute("data-draft-wait"), 10) || 0),
      after: ta.getAttribute("data-draft-after") || "0",
      select: form ? form.querySelector("select[name=language]") : null,
      csrf: form ? form.querySelector("input[name=csrf_token]") : null,
      note: document.querySelector("[data-draft-note]"),
      sent: null,
      leftWith: null,
      savedAt: null,
      failed: false,
      inFlight: null,
      timer: null,
      submitting: false,
    };
    // What the server drew is what it holds, unless it is the code of a refused submit,
    // which may be newer than the draft: then it is saved after the usual pause.
    // defaultValue, not value: a browser that restores form fields on reload must not
    // make a restored edit look saved.
    if (!ta.hasAttribute("data-draft-unsaved")) {
      s.sent = { code: ta.defaultValue, language: "" };
      if (s.select) {
        var selected = s.select.querySelector("option[selected]");
        s.sent.language = selected ? selected.value : s.select.value;
      }
    }
    var age = ta.getAttribute("data-draft-age");
    if (age !== null && !isNaN(parseInt(age, 10))) {
      s.savedAt = Date.now() - parseInt(age, 10) * 1000;
      refreshNote(s);
    }
    function changed() {
      s.submitting = false;
      schedule(s);
    }
    ta.addEventListener("input", changed);
    if (s.select) s.select.addEventListener("change", changed);
    if (!same(formValues(s), s.sent)) schedule(s);
    state = s;
  }

  function attach() {
    var areas = document.querySelectorAll("textarea[data-draft-url]");
    for (var i = 0; i < areas.length; i++) {
      if (areas[i].hasAttribute("data-draft-bound")) continue;
      areas[i].setAttribute("data-draft-bound", "");
      bind(areas[i]);
    }
    // A swap replaced the note with a fresh, hidden one: say the state again.
    if (state && state.note !== document.querySelector("[data-draft-note]")) {
      state.note = document.querySelector("[data-draft-note]");
      if (state.savedAt !== null || state.failed) refreshNote(state);
    }
  }

  window.hrDraft = { attach: attach };
  if (!window.fetch || !window.FormData || !window.Promise) return;
  document.addEventListener("submit", onSubmit, true);
  window.hrNav.beforeLeave(beforeLeave, { persist: true });
  window.hrNav.onLeave(leave, { persist: true });
  window.addEventListener("beforeunload", function () { if (state) sendOnLeave(state, "keepalive"); });
  window.addEventListener("pagehide", function () { if (state) sendOnLeave(state, "beacon"); });
  // Back to this page from the browser's cache: what went at leaving may never have
  // been stored, so it is saved again if it still differs.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted || !state) return;
    state.leftWith = null;
    state.submitting = false;
    if (!same(formValues(state), state.sent)) schedule(state);
  });
  window.setInterval(function () {
    if (state && !document.hidden && state.savedAt !== null && !state.inFlight && !state.failed) show(state, "saved");
  }, 1000);
  attach();
  // The result page brings the editor in after it loaded (ticket 122).
  var page = document.querySelector("[data-result-key]");
  if (page && window.MutationObserver) {
    new MutationObserver(attach).observe(page, { childList: true, subtree: true });
  }
})();
