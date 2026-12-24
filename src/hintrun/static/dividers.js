// FR-91: the student moves the line between the workspace's two columns (the task and
// tests on the left, the code on the right). Progressive enhancement: without this script, or under the split's
// window size, the layout of style.css stays as it is and no line exists.
// A position is the share (in percent) of the left column. It is kept in
// CSS custom properties on the workspace and in localStorage, one value per line for
// all assignments. Nothing about the student is stored.
(function () {
  "use strict";
  var work = document.querySelector(".hr-work");
  var script = document.currentScript;
  // The limits and the stored-value rule live in workspace-early.js, which also applied
  // the stored position before the first paint.
  var shared = window.hrWorkspace;
  if (!work || !window.matchMedia || !shared) return;
  // The tab bar is always in the left column, whichever panel is shown.
  var task = work.querySelector(".hr-split__tabs");
  var code = work.querySelector(".hr-split__code");
  if (!task || !code) return;

  var MIN = shared.MIN; // percent of the width: nothing disappears
  var MAX = shared.MAX;
  var STEP = 5;
  var SPLIT = window.matchMedia("(min-width: 1200px) and (min-height: 560px)");

  var axes = [
    {
      key: shared.COLS_KEY,
      label: script.getAttribute("data-label-cols") || "",
      orientation: "vertical",
      props: ["--hr-col-left", "--hr-col-code"],
      first: task,
      second: code,
      size: function (r) { return r.width; },
      start: function (r) { return r.left; },
      end: function (r) { return r.right; },
      pointer: function (e) { return e.clientX; },
      less: "ArrowLeft",
      more: "ArrowRight",
    },
  ];

  function readStored() {
    return shared.readCols();
  }

  function writeStored(axis, value) {
    try {
      if (value === null) window.localStorage.removeItem(axis.key);
      else window.localStorage.setItem(axis.key, String(value));
    } catch (e) { /* not remembered, still works */ }
  }

  function apply(axis, value) {
    work.style.setProperty(axis.props[0], value + "fr");
    work.style.setProperty(axis.props[1], (100 - value) + "fr");
    axis.value = value;
  }

  function clear(axis) {
    work.style.removeProperty(axis.props[0]);
    work.style.removeProperty(axis.props[1]);
  }

  // The default is whatever the stylesheet lays out without our properties, so the
  // numbers live in CSS only.
  function measureDefault(axis) {
    var saved = axis.value;
    clear(axis);
    var a = axis.size(axis.first.getBoundingClientRect());
    var b = axis.size(axis.second.getBoundingClientRect());
    if (saved !== null && saved !== undefined) apply(axis, saved);
    return a + b > 0 ? (100 * a) / (a + b) : 50;
  }

  function clamp(value) {
    return Math.min(MAX, Math.max(MIN, value));
  }

  function place(axis) {
    var a = axis.first.getBoundingClientRect();
    var b = axis.second.getBoundingClientRect();
    var w = work.getBoundingClientRect();
    var el = axis.element;
    el.setAttribute("aria-valuenow", String(Math.round(axis.value)));
    el.style.left = a.right - w.left + "px";
    el.style.width = b.left - a.right + "px";
    el.style.top = b.top - w.top + "px";
    el.style.height = b.height + "px";
  }

  function placeAll() {
    axes.forEach(place);
  }

  function setValue(axis, value, keep) {
    apply(axis, clamp(value));
    if (keep) writeStored(axis, axis.value);
    placeAll();
  }

  function reset(axis) {
    clear(axis);
    axis.value = null;
    writeStored(axis, null);
    axis.value = measureDefault(axis);
    placeAll();
  }

  function fromPointer(axis, event) {
    var a = axis.first.getBoundingClientRect();
    var b = axis.second.getBoundingClientRect();
    var gap = axis.start(b) - axis.end(a);
    var span = axis.end(b) - axis.start(a) - gap;
    if (span <= 0) return axis.value;
    return (100 * (axis.pointer(event) - axis.start(a) - gap / 2)) / span;
  }

  function build(axis) {
    var el = document.createElement("div");
    el.className = "hr-divider hr-divider--" + axis.orientation;
    el.setAttribute("role", "separator");
    el.setAttribute("tabindex", "0");
    el.setAttribute("aria-orientation", axis.orientation);
    el.setAttribute("aria-valuemin", String(MIN));
    el.setAttribute("aria-valuemax", String(MAX));
    el.setAttribute("aria-valuenow", "50");
    if (axis.label) el.setAttribute("aria-label", axis.label);
    axis.element = el;
    var moved = false;

    el.addEventListener("pointerdown", function (event) {
      if (event.button !== undefined && event.button !== 0) return;
      event.preventDefault();
      el.setPointerCapture(event.pointerId);
      el.classList.add("hr-divider--drag");
      moved = false;
      el.focus();
    });
    el.addEventListener("pointermove", function (event) {
      if (!el.classList.contains("hr-divider--drag")) return;
      moved = true;
      setValue(axis, fromPointer(axis, event), false);
    });
    function end(event) {
      if (!el.classList.contains("hr-divider--drag")) return;
      el.classList.remove("hr-divider--drag");
      // A plain click only focuses the line: it must not freeze today's default.
      if (!moved) return;
      if (event.type === "pointerup") setValue(axis, fromPointer(axis, event), true);
      else writeStored(axis, axis.value);
    }
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
    el.addEventListener("dblclick", function () { reset(axis); });
    el.addEventListener("keydown", function (event) {
      var key = event.key;
      if (key === axis.less) setValue(axis, axis.value - STEP, true);
      else if (key === axis.more) setValue(axis, axis.value + STEP, true);
      else if (key === "Home") setValue(axis, MIN, true);
      else if (key === "End") setValue(axis, MAX, true);
      else if (key === "Enter") reset(axis);
      else return;
      event.preventDefault();
    });
    work.appendChild(el);
  }

  function start() {
    axes.forEach(function (axis) {
      build(axis);
      axis.value = null;
    });
    axes.forEach(function (axis) {
      if (!SPLIT.matches) return;
      var stored = readStored(axis);
      axis.value = measureDefault(axis);
      if (stored !== null) apply(axis, stored);
    });
    placeAll();
  }

  // A window that grows into the split after the page loaded still needs its values.
  function sync() {
    if (!SPLIT.matches) return;
    axes.forEach(function (axis) {
      if (axis.value === null || axis.value === undefined) {
        var stored = readStored(axis);
        axis.value = measureDefault(axis);
        if (stored !== null) apply(axis, stored);
      }
    });
    if (SPLIT.matches) placeAll();
  }

  start();
  if (SPLIT.addEventListener) hrNav.listen(SPLIT, "change", sync);
  if (window.ResizeObserver) {
    // The head can wrap and move the columns without the workspace itself resizing.
    var observer = new ResizeObserver(function () { if (SPLIT.matches) placeAll(); });
    observer.observe(work);
    observer.observe(code);
    observer.observe(task);
  }
  else hrNav.listen(window, "resize", function () { if (SPLIT.matches) placeAll(); });
  // Fonts and the editor settle after the first paint.
  hrNav.listen(window, "load", function () { if (SPLIT.matches) placeAll(); });
})();
