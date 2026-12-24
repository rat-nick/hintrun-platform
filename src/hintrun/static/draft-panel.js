/* hintrun draft-panel.js: a waiting draft panel swaps itself when something changed
   (ticket 120). The swap would close "Šta je agent radio"; this notes whether it is open
   before the swap and puts the open state into the answer, so it stays open. */
(function () {
  "use strict";
  hrNav.listen(document.body, "htmx:beforeSwap", function (event) {
    var detail = event.detail;
    if (!detail.target || detail.target.id !== "nacrt") { return; }
    var steps = detail.target.querySelector("details[data-steps]");
    if (!steps || !steps.open) { return; }
    detail.serverResponse = detail.serverResponse.replace(
      "<details class=\"hr-disclosure\" data-steps>",
      "<details class=\"hr-disclosure\" data-steps open>"
    );
  });
})();
