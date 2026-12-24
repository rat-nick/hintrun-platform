// "Ispraviću rešenje" (FR-117, ticket 180): puts the cursor on the teacher's line the
// solution check names, in the solution editor. Without the editor the link is a plain
// jump to the solution's field.
(function () {
  document.querySelectorAll("[data-fix-line]").forEach(function (link) {
    link.addEventListener("click", function (event) {
      var field = document.getElementById("ref");
      var root = field && field.closest(".hr-editor");
      var view = root && root.hrView;
      if (!view) return;
      event.preventDefault();
      var n = parseInt(link.getAttribute("data-fix-line"), 10);
      var line = view.state.doc.line(Math.min(Math.max(n, 1), view.state.doc.lines));
      view.dispatch({ selection: { anchor: line.from }, scrollIntoView: true });
      view.focus();
    });
  });
})();
