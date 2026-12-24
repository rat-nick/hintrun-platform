// Ticket 145: tell the user that Caps Lock is on while the password field has focus.
// Progressive enhancement: without this script the note stays empty and the form works.
(function () {
  "use strict";
  var input = document.getElementById("pass");
  var note = document.getElementById("caps-note");
  if (!input || !note) return;
  var text = note.getAttribute("data-caps-text") || "";

  function update(event) {
    if (typeof event.getModifierState !== "function") return;
    note.textContent = "";
    if (!event.getModifierState("CapsLock")) return;
    var icon = document.createElement("span");
    icon.className = "hr-icon i i-triangle-alert";
    icon.setAttribute("aria-hidden", "true");
    note.appendChild(icon);
    note.appendChild(document.createTextNode(text));
  }

  input.addEventListener("keydown", update);
  input.addEventListener("keyup", update);
  input.addEventListener("blur", function () { note.textContent = ""; });
})();
