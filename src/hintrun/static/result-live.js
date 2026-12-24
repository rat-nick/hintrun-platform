// Ticket 122: the result page's waiting box is replaced by the result without a reload
// (htmx swaps the regions, see _result_checked.html). The page wrapper's class is the one
// thing a swap cannot reach, so it follows the state the answer carries: a fresh load of
// the same page has hr-work--done once the check is not waiting.
// Watches the live region instead of listening to htmx events: the element that sent the
// poll is gone after the swap, so its events never reach the document.
(function () {
  "use strict";
  var announce = document.getElementById("result-announce");
  var work = document.querySelector(".hr-work--result");
  if (!announce || !work || !window.MutationObserver) return;

  new MutationObserver(function () {
    var marker = announce.querySelector("[data-result-state]");
    if (!marker) return;
    work.classList.toggle("hr-work--done", marker.getAttribute("data-result-state") === "done");
  }).observe(announce, { childList: true });
})();

// Ticket 185: a press must not be lost to a swap. A button pressed at the moment its region
// is swapped gets its mouse-up on the new button, so no click happens and "Zatraži savet"
// does nothing. Two guards, for the regions the poll swaps out of band:
// - an answer that draws what is on the page already (a second poll answered the same
//   state) changes nothing, so the form stays;
// - while a press is going on inside the region, the swap is dropped; the poll that
//   asked is still on the page and asks again, so nothing is missed.
(function () {
  "use strict";
  var pressed = null;
  function press(event) { pressed = event.target instanceof Node ? event.target : null; }
  function release() { pressed = null; }
  hrNav.listen(document, "pointerdown", press, true);
  hrNav.listen(document, "pointerup", release, true);
  hrNav.listen(document, "pointercancel", release, true);
  hrNav.listen(document, "dragend", release, true);

  hrNav.listen(document.body, "htmx:oobBeforeSwap", function (event) {
    var target = event.detail.target;
    var fragment = event.detail.fragment;
    if (!target || !fragment) return;
    if (pressed && target.contains(pressed)) {
      event.preventDefault();
      return;
    }
    // The fragment holds the new children of the target (or, in some htmx versions, the
    // element that carried hx-swap-oob around them); the same markup means the same page.
    var drawn = document.createElement("div");
    drawn.appendChild(fragment.cloneNode(true));
    var now = target.innerHTML.trim();
    var wrapper = drawn.firstElementChild;
    if (drawn.innerHTML.trim() === now
        || (wrapper && wrapper.id && wrapper.id === target.id && wrapper.innerHTML.trim() === now)) {
      event.preventDefault();
    }
  });
})();
