// FR-86: show and hide a typed password. Progressive enhancement: the buttons are
// hidden by CSS until this script marks the page, so without JavaScript nothing changes.
(function () {
  "use strict";
  document.documentElement.classList.add("hr-peek-ok");

  function show(button, visible) {
    var input = button.closest(".hr-peek").querySelector("input");
    input.type = visible ? "text" : "password";
    // A text field must not let a phone keyboard capitalize or correct a password.
    input.setAttribute("autocapitalize", "none");
    input.setAttribute("autocorrect", "off");
    input.setAttribute("spellcheck", "false");
    // One fixed name with aria-pressed (WAI toggle button): a name that also changed
    // would be read as "Hide password, pressed".
    button.setAttribute("aria-pressed", visible ? "true" : "false");
    var icon = button.querySelector(".hr-icon");
    icon.classList.toggle("i-eye", !visible);
    icon.classList.toggle("i-eye-off", visible);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-peek]");
    if (!button) return;
    show(button, button.getAttribute("aria-pressed") !== "true");
  });

  // A page restored by the Back button must not come back with the password on screen.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) return;
    document.querySelectorAll("[data-peek]").forEach(function (button) { show(button, false); });
  });

  // Hide again before sending, so the browser's password manager sees a password field.
  document.addEventListener("submit", function (event) {
    event.target.querySelectorAll("[data-peek]").forEach(function (button) { show(button, false); });
  }, true);
})();
