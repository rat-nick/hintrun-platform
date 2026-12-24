// FR-104: "osveženo pre N s" on the class page's Napredak grid. The server writes the
// time it built the grid into data-at; this only counts up. The grid itself is
// refreshed by htmx, the fresh status line arrives with it.
(function () {
  function tick() {
    var now = Math.floor(Date.now() / 1000);
    document.querySelectorAll("[data-at]").forEach(function (el) {
      var seconds = now - Number(el.getAttribute("data-at"));
      el.textContent = String(Math.max(0, seconds));
    });
  }
  hrNav.every(tick, 1000);
  tick();
})();

// FR-107: a test row of "Gde razred zapinje" the teacher opened stays open when htmx
// swaps in the refreshed fragment (rows are told apart by the test name).
(function () {
  var open = [];
  hrNav.listen(document, "htmx:beforeSwap", function () {
    open = [];
    document.querySelectorAll("details[data-stuck-test][open]").forEach(function (el) {
      open.push(el.getAttribute("data-stuck-test"));
    });
  });
  hrNav.listen(document, "htmx:afterSwap", function () {
    document.querySelectorAll("details[data-stuck-test]").forEach(function (el) {
      if (open.indexOf(el.getAttribute("data-stuck-test")) !== -1) el.open = true;
    });
  });
})();
