// FR-91: what the workspace needs before its first paint, so a page that reloads itself
// (the waiting page) does not flash. It is not deferred and sits at the top of .hr-work: it
// reads the stored tab and the stored divider position and applies them at once. It also
// holds the one copy of the rules the deferred scripts (tabs.js, dividers.js) share.
(function () {
  "use strict";
  var work = document.currentScript && document.currentScript.parentNode;
  if (!work || !work.classList || !work.classList.contains("hr-work")) return;

  var hr = (window.hrWorkspace = {
    MIN: 20, // percent of the width: the left column never gets smaller
    MAX: 80,
    COLS_KEY: "hr-divider-cols",
    isResult: work.classList.contains("hr-work--result"),
  });
  hr.TAB_KEY = hr.isResult ? "hr-tab-done" : "hr-tab-write";
  hr.defaultTab = hr.isResult ? "side" : "task";

  function stored(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }

  // A number from MIN to MAX, nothing else; null otherwise.
  hr.readCols = function () {
    var text = stored(hr.COLS_KEY);
    var value = /^\d+(\.\d+)?$/.test(text || "") ? parseFloat(text) : NaN;
    return isFinite(value) && value >= hr.MIN && value <= hr.MAX ? value : null;
  };

  // S-6 keeps the choice for the attempt it was made on: "task@submission-12". A value for
  // another attempt, or an old plain "task", counts as no choice. S-5 keeps a plain value.
  hr.attemptKey = work.getAttribute("data-result-key");
  hr.readTab = function () {
    var value = stored(hr.TAB_KEY);
    if (hr.isResult) {
      var parts = (value || "").split("@");
      if (!hr.attemptKey || parts[1] !== hr.attemptKey) return null;
      value = parts[0];
    }
    return value === "task" || value === "side" ? value : null;
  };

  hr.writeTab = function (name) {
    try {
      window.localStorage.setItem(hr.TAB_KEY, hr.isResult ? name + "@" + hr.attemptKey : name);
    } catch (e) { /* not remembered */ }
  };

  // The CSS reads these (rules for the wide layout only); tabs.js takes them away again.
  document.documentElement.classList.add("hr-pre-" + (hr.readTab() || hr.defaultTab));
  // If tabs.js never ran (blocked, failed), do not leave dead tabs and a hidden panel.
  window.addEventListener("load", function () {
    if (!work.classList.contains("hr-work--tabs")) {
      document.documentElement.classList.remove("hr-pre-task", "hr-pre-side");
    }
  });
  var cols = hr.readCols();
  if (cols !== null) {
    work.style.setProperty("--hr-col-left", cols + "fr");
    work.style.setProperty("--hr-col-code", 100 - cols + "fr");
  }
})();
