/* hintrun form-autosave.js (FR-114, ticket 173): the assignment form keeps what the
   teacher types. A field is sent about a second after the last keystroke (data-pause,
   from config) and when the teacher leaves it. Only changed fields are sent; the rows
   of the tests, the two web fields and the example are one unit each. The answer is a
   small HTML fragment (_autosave_result.html): the fields that were not saved, with
   their messages, which are drawn under the fields; the rest was saved.
   The note in the page head ([data-form-note]) says how it went: "Sve izmene su
   sačuvane · pre N s", "Čuva se…", or "Nije sačuvano" with a retry link. Nothing goes to
   browser storage: school PCs are shared (as for the student's draft, draft.js).
   Without JavaScript none of this runs and "Dalje" and "Nazad" save the step (ticket
   172). After a save that restarted the reference check, the example line under the
   solution is fetched again (htmx keeps polling it while the check runs). */
(function () {
  "use strict";
  var form = document.querySelector("form[data-autosave-url]");
  if (!form || !window.fetch || !window.FormData || !window.Promise) return;

  var url = form.getAttribute("data-autosave-url");
  var pause = Math.max(200, parseInt(form.getAttribute("data-autosave-pause"), 10) || 1000);
  var exampleUrl = form.getAttribute("data-example-url");
  var note = document.querySelector("[data-form-note]");
  var skip = ["csrf_token", "step", "go", "action", "kind", "yaml_paste", "remove_case",
    "database_file", "case_count"];
  // Fields saved together: any change sends all of the group.
  var groups = [
    function (name) { return /^case-\d+-/.test(name) || name === "case_count"; },
    function (name) { return name === "database_sql" || name === "cases_yaml"; },
    function (name) { return name === "example_input" || name === "example_output"; },
  ];
  // The bottom bar says it saves by itself, now that this script runs.
  var barText = document.querySelector("[data-savebar-text]");
  if (barText) barText.textContent = barText.getAttribute("data-autosave-text");
  var timer = null;
  var inFlight = null;
  var sent = {};
  var savedAt = null;
  var failed = false;
  var notSaved = "";
  var submitting = false;
  var reloadPending = false;
  var reloading = false;
  var pressing = false;

  function tracked(el) {
    return el && el.name && el.type !== "file" && el.type !== "submit"
      && el.type !== "button" && el.type !== "hidden" && skip.indexOf(el.name) < 0
      && el.form === form && !el.closest("[data-no-autosave]");
  }

  function valueOf(el) {
    if (el.type === "checkbox") return el.checked ? "1" : "0";
    return el.value;
  }

  function current() {
    var values = {};
    var els = form.elements;
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (el.name === "case_count") { values[el.name] = el.value; continue; }
      if (!tracked(el)) continue;
      if (el.type === "radio" && !el.checked) continue;
      values[el.name] = valueOf(el);
    }
    return values;
  }

  // The fields to send: each one that differs from what was sent last, plus the rest of
  // its group.
  function changes(values) {
    var out = {};
    var names = Object.keys(values);
    names.forEach(function (name) {
      if (name === "case_count" || sent[name] === values[name]) return;
      var group = groups.filter(function (g) { return g(name); })[0];
      if (!group) { out[name] = values[name]; return; }
      names.forEach(function (other) { if (group(other)) out[other] = values[other]; });
    });
    return out;
  }

  function dirty() {
    return timer !== null || !!inFlight || Object.keys(changes(current())).length > 0;
  }

  function show(kind) {
    if (!note) return;
    var text = note.querySelector("[data-form-text]");
    var icon = note.querySelector("[data-form-icon]");
    var retry = note.querySelector("[data-form-retry]");
    var words = "";
    var iconClass = "i-check";
    if (kind === "saving") {
      words = note.getAttribute("data-saving");
      iconClass = "i-loader";
    } else if (kind === "failed") {
      words = notSaved
        ? note.getAttribute("data-not-saved").replace("{field}", notSaved)
        : note.getAttribute("data-failed");
      iconClass = "i-circle-alert";
    } else {
      var seconds = Math.max(0, Math.floor((Date.now() - (savedAt || Date.now())) / 1000));
      words = seconds < 60
        ? note.getAttribute("data-saved").replace("{n}", String(seconds))
        : note.getAttribute("data-saved-min").replace("{n}", String(Math.floor(seconds / 60)));
    }
    if (text && text.textContent !== words) text.textContent = words;
    if (icon) icon.className = "hr-icon hr-icon--sm i " + iconClass;
    if (retry) retry.hidden = kind !== "failed";
    note.setAttribute("data-state", kind);
    note.hidden = false;
  }

  function schedule() {
    if (submitting) return;
    if (timer !== null) window.clearTimeout(timer);
    timer = window.setTimeout(function () { timer = null; save(); }, pause);
  }

  function clearErrors() {
    var old = form.querySelectorAll("[data-autosave-error]");
    for (var i = 0; i < old.length; i++) {
      var field = old[i].closest(".hr-field, .hr-panel, fieldset") || old[i].parentNode;
      old[i].remove();
      if (field && field.classList) field.classList.remove("hr-field--error");
    }
  }

  function drawError(id, message) {
    var target = document.getElementById(id);
    if (!target) return;
    var holder = target.closest(".hr-field, fieldset, .hr-panel") || target.parentNode;
    var p = document.createElement("p");
    p.className = "hr-field__error";
    p.setAttribute("data-autosave-error", "");
    p.innerHTML = '<span class="hr-icon i i-circle-x" aria-hidden="true"></span><span></span>';
    p.lastChild.textContent = message;
    holder.insertBefore(p, holder.querySelector("input, textarea, select, .hr-editor") || null);
    if (holder.classList) holder.classList.add("hr-field--error");
  }

  function answered(html, values, sentNow) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var root = doc.querySelector("[data-autosave]");
    if (!root) throw new Error("no answer");
    clearErrors();
    var bad = root.querySelectorAll("p[data-field]");
    var labels = [];
    var refused = {};
    for (var i = 0; i < bad.length; i++) {
      var label = bad[i].getAttribute("data-label");
      if (labels.indexOf(label) < 0) labels.push(label);
      drawError(bad[i].getAttribute("data-field"), bad[i].textContent.trim());
      refused[bad[i].getAttribute("data-field")] = true;
    }
    if (root.getAttribute("data-saved") !== "1") {
      failed = true;
      notSaved = labels.join(", ");
      return;
    }
    // What was sent is saved, except the fields named; those are tried again when typed in.
    Object.keys(sentNow).forEach(function (name) { sent[name] = sentNow[name]; });
    Object.keys(sentNow).forEach(function (name) {
      if (refused[fieldId(name)]) delete sent[name];
    });
    failed = false;
    notSaved = labels.join(", ");
    if (labels.length) failed = true;
    savedAt = Date.now();
    if (root.getAttribute("data-check-moved") === "1") refreshExample();
    if (root.getAttribute("data-example-made") === "1") reloadPending = true;
  }

  function fieldId(name) {
    var el = form.elements[name];
    return el && el.id ? el.id : name;
  }

  function refreshExample() {
    var line = document.getElementById("primer-linija");
    if (!line || !exampleUrl || !window.htmx) return;
    window.htmx.ajax("GET", exampleUrl, { target: "#primer-linija", swap: "outerHTML" });
  }

  // The example became the first test: draw the page again, so the test is a row of the
  // editor and the example fields are gone. Not while the teacher is still typing or has a
  // button down, and not while Dalje or Nazad is posting: the reload would cancel that
  // navigation (ticket 181). A reload takes a moment to commit; a key or a press that
  // arrives in that moment is not lost: interrupt() stops the reload and it is tried again
  // later (ticket 185).
  function reloadWhenQuiet() {
    if (!reloadPending || dirty() || submitting || pressing || reloading) return;
    submitting = true;
    reloading = true;
    window.location.reload();
  }

  function interrupt() {
    if (!reloading) return;
    reloading = false;
    submitting = false;
    window.stop();
    window.setTimeout(reloadWhenQuiet, 1000);
  }

  hrNav.listen(document, "pointerdown", function () { interrupt(); pressing = true; }, true);
  function released() {
    pressing = false;
    window.setTimeout(reloadWhenQuiet, 1000);
  }
  hrNav.listen(document, "pointerup", released, true);
  hrNav.listen(document, "pointercancel", released, true);
  hrNav.listen(document, "keydown", interrupt, true);

  // "Generiši testove" is drawn disabled while the example is not checked yet: when the
  // example line has its answer, draw the page again so the card can be used (FR-116).
  // The card carries data-ai-waits only while that answer decides it.
  hrNav.listen(document.body, "htmx:afterSettle", function () {
    var line = document.getElementById("primer-linija");
    if (!line || line.hasAttribute("hx-get") || !document.querySelector("[data-ai-waits]")) return;
    reloadPending = true;
    reloadWhenQuiet();
  });

  function save() {
    if (inFlight) { return inFlight.then(save); }
    var values = current();
    var out = changes(values);
    if (Object.keys(out).length === 0) { refresh(); return Promise.resolve(); }
    var data = new FormData();
    data.append("csrf_token", form.querySelector("input[name=csrf_token]").value);
    Object.keys(out).forEach(function (name) { data.append(name, out[name]); });
    var sentNow = {};
    Object.keys(out).forEach(function (name) { sentNow[name] = out[name]; });
    var retryLater = false;
    show("saving");
    inFlight = fetch(url, { method: "POST", body: data, credentials: "same-origin", redirect: "manual" })
      .then(function (response) {
        if (!response.ok && response.status !== 409) {
          retryLater = response.status >= 500;
          throw new Error("autosave " + response.status);
        }
        return response.text().then(function (html) { answered(html, values, sentNow); });
      }).catch(function (error) {
        failed = true;
        if (error instanceof TypeError) retryLater = true;
      }).then(function () {
        inFlight = null;
        refresh();
        reloadWhenQuiet();
        if (!failed && dirty()) schedule();
        // A server in trouble or a lost connection: try again in a while.
        else if (failed && retryLater) window.setTimeout(save, 10000);
      });
    return inFlight;
  }

  function refresh() {
    if (inFlight) show("saving");
    else if (failed) show("failed");
    else if (savedAt !== null) show("saved");
  }

  function onChange(event) {
    if (!tracked(event.target)) return;
    interrupt();
    submitting = false;
    schedule();
  }

  function onLeaveField(event) {
    if (!tracked(event.target) || !dirty()) return;
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    save();
  }

  // Dalje, Nazad and the step bar post the whole step: nothing else needs to be sent.
  // An autosave still on its way would reach the server after the post and put the older
  // values back, so the post waits for it (ticket 181).
  var postAllowed = false;
  // On document, in the capture phase: htmx listens on the form itself and would send
  // the first submit before this could hold it back.
  hrNav.listen(document, "submit", function (event) {
    if (event.target !== form) return;
    submitting = true;
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    if (!inFlight || postAllowed || !form.requestSubmit) return;
    event.preventDefault();
    hrNav.defer(event);
    var button = event.submitter;
    inFlight.then(function () {
      postAllowed = true;
      form.requestSubmit(button);
    });
  }, true);
  form.addEventListener("input", onChange);
  form.addEventListener("change", onChange);
  form.addEventListener("focusout", onLeaveField);
  if (note) {
    var retry = note.querySelector("[data-form-retry]");
    if (retry) retry.addEventListener("click", function (event) {
      event.preventDefault();
      failed = false;
      sent = {};
      // Everything is sent again: the failure may have been any field.
      save();
    });
  }
  // A link out of the page waits for the save, at most a few seconds (boost.js, NFR-20).
  hrNav.beforeLeave(function () {
    if (submitting || !dirty()) return null;
    if (timer !== null) window.clearTimeout(timer);
    timer = null;
    return save();
  });
  // The page is drawn from what the server holds: that is what was sent.
  sent = current();
  hrNav.every(function () { if (!inFlight && !failed && savedAt !== null && !document.hidden) show("saved"); }, 1000);
  function sendWhatIsLeft() {
    // A reload within the pause: send what is left without waiting for the answer.
    var out = changes(current());
    if (submitting || Object.keys(out).length === 0) return;
    var data = new FormData();
    data.append("csrf_token", form.querySelector("input[name=csrf_token]").value);
    Object.keys(out).forEach(function (name) { data.append(name, out[name]); });
    try { fetch(url, { method: "POST", body: data, credentials: "same-origin", redirect: "manual", keepalive: true }); } catch (e) { /* the page is gone */ }
  }
  hrNav.listen(window, "pagehide", sendWhatIsLeft);
  hrNav.onLeave(sendWhatIsLeft);
})();
