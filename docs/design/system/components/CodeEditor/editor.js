/* hintrun editor.js: progressive enhancement for .hr-editor.
   The <textarea> stays the real form field: whatever happens here, the form
   submits exactly the textarea's text, the same as with JavaScript off.
   Adds: line numbers, Python highlighting (IDLE colors), Tab / Shift+Tab
   (4 spaces), auto-indent after ":", Backspace removes one indent level,
   Esc then Tab leaves the editor (no keyboard trap, WCAG 2.1.2),
   a character counter. No dependencies. */
(function () {
  "use strict";
  var IND = "    ";
  var KW = "False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield".split(" ");
  var BI = "abs all any bin bool chr dict divmod enumerate filter float format hex input int isinstance iter len list map max min next oct open ord pow print range repr reversed round set sorted str sum super tuple type zip Exception ValueError TypeError IndexError KeyError ZeroDivisionError NameError".split(" ");
  var kw = {}, bi = {};
  KW.forEach(function (w) { kw[w] = 1; });
  BI.forEach(function (w) { bi[w] = 1; });
  var TOKEN = /([rRbBuUfF]{0,2}(?:"""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?))|(#[^\n]*)|([A-Za-z_][A-Za-z0-9_]*)/g;

  function esc(s) { return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  function span(c, s) { return '<span class="' + c + '">' + esc(s) + "</span>"; }

  function highlight(src) {
    var out = "", last = 0, m, nextDef = false;
    TOKEN.lastIndex = 0;
    while ((m = TOKEN.exec(src))) {
      if (m[0] === "") { TOKEN.lastIndex++; continue; }
      out += esc(src.slice(last, m.index));
      if (m[1]) { out += span("s", m[1]); nextDef = false; }
      else if (m[2]) { out += span("c", m[2]); }
      else {
        var w = m[3];
        if (nextDef) { out += span("nf", w); nextDef = false; }
        else if (kw[w]) { out += span("k", w); nextDef = (w === "def" || w === "class"); }
        else if (bi[w]) { out += span("nb", w); }
        else { out += esc(w); }
      }
      last = TOKEN.lastIndex;
    }
    return out + esc(src.slice(last));
  }

  function insert(ta, text, start, end) {
    ta.focus();
    ta.setSelectionRange(start, end);
    // execCommand keeps the browser's undo history; setRangeText is the fallback.
    var ok = false;
    try {
      // An empty insertText can leave the caret before a trailing newline in Chrome; delete is exact.
      ok = text === "" ? document.execCommand("delete", false) : document.execCommand("insertText", false, text);
    } catch (e) { ok = false; }
    if (!ok) {
      ta.setRangeText(text, start, end, "end");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  function lineStart(v, i) { return v.lastIndexOf("\n", i - 1) + 1; }

  function enhance(root) {
    var ta = root.querySelector("textarea.hr-editor__input");
    if (!ta || root.classList.contains("hr-editor--live")) return;
    var frame = root.querySelector(".hr-editor__frame");
    var gutter = document.createElement("pre");
    gutter.className = "hr-editor__gutter";
    gutter.setAttribute("aria-hidden", "true");
    var layers = document.createElement("div");
    layers.className = "hr-editor__layers";
    var hl = document.createElement("pre");
    hl.className = "hr-editor__hl";
    hl.setAttribute("aria-hidden", "true");
    var code = document.createElement("code");
    hl.appendChild(code);
    frame.insertBefore(gutter, ta);
    frame.insertBefore(layers, ta);
    layers.appendChild(hl);
    layers.appendChild(ta);
    root.classList.add("hr-editor--live");

    var count = root.querySelector("[data-count]");
    var keys = root.querySelector(".hr-editor__keys");
    var keysText = keys ? keys.innerHTML : "";
    var max = parseInt(ta.getAttribute("data-max") || "0", 10);
    var lines = 0, escArmed = false;

    function render() {
      var v = ta.value;
      code.innerHTML = highlight(v) + (v.slice(-1) === "\n" || v === "" ? " " : "");
      var n = v.split("\n").length;
      if (n !== lines) {
        var g = [];
        for (var i = 1; i <= n; i++) g.push(i);
        gutter.textContent = g.join("\n");
        lines = n;
      }
      if (count && max) {
        count.textContent = v.length.toLocaleString("sr-Latn-RS") + " / " + max.toLocaleString("sr-Latn-RS") + " znakova";
        count.classList.toggle("is-over", v.length > max);
      }
      sync();
    }
    function sync() {
      hl.scrollTop = ta.scrollTop;
      hl.scrollLeft = ta.scrollLeft;
      gutter.scrollTop = ta.scrollTop;
    }
    function arm(on) {
      escArmed = on;
      if (keys) keys.innerHTML = on ? "<strong>Pritisni Tab da izađeš iz editora.</strong>" : keysText;
    }

    ta.addEventListener("input", render);
    ta.addEventListener("scroll", sync);
    if (window.ResizeObserver) new ResizeObserver(sync).observe(ta);
    ta.addEventListener("blur", function () { arm(false); });

    ta.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { arm(true); return; }
      if (e.key === "Tab" && escArmed) { arm(false); return; } // let focus move on
      arm(false);
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      var v = ta.value, s = ta.selectionStart, en = ta.selectionEnd;

      if (e.key === "Tab") {
        e.preventDefault();
        var ls = lineStart(v, s);
        var multi = v.slice(s, en).indexOf("\n") !== -1;
        if (!e.shiftKey && !multi) {
          var col = s - ls;
          insert(ta, IND.slice(col % 4), s, en);
          return;
        }
        // Indent or unindent every selected line.
        var le = v.indexOf("\n", en - (en > s && v[en - 1] === "\n" ? 1 : 0));
        if (le === -1) le = v.length;
        var block = v.slice(ls, le).split("\n");
        var changed = block.map(function (line) {
          if (!e.shiftKey) return line.length ? IND + line : line;
          var k = 0;
          while (k < 4 && line[k] === " ") k++;
          return line.slice(k);
        }).join("\n");
        insert(ta, changed, ls, le);
        ta.setSelectionRange(ls, ls + changed.length);
        return;
      }

      if (e.key === "Enter" && !e.shiftKey && s === en) {
        e.preventDefault();
        var start = lineStart(v, s);
        var before = v.slice(start, s);
        var indent = (before.match(/^[ \t]*/) || [""])[0];
        if (/:\s*(#.*)?$/.test(before)) indent += IND;
        insert(ta, "\n" + indent, s, en);
        return;
      }

      if (e.key === "Backspace" && s === en && s > 0) {
        var st = lineStart(v, s);
        var lead = v.slice(st, s);
        if (lead.length && /^ +$/.test(lead)) {
          e.preventDefault();
          var drop = lead.length % 4 || 4;
          insert(ta, "", s - drop, s);
        }
      }
    });

    render();
  }

  function init() {
    var all = document.querySelectorAll(".hr-editor");
    for (var i = 0; i < all.length; i++) enhance(all[i]);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  window.HintrunEditor = { enhance: enhance, highlight: highlight };
})();
