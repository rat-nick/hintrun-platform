// The theme ideas of "Pretvori u priču" (FR-119, ticket 190): a click on an idea writes
// it into the theme field. Without JavaScript the ideas stay hidden and the teacher
// types the theme. The click is caught on the document (one listener, whatever the
// page swaps in), through hrNav so a boosted navigation removes it again.
(function () {
  "use strict";
  var ideas = document.querySelector("[data-theme-ideas]");
  var field = document.getElementById("tema");
  if (!ideas || !field) return;
  ideas.hidden = false;
  hrNav.listen(document, "click", function (event) {
    var chip = event.target.closest && event.target.closest("[data-theme-idea]");
    if (!chip) return;
    field.value = chip.getAttribute("data-theme-idea");
    field.focus();
  });
})();
