/* FR-116: the review table of generated tests keeps its counts as boxes are ticked: the
   label of "Dodaj N izabranih testova", how many are chosen and how many of them
   students see. Without this script the page shows the counts it was drawn with and
   every button still works. */
(function () {
  var panel = document.querySelector("[data-tests-review]");
  if (!panel) return;
  var button = panel.querySelector("[data-add-button]");
  var text = panel.querySelector("[data-add-text]");
  var summary = panel.querySelector("[data-review-count]");

  function form(n, one, few, many) {
    var last = n % 10, tens = n % 100;
    var template = many;
    if (last === 1 && tens !== 11) template = one;
    else if (last >= 2 && last <= 4 && (tens < 12 || tens > 14)) template = few;
    return template.replace("{n}", String(n));
  }

  function update() {
    var chosen = 0, shown = 0;
    panel.querySelectorAll("[data-pick]").forEach(function (box) {
      if (!box.checked) return;
      chosen += 1;
      var toggle = panel.querySelector('input[name="visible-' + box.value + '"]');
      if (toggle && toggle.checked) shown += 1;
    });
    button.disabled = chosen === 0;
    text.textContent = form(chosen, button.dataset.one, button.dataset.few, button.dataset.many);
    var tail = summary.textContent.split(" · ").slice(2).join(" · ");
    var visible = form(shown, "{n} " + summary.dataset.visibleOne,
      "{n} " + summary.dataset.visibleFew, "{n} " + summary.dataset.visibleMany);
    summary.textContent = chosen + " " + summary.dataset.selected + " · " + visible
      + (tail ? " · " + tail : "");
  }

  panel.addEventListener("change", update);
})();
