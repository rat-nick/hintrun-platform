// FR-91: the two tabs of the workspace's left column, "Zadatak" and "Testovi", from
// 1200 px wide. Progressive enhancement: without this script both panels sit one above
// the other, and under that width they stay as they were. S-5 opens the task and S-6 the
// tests, unless the student chose otherwise before: the choice is kept in localStorage,
// one key for S-5 (hr-tab-write) and one for S-6 (hr-tab-done, which also names the attempt
// it was chosen on, so a new attempt opens on its result), written only when the student switches tabs. A link to a place in the other tab wins over it.
(function () {
  "use strict";
  var work = document.querySelector(".hr-work");
  if (!work || !window.matchMedia) return;
  var bar = work.querySelector(".hr-split__tabs");
  var panels = {
    task: work.querySelector(".hr-split__task"),
    side: work.querySelector(".hr-split__side"),
  };
  if (!bar || !panels.task || !panels.side) return;

  var SPLIT = window.matchMedia("(min-width: 1200px) and (min-height: 560px)");
  var tabs = Array.prototype.slice.call(bar.querySelectorAll('[role="tab"]'));
  var ids = { task: "panel-zadatak", side: "panel-testovi" };
  var enabled = false;
  // workspace-early.js already chose the tab before the first paint (and holds the keys).
  var shared = window.hrWorkspace;
  if (!shared) return;

  function remember(name) {
    shared.writeTab(name);
  }

  function show(name) {
    tabs.forEach(function (tab) {
      var on = tab.getAttribute("data-tab-for") === name;
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.setAttribute("tabindex", on ? "0" : "-1");
    });
    Object.keys(panels).forEach(function (key) {
      panels[key].classList.toggle("hr-pane--off", key !== name);
    });
  }

  function current() {
    var on = tabs.filter(function (tab) { return tab.getAttribute("aria-selected") === "true"; })[0];
    return on ? on.getAttribute("data-tab-for") : "task";
  }

  // A link or an address that points into the panel that is not shown opens that panel.
  function revealTarget(id) {
    if (!enabled || !id) return;
    var target = document.getElementById(id);
    if (!target) return;
    Object.keys(panels).forEach(function (key) {
      if (panels[key].contains(target) && key !== current()) show(key);
    });
  }

  function decode(text) {
    try { return decodeURIComponent(text); } catch (e) { return ""; }
  }

  function hashId() {
    return decode(window.location.hash.slice(1));
  }

  function enable() {
    enabled = true;
    work.classList.add("hr-work--tabs");
    Object.keys(panels).forEach(function (key) {
      panels[key].setAttribute("role", "tabpanel");
      panels[key].id = ids[key];
    });
    tabs.forEach(function (tab) {
      var key = tab.getAttribute("data-tab-for");
      tab.setAttribute("aria-controls", ids[key]);
      panels[key].setAttribute("aria-labelledby", tab.id);
    });
    show(shared.readTab() || shared.defaultTab);
    document.documentElement.classList.remove("hr-pre-task", "hr-pre-side");
    revealTarget(hashId());
  }

  function disable() {
    enabled = false;
    work.classList.remove("hr-work--tabs");
    Object.keys(panels).forEach(function (key) {
      panels[key].removeAttribute("role");
      panels[key].removeAttribute("aria-labelledby");
      panels[key].classList.remove("hr-pane--off");
    });
  }

  function sync() {
    if (SPLIT.matches && !enabled) enable();
    else if (!SPLIT.matches && enabled) disable();
  }

  bar.addEventListener("click", function (event) {
    var tab = event.target.closest('[role="tab"]');
    if (!tab) return;
    show(tab.getAttribute("data-tab-for"));
    remember(tab.getAttribute("data-tab-for"));
  });

  bar.addEventListener("keydown", function (event) {
    var at = tabs.indexOf(document.activeElement);
    if (at < 0) return;
    var to = -1;
    if (event.key === "ArrowRight") to = (at + 1) % tabs.length;
    else if (event.key === "ArrowLeft") to = (at + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") to = 0;
    else if (event.key === "End") to = tabs.length - 1;
    else return;
    event.preventDefault();
    show(tabs[to].getAttribute("data-tab-for"));
    remember(tabs[to].getAttribute("data-tab-for"));
    tabs[to].focus();
  });

  // Before the browser scrolls to the target, so it is not hidden when it gets there.
  hrNav.listen(document, "click", function (event) {
    var link = event.target.closest && event.target.closest('a[href^="#"]');
    if (link) revealTarget(decode(link.getAttribute("href").slice(1)));
  });
  hrNav.listen(window, "hashchange", function () { revealTarget(hashId()); });

  sync();
  if (SPLIT.addEventListener) hrNav.listen(SPLIT, "change", sync);
})();
