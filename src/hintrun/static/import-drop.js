// T-6, step 1: dropping a file on the drop zone (ticket 157). Progressive enhancement:
// the zone is a <label> around the file field, so choosing a file works without this
// script. The script adds the drop, and writes the chosen file's name into the zone.
(function () {
  "use strict";
  var zone = document.querySelector("[data-drop]");
  if (!zone) return;
  var input = zone.querySelector("input[type=file]");
  var title = zone.querySelector("[data-drop-title]");
  var initial = title.innerHTML;

  function show() {
    if (input.files && input.files.length > 0) {
      title.textContent = input.files[0].name;
    } else {
      title.innerHTML = initial;
    }
  }

  input.addEventListener("change", show);
  ["dragenter", "dragover"].forEach(function (name) {
    zone.addEventListener(name, function (event) {
      event.preventDefault();
      zone.classList.add("is-over");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    zone.addEventListener(name, function () {
      zone.classList.remove("is-over");
    });
  });
  zone.addEventListener("drop", function (event) {
    event.preventDefault();
    var files = event.dataTransfer && event.dataTransfer.files;
    if (!files || files.length === 0) return;
    input.files = files;
    show();
  });
})();
