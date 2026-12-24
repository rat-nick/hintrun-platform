// The assignment page's head (FR-107). An enhancement: without it the Više menu is a
// plain <details> list of buttons and the close notice stays on the page.
(function () {
  "use strict";

  var TOAST_MS = 10000;

  function setupMenu(menu) {
    var summary = menu.querySelector("summary");
    menu.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && menu.open) {
        menu.open = false;
        summary.focus();
      }
    });
    hrNav.listen(document, "click", function (event) {
      if (menu.open && !menu.contains(event.target)) {
        menu.open = false;
      }
    });
  }

  function setupToast(toast) {
    toast.classList.add("hr-toast");
    window.setTimeout(function () {
      toast.remove();
    }, TOAST_MS);
  }

  function init() {
    document.querySelectorAll("[data-menu]").forEach(setupMenu);
    document.querySelectorAll("[data-toast]").forEach(setupToast);
  }

  if (document.readyState === "loading") {
    hrNav.listen(document, "DOMContentLoaded", init);
  } else {
    init();
  }
})();
