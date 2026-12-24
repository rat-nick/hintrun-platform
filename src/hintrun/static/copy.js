// FR-69: copy buttons on read-only test inputs. Progressive enhancement: the
// buttons are hidden by CSS until this script marks the page as able to copy.
// The text comes from the <pre> next to the button (the parser already dropped the
// line break the template puts after <pre>), so nothing goes to the server.
(function () {
  "use strict";
  if (!navigator.clipboard || !navigator.clipboard.writeText) return;
  document.documentElement.classList.add("hr-copy-ok");
  var RESET_MS = 2000;

  // The button has no visible text: the icon shows the result, the live region says it.
  function say(button, text, icon) {
    var wrap = button.closest(".hr-copy");
    var glyph = button.querySelector("[data-copy-icon]");
    glyph.classList.toggle("i-copy", icon === "copy");
    glyph.classList.toggle("i-check", icon === "check");
    glyph.classList.toggle("i-triangle-alert", icon === "alert");
    wrap.querySelector("[data-copy-status]").textContent = text;
  }

  function selectText(pre) {
    var range = document.createRange();
    range.selectNodeContents(pre);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy]");
    if (!button) return;
    var pre = button.closest(".hr-io").querySelector(".hr-io__body");
    clearTimeout(button.copyTimer);
    navigator.clipboard.writeText(pre.textContent).then(
      function () { say(button, button.getAttribute("data-copied-text") || "Kopirano", "check"); },
      function () { selectText(pre); say(button, button.getAttribute("data-not-copied-text") || "Nije kopirano", "alert"); }
    ).then(function () {
      clearTimeout(button.copyTimer);
      button.copyTimer = setTimeout(function () { say(button, "", "copy"); }, RESET_MS);
    });
  });

  // FR-81: "Kopiraj upit za LLM" on the assignment form. The page carries the prompt
  // with tokens for the typed fields (llm_prompt.py); here they get the values as they
  // are now, unsaved. A part for an empty field is left out.
  function value(id) {
    var field = document.getElementById(id);
    return field ? field.value.trim() : "";
  }

  function fillPrompt(template, values) {
    var text = template;
    ["sol", "sql"].forEach(function (name) {
      var part = new RegExp("⟦" + name + "⟧([\\s\\S]*?)⟦/" + name + "⟧", "g");
      var keep = values[name] !== "";
      text = text.replace(part, function (_, inner) { return keep ? inner : ""; });
    });
    // One pass, so typed text that looks like a token is never filled in again.
    text = text.replace(/⟦(OPIS|REŠENJE|SQL|JEZIK)⟧/g, function (_, key) {
      return {OPIS: values.opis, "REŠENJE": values.sol, SQL: values.sql, JEZIK: values.jezik}[key];
    });
    return text.trim() + "\n";
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-llm-copy]");
    if (!button) return;
    var box = button.closest("[data-llm]");
    var chosen = document.getElementById("ref-jezik");
    var values = {
      opis: value("opis"),
      sol: value("ref"),
      sql: value("sql"),
      jezik: chosen ? chosen.options[chosen.selectedIndex].text : box.dataset.language
    };
    var wantSolution = box.querySelector("[data-llm-solution]").checked;
    var template = wantSolution ? box.dataset.liveSolution : box.dataset.live;
    var status = box.querySelector("[data-llm-status]");
    clearTimeout(box.statusTimer);
    navigator.clipboard.writeText(fillPrompt(template, values)).then(
      function () { status.textContent = box.dataset.copiedText; },
      function () { status.textContent = box.dataset.notCopiedText; }
    ).then(function () {
      box.statusTimer = setTimeout(function () { status.textContent = ""; }, RESET_MS);
    });
  });
})();
