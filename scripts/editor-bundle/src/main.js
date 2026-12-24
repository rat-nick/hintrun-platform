/* The code editor of students and teachers (tickets 103 and 104, FR-91): CodeMirror 6 on
   top of the page's <textarea>. Built into src/hintrun/static/vendor/student-editor.min.js by
   scripts/build_editor.sh; this file is the only code of ours in that bundle.

   The <textarea> stays the form field. It is hidden while the editor is mounted and gets
   the editor's text on every change, so what the form sends is what the textarea holds,
   the same as with JavaScript off. Mounted on `.hr-editor[data-student-editor]` and
   `.hr-editor[data-teacher-editor]`; the language follows the root's data-lang (python,
   nasm, c, cpp, sql, yaml) and a language picker (`select[data-editor-for]`, below). No
   autocompletion unless the student editor has data-completion="on" (the assignment's
   setting, FR-93): then a word list (keywords, builtins, names in the code), no type
   information. Teacher editors never get it. */
import { Compartment, EditorSelection, EditorState, Prec, RangeSet, StateEffect, StateField } from "@codemirror/state";
import {
  Decoration,
  EditorView,
  GutterMarker,
  ViewPlugin,
  drawSelection,
  dropCursor,
  gutterLineClass,
  highlightActiveLine,
  highlightActiveLineGutter,
  keymap,
  lineNumbers,
  rectangularSelection,
} from "@codemirror/view";
import { defaultKeymap, history, historyKeymap, indentLess, indentMore } from "@codemirror/commands";
import {
  HighlightStyle,
  StreamLanguage,
  bracketMatching,
  foldGutter,
  foldKeymap,
  indentOnInput,
  indentUnit,
  syntaxHighlighting,
  syntaxTree,
} from "@codemirror/language";
import { highlightSelectionMatches, searchKeymap } from "@codemirror/search";
import {
  acceptCompletion,
  autocompletion,
  closeBrackets,
  closeBracketsKeymap,
  closeCompletion,
  completionStatus,
  moveCompletionSelection,
  currentCompletions,
  selectedCompletion,
  startCompletion,
} from "@codemirror/autocomplete";
import { localCompletionSource, python } from "@codemirror/lang-python";
import { c as clikeC, cpp as clikeCpp } from "@codemirror/legacy-modes/mode/clike";
import { standardSQL } from "@codemirror/legacy-modes/mode/sql";
import { yaml as legacyYaml } from "@codemirror/legacy-modes/mode/yaml";
import { tags as t } from "@lezer/highlight";

const INDENT = "    ";

// The colours are the page's tokens, the same ones the server-highlighted read-only
// code uses (style.css: --code-*), so both look alike and follow light and dark mode.
const KEYWORD = "var(--code-keyword)";
const BUILTIN = "var(--code-builtin)";
const STRING = "var(--code-string)";
const COMMENT = "var(--code-comment)";
const DEF = "var(--code-def)";

const common = [
  { tag: [t.keyword, t.controlKeyword, t.definitionKeyword, t.operatorKeyword, t.moduleKeyword, t.modifier, t.bool, t.null, t.typeName, t.processingInstruction, t.meta], color: KEYWORD },
  { tag: [t.string, t.special(t.string)], color: STRING },
  { tag: [t.comment, t.lineComment, t.blockComment], color: COMMENT },
  { tag: [t.function(t.definition(t.variableName)), t.definition(t.className), t.labelName], color: DEF },
  { tag: t.standard(t.variableName), color: BUILTIN },
];
// Numbers are coloured only where the read-only view colours them: C and C++ (as the
// builtin colour) and NASM (as the string colour); Python's stay plain.
const pythonStyle = HighlightStyle.define(common);
const cStyle = HighlightStyle.define([...common, { tag: t.number, color: BUILTIN }]);
const nasmStyle = HighlightStyle.define([...common, { tag: t.number, color: STRING }]);
// SQL and YAML (the teachers' fields): numbers in the builtin colour, as in the read-only
// SQL view; in YAML the keys (the legacy mode's "atom") get the definition colour.
const sqlStyle = HighlightStyle.define([...common, { tag: t.number, color: BUILTIN }, { tag: t.atom, color: KEYWORD }]);
const yamlStyle = HighlightStyle.define([...common, { tag: t.number, color: BUILTIN }, { tag: t.atom, color: DEF }]);

// Python builtins get the builtin colour, as in the read-only view (Pygments' "nb").
const PY_BUILTINS = new Set(
  "abs all any bin bool chr dict divmod enumerate filter float format hex input int isinstance iter len list map max min next oct open ord pow print range repr reversed round set sorted str sum super tuple type zip Exception ValueError TypeError IndexError KeyError ZeroDivisionError NameError".split(" "),
);
const builtinMark = Decoration.mark({ class: "hr-tok-builtin" });
const pythonBuiltins = ViewPlugin.fromClass(
  class {
    constructor(view) {
      this.decorations = this.build(view);
    }
    update(update) {
      if (update.docChanged || update.viewportChanged || syntaxTree(update.startState) !== syntaxTree(update.state)) {
        this.decorations = this.build(update.view);
      }
    }
    build(view) {
      const ranges = [];
      for (const { from, to } of view.visibleRanges) {
        syntaxTree(view.state).iterate({
          from,
          to,
          enter: (node) => {
            if (node.name === "VariableName" && PY_BUILTINS.has(view.state.sliceDoc(node.from, node.to))) {
              ranges.push(builtinMark.range(node.from, node.to));
            }
          },
        });
      }
      return Decoration.set(ranges);
    }
  },
  { decorations: (v) => v.decorations },
);

// The line a compile error or crash names (FR-110): the page's error box carries it in
// data-error-line, and the student editor marks it (background and gutter) until the
// code is edited. A line that is not in the code marks nothing.
const setErrorLine = StateEffect.define();
const errorLineDeco = Decoration.line({ class: "hr-error-line" });
const errorGutterMarker = new (class extends GutterMarker {})();
errorGutterMarker.elementClass = "hr-error-gutter";
const errorLine = StateField.define({
  create: () => null,
  update(value, tr) {
    for (const effect of tr.effects) if (effect.is(setErrorLine)) return effect.value;
    return tr.docChanged ? null : value;
  },
  provide: (field) => [
    EditorView.decorations.from(field, (from) => (from === null ? Decoration.none : Decoration.set([errorLineDeco.range(from)]))),
    gutterLineClass.from(field, (from) => (from === null ? RangeSet.empty : RangeSet.of([errorGutterMarker.range(from)]))),
  ],
});

// NASM: the rules of the old editor.js, as a stream language (FR-55). An instruction or
// macro at the start of a line is a keyword, a label is a labelName, registers are
// builtins, assembler words are keywords, numbers get the string colour.
const REGISTERS = new Set(
  "eax ebx ecx edx esi edi esp ebp eip ax bx cx dx si di sp bp al ah bl bh cl ch dl dh cs ds es fs gs ss st0 st1 st2 st3 st4 st5 st6 st7 xmm0 xmm1 xmm2 xmm3 xmm4 xmm5 xmm6 xmm7".split(" "),
);
const DIRECTIVES = new Set(
  "section segment global extern db dw dd dq dt do resb resw resd resq rest reso times equ bits align alignb org cpu default byte word dword qword tword near far short strict rel abs".split(" "),
);
const DATA_AFTER = /^[ \t]+(?:d[bwdqto]|res[bwdqto]|times|equ)\b/i;
const nasmLanguage = StreamLanguage.define({
  name: "nasm",
  startState: () => ({ first: true }),
  token(stream, state) {
    if (stream.sol()) state.first = true;
    if (stream.eatSpace()) return null;
    if (stream.match(/;.*/)) return "comment";
    if (stream.match(/"(?:[^"\\]|\\.)*"?/) || stream.match(/'[^']*'?/) || stream.match(/`(?:[^`\\]|\\.)*`?/)) {
      state.first = false;
      return "string";
    }
    if (stream.match(/%[A-Za-z_]+/)) {
      state.first = false;
      return "keyword";
    }
    if (stream.match(/\$?(?:0[xX][0-9A-Fa-f_]+|0[bB][01_]+|[0-9][0-9A-Fa-f_]*[hHqQoObBdDtTyY]?)\b/)) {
      state.first = false;
      return "number";
    }
    if (stream.match(/[A-Za-z_.?@$][A-Za-z0-9_.?@$#~]*/)) {
      const word = stream.current();
      const low = word.toLowerCase();
      const colon = stream.peek() === ":";
      if (colon && state.first) {
        stream.next();
        return "label";
      }
      // "msg db 'hi', 0": a data label needs no colon.
      if (state.first && DATA_AFTER.test(stream.string.slice(stream.pos))) return "label";
      if (REGISTERS.has(low)) return "register";
      if (DIRECTIVES.has(low)) {
        state.first = false;
        return "keyword";
      }
      if (state.first) {
        state.first = false;
        return "keyword";
      }
      return null;
    }
    stream.next();
    return null;
  },
  // No quote pairs: a ' in a comment ("don't") must not get a second one.
  languageData: { commentTokens: { line: ";" }, closeBrackets: { brackets: ["(", "[", "{"] } },
  tokenTable: { label: t.labelName, register: t.standard(t.variableName) },
});

// C and C++ are the legacy stream modes: "class" is a word of C++ only, as in the
// read-only view (ticket 069).
const cLanguage = StreamLanguage.define(clikeC);
const cppLanguage = StreamLanguage.define(clikeCpp);
const sqlLanguage = StreamLanguage.define(standardSQL);
const yamlLanguage = StreamLanguage.define(legacyYaml);

const LANGUAGES = {
  python: () => [python(), syntaxHighlighting(pythonStyle), pythonBuiltins],
  nasm: () => [nasmLanguage, syntaxHighlighting(nasmStyle)],
  c: () => [cLanguage, syntaxHighlighting(cStyle)],
  cpp: () => [cppLanguage, syntaxHighlighting(cStyle)],
  sql: () => [sqlLanguage, syntaxHighlighting(sqlStyle)],
  yaml: () => [yamlLanguage, syntaxHighlighting(yamlStyle)],
};

// Word completion (FR-93): fixed words per language plus the names the student's own code
// holds. Python takes its names from lang-python (variables, functions, parameters,
// imports, with scope). No snippets, no signatures.
const PY_KEYWORDS =
  "and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield True False None";
const NASM_INSTRUCTIONS =
  "mov movzx movsx lea xchg push pop pushad popad add sub inc dec mul imul div idiv neg cmp test and or xor not shl shr sal sar rol ror jmp je jne jz jnz jg jge jl jle ja jae jb jbe js jns jc jnc loop call ret int nop cdq cwd cbw cwde leave enter stosb stosd lodsb lodsd movsb movsd scasb cmpsb rep repe repne cld std clc stc sete setne setg setl";
// The names SASM's io.inc defines in the NASM image (sandbox/nasm.Dockerfile).
const NASM_IO_MACROS =
  "PRINT_STRING PRINT_CHAR PRINT_DEC PRINT_UDEC PRINT_HEX NEWLINE GET_STRING GET_CHAR GET_DEC GET_UDEC GET_HEX CEXTERN CMAIN";
const C_KEYWORDS =
  "auto break case char const continue default do double else enum extern float for goto if inline int long register return short signed sizeof static struct switch typedef union unsigned void volatile while";
const C_LIBRARY =
  "printf scanf puts putchar getchar fgets sprintf snprintf fopen fclose malloc calloc realloc free strlen strcpy strncpy strcmp strcat memset memcpy abs sqrt pow main include define NULL size_t";
const CPP_KEYWORDS =
  "bool class namespace new delete private public protected template typename this true false using virtual nullptr";
const CPP_LIBRARY =
  "cout cin cerr endl string vector map set unordered_map pair sort min max swap size push_back pop_back begin end getline iostream algorithm cmath std";

function listOf(text, type, kindPhrase) {
  return text
    .split(/\s+/)
    .filter(Boolean)
    .map((label) => ({ label, type, detail: kindPhrase }));
}

const WORD_BEFORE = /[A-Za-z_.$@?#~][\w.$@?#~]*$/;
const NASM_LABEL = /^[ \t]*([A-Za-z_.?@$][\w.?@$#~]*)(?=:|[ \t]+(?:d[bwdqt]|res[bwdq]|equ)\b)/gim;
const C_WORD = /([A-Za-z_]\w{2,})/g;

// The names defined in the code, not counting the word being typed.
function namesInCode(doc, typedFrom, typedTo, pattern) {
  const text = doc.sliceString(0, typedFrom) + " " + doc.sliceString(typedTo);
  const found = new Set();
  for (const m of text.matchAll(pattern)) found.add(m[1]);
  return [...found];
}

function completionLists(phrase) {
  const kw = phrase("completion keyword");
  const builtin = phrase("completion builtin");
  const c = [...listOf(C_KEYWORDS, "keyword", kw), ...listOf(C_LIBRARY, "function", builtin)];
  return {
    python: [...listOf(PY_KEYWORDS, "keyword", kw), ...listOf([...PY_BUILTINS].join(" "), "function", builtin)],
    nasm: [
      ...listOf(NASM_INSTRUCTIONS, "keyword", kw),
      ...listOf(NASM_IO_MACROS, "function", builtin),
      ...listOf([...REGISTERS].join(" "), "variable", builtin),
      ...listOf([...DIRECTIVES].join(" "), "keyword", kw),
    ],
    c,
    cpp: [...c, ...listOf(CPP_KEYWORDS, "keyword", kw), ...listOf(CPP_LIBRARY, "function", builtin)],
  };
}

const LINE_COMMENT = { python: "#", nasm: ";", c: "//", cpp: "//" };

function wordCompletion(root) {
  let lists = null;
  return (context) => {
    const lang = root.getAttribute("data-lang") || "";
    if (!(lang in LINE_COMMENT)) return null;
    if (!lists) lists = completionLists((key) => context.state.phrase(key));
    const line = context.state.doc.lineAt(context.pos);
    const before = line.text.slice(0, context.pos - line.from);
    if (before.includes(LINE_COMMENT[lang])) return null;
    const typed = WORD_BEFORE.exec(before);
    if (!typed && !context.explicit) return null;
    const from = typed ? context.pos - typed[0].length : context.pos;
    let mine;
    if (lang === "python") {
      const node = syntaxTree(context.state).resolveInner(context.pos, -1).name;
      if (node === "String") return null;
      const local = localCompletionSource(context);
      mine = local ? local.options : [];
    } else {
      const pattern = lang === "nasm" ? NASM_LABEL : C_WORD;
      mine = namesInCode(context.state.doc, from, context.pos, pattern).map((label) => ({ label, type: "variable" }));
    }
    const own = context.state.phrase("completion yours");
    mine = mine.map((o) => ({ ...o, detail: own, boost: 1 }));
    const taken = new Set(mine.map((o) => o.label));
    return {
      from,
      options: [...mine, ...lists[lang].filter((o) => !taken.has(o.label))],
      validFor: /^[\w.$@?#~]*$/,
    };
  };
}

// Enter takes the entry only when the typed text is not already a whole entry: Enter after a
// finished word is a newline, never a lost keystroke. Tab is not ours (it indents).
function enterAccepts(view) {
  if (completionStatus(view.state) !== "active") return false;
  const selected = selectedCompletion(view.state);
  const head = view.state.selection.main.head;
  const line = view.state.doc.lineAt(head);
  const typed = WORD_BEFORE.exec(line.text.slice(0, head - line.from));
  if (!selected || !typed) return false;
  // A word that is itself an entry ("total" next to "total_sum") is finished: newline.
  if (currentCompletions(view.state).some((entry) => entry.label === typed[0])) return false;
  return acceptCompletion(view);
}

// Esc closes the list and then goes on to the editor's own Esc handling (Esc then Tab leaves).
function closeThenPass(view) {
  closeCompletion(view);
  return false;
}

function completionExtension(root) {
  return [
    autocompletion({ override: [wordCompletion(root)], defaultKeymap: false, icons: false }),
    Prec.highest(
      keymap.of([
        { key: "Enter", run: enterAccepts },
        { key: "Escape", run: closeThenPass },
        { key: "ArrowDown", run: moveCompletionSelection(true) },
        { key: "ArrowUp", run: moveCompletionSelection(false) },
        { key: "Ctrl-Space", run: startCompletion },
      ]),
    ),
  ];
}

function languageExtension(name) {
  const make = LANGUAGES[name];
  return make ? make() : [];
}

// The editor's look comes from the design system's tokens (CSS custom properties), so it
// follows the site's light and dark theme. Its background is --surface, not the
// read-only code's --surface-sunken: it must not look like disabled text.
const theme = EditorView.theme({
  "&": { height: "100%", color: "var(--ink)", backgroundColor: "var(--surface)", fontSize: "15px" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "22px", overflow: "auto" },
  ".cm-content": { padding: "var(--space-3) 0", caretColor: "var(--ink)" },
  ".cm-line": { padding: "0 var(--space-4)" },
  ".cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--ink)", borderLeftWidth: "2px" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection": {
    backgroundColor: "var(--code-selection)",
  },
  ".cm-activeLine": { backgroundColor: "var(--code-activeline)" },
  ".cm-gutters": {
    backgroundColor: "var(--surface-sunken)",
    color: "var(--code-gutter)",
    border: "none",
    borderRight: "1px solid var(--line)",
  },
  ".cm-lineNumbers .cm-gutterElement": { padding: "0 var(--space-2) 0 var(--space-3)", minWidth: "4ch" },
  ".cm-activeLineGutter": { backgroundColor: "var(--code-activeline)", color: "var(--ink)", fontWeight: "700" },
  ".cm-foldGutter .cm-gutterElement": { cursor: "pointer", padding: "0 var(--space-1)" },
  ".cm-selectionMatch": { backgroundColor: "var(--code-match)" },
  "&.cm-focused .cm-matchingBracket": { backgroundColor: "var(--code-match)", outline: "1px solid var(--line-strong)" },
  "&.cm-focused .cm-nonmatchingBracket": { backgroundColor: "var(--fail-soft)" },
  ".cm-foldPlaceholder": {
    backgroundColor: "var(--surface-sunken)",
    border: "1px solid var(--line-strong)",
    color: "var(--ink-muted)",
  },
  ".cm-searchMatch": { backgroundColor: "var(--code-match)", outline: "1px solid var(--line-strong)" },
  ".cm-searchMatch.cm-searchMatch-selected": { backgroundColor: "var(--code-selection)" },
  ".cm-panels": {
    backgroundColor: "var(--surface-sunken)",
    color: "var(--ink)",
    fontFamily: "var(--font-sans)",
    // On a phone the search panel is taller than the box: it scrolls, nothing is cut.
    maxHeight: "70%",
    overflow: "auto",
  },
  ".cm-panels-bottom": { borderTop: "1px solid var(--line-strong)" },
  ".cm-panels-top": { borderBottom: "1px solid var(--line-strong)" },
  ".cm-panel.cm-search": { padding: "var(--space-2) var(--space-3)" },
  ".cm-panel.cm-search input.cm-textfield, .cm-panel.cm-search button": {
    minHeight: "var(--size-control)",
    fontSize: "15px",
    color: "var(--ink)",
    border: "1px solid var(--line-strong)",
    borderRadius: "var(--radius-sm)",
    backgroundColor: "var(--surface)",
    backgroundImage: "none",
  },
  ".cm-panel.cm-search button:hover": { backgroundColor: "var(--surface-sunken)" },
  ".cm-panel.cm-search input.cm-textfield": { padding: "0 var(--space-3)", margin: "var(--space-1)" },
  ".cm-panel.cm-search button": { padding: "0 var(--space-3)", margin: "var(--space-1)" },
  ".cm-panel.cm-search label": {
    display: "inline-flex",
    alignItems: "center",
    gap: "var(--space-1)",
    minHeight: "var(--size-control)",
    margin: "0 var(--space-2)",
    fontSize: "14px",
  },
  ".cm-panel.cm-search input[type=checkbox]": { width: "var(--size-icon)", height: "var(--size-icon)", margin: "0" },
  ".cm-panel.cm-search [name=close]": { color: "var(--ink)", fontSize: "22px", padding: "0 var(--space-3)" },
  ".hr-tok-builtin": { color: BUILTIN },
  ".cm-line.hr-error-line": { backgroundColor: "var(--fail-soft)" },
  ".cm-gutterElement.hr-error-gutter": {
    backgroundColor: "var(--fail-soft)",
    color: "var(--ink)",
    fontWeight: "700",
    boxShadow: "inset 4px 0 0 var(--fail)",
  },
  ".cm-tooltip": {
    backgroundColor: "var(--surface)",
    color: "var(--ink)",
    border: "1px solid var(--line-strong)",
    borderRadius: "var(--radius-sm)",
    fontFamily: "var(--font-mono)",
  },
  ".cm-tooltip.cm-tooltip-autocomplete > ul": { fontFamily: "var(--font-mono)", maxHeight: "12em" },
  ".cm-tooltip-autocomplete ul li": { padding: "var(--space-1) var(--space-3)" },
  ".cm-tooltip-autocomplete ul li[aria-selected]": { backgroundColor: "var(--code-selection)", color: "var(--ink)" },
  ".cm-completionDetail": {
    color: "var(--ink-muted)",
    fontFamily: "var(--font-sans)",
    fontSize: "13px",
    marginLeft: "var(--space-3)",
    fontStyle: "normal",
  },
  ".cm-completionMatchedText": { fontWeight: "700", textDecoration: "none" },
});

// Marks the line the page's error box names. The result arrives by polling, after the
// editor is mounted, so this runs again after each swap; each new box is marked once, so
// a later swap of the page does not mark again over what the student has edited.
// Listeners on document, window or <body> outlive a boosted page change (boost.js, NFR-20):
// hrNav takes them off again when the page is left.
function onPage(target, type, fn) {
  if (window.hrNav) window.hrNav.listen(target, type, fn);
  else target.addEventListener(type, fn);
}

function markErrorLine(view) {
  let seen = null;
  function apply() {
    const box = document.getElementById("greska");
    if (!box || box === seen) return;
    seen = box;
    const n = parseInt(box.getAttribute("data-error-line") || "", 10);
    if (!(n >= 1 && n <= view.state.doc.lines)) return;
    const line = view.state.doc.line(n);
    view.dispatch({ effects: [setErrorLine.of(line.from), EditorView.scrollIntoView(line.from, { y: "center" })] });
  }
  apply();
  onPage(document.body, "htmx:afterSettle", apply);
}

function mount(root) {
  const ta = root.querySelector("textarea.hr-editor__input");
  const frame = root.querySelector(".hr-editor__frame");
  if (!ta || !frame || root.classList.contains("hr-editor--cm")) return;

  const count = root.querySelector("[data-count]");
  const keys = root.querySelector(".hr-editor__keys");
  const keysHtml = keys ? keys.innerHTML : "";
  const exitText = root.getAttribute("data-exit-text") || "Pritisni Tab da izađeš iz editora.";
  const countText = root.getAttribute("data-count-text") || "{n} / {max} znakova";
  const numberLocale = root.getAttribute("data-number-locale") || "sr-Latn-RS";
  const max = parseInt(ta.getAttribute("data-max") || "0", 10);
  let phrases = {};
  try {
    phrases = JSON.parse(root.getAttribute("data-phrases") || "{}");
  } catch (e) {
    phrases = {};
  }

  let escArmed = false;
  function arm(on) {
    escArmed = on;
    if (!keys) return;
    if (on) {
      const strong = document.createElement("strong");
      strong.textContent = exitText;
      keys.textContent = "";
      keys.appendChild(strong);
    } else {
      keys.innerHTML = keysHtml;
    }
  }

  function updateCount(length) {
    if (!count || !max) return;
    count.textContent = countText
      .replace("{n}", length.toLocaleString(numberLocale))
      .replace("{max}", max.toLocaleString(numberLocale));
    count.classList.toggle("is-over", length > max);
  }

  // Esc then Tab leaves the editor (WCAG 2.1.2): the Tab after an Esc is not ours.
  function tab(view) {
    if (escArmed) {
      arm(false);
      return false;
    }
    const doc = view.state.doc;
    const oneLine = view.state.selection.ranges.every((r) => doc.lineAt(r.from).number === doc.lineAt(r.to).number);
    if (!oneLine) return indentMore(view);
    // Up to the next multiple of 4 columns, as the old editor did.
    view.dispatch(
      view.state.changeByRange((range) => {
        const column = range.from - doc.lineAt(range.from).from;
        const spaces = INDENT.slice(column % 4);
        return {
          changes: { from: range.from, to: range.to, insert: spaces },
          range: EditorSelection.cursor(range.from + spaces.length),
        };
      }),
      { scrollIntoView: true, userEvent: "input" },
    );
    return true;
  }
  function shiftTab(view) {
    // Esc then Shift+Tab leaves backwards, as Esc then Tab leaves forwards.
    if (escArmed) {
      arm(false);
      return false;
    }
    return indentLess(view);
  }

  const language = new Compartment();
  const label = root.getAttribute("data-label") || "";
  const describedBy = ta.getAttribute("aria-describedby") || "";
  const contentAttributes = {
    spellcheck: "false",
    autocorrect: "off",
    autocapitalize: "off",
    autocomplete: "off",
    // axe: a region that scrolls needs focusable content, and a contenteditable alone does
    // not count. The content is in the tab order already, so this adds no second stop.
    tabindex: "0",
  };
  if (label) contentAttributes["aria-label"] = label;
  if (describedBy) contentAttributes["aria-describedby"] = describedBy;
  if (ta.getAttribute("aria-invalid")) contentAttributes["aria-invalid"] = "true";

  const host = document.createElement("div");
  host.className = "hr-editor__cm";
  frame.appendChild(host);

  const view = new EditorView({
    parent: host,
    state: EditorState.create({
      doc: ta.value,
      extensions: [
        EditorState.phrases.of(phrases),
        indentUnit.of(INDENT),
        EditorState.tabSize.of(4),
        lineNumbers(),
        highlightActiveLineGutter(),
        foldGutter(),
        history(),
        drawSelection(),
        dropCursor(),
        EditorState.allowMultipleSelections.of(true),
        indentOnInput(),
        bracketMatching(),
        closeBrackets(),
        // As in VS Code: Alt+click adds a cursor, Shift+Alt+drag selects a column.
        EditorView.clickAddsSelectionRange.of((event) => event.altKey),
        rectangularSelection({ eventFilter: (event) => event.altKey && event.shiftKey && event.button === 0 }),
        highlightActiveLine(),
        highlightSelectionMatches(),
        errorLine,
        language.of(languageExtension(root.getAttribute("data-lang") || "")),
        // Only a student's editor, and only when the assignment turns it on.
        root.hasAttribute("data-student-editor") && root.getAttribute("data-completion") === "on"
          ? completionExtension(root)
          : [],
        EditorView.contentAttributes.of(contentAttributes),
        EditorView.domEventHandlers({
          keydown(event) {
            if (event.key === "Escape") arm(true);
            else if (event.key !== "Tab" && event.key !== "Shift") arm(false);
            return false;
          },
          blur() {
            arm(false);
            return false;
          },
        }),
        keymap.of([
          { key: "Tab", run: tab, shift: shiftTab },
          ...closeBracketsKeymap,
          ...defaultKeymap,
          ...searchKeymap,
          ...historyKeymap,
          ...foldKeymap,
        ]),
        theme,
        EditorView.updateListener.of((update) => {
          if (!update.docChanged) return;
          // The textarea is the form field: it always holds the editor's text. The
          // input event tells draft.js to save the server draft (FR-110).
          ta.value = update.state.doc.toString();
          ta.dispatchEvent(new Event("input", { bubbles: true }));
          updateCount(update.state.doc.length);
        }),
      ],
    }),
  });

  // Other scripts focus the field by its id.
  ta.focus = () => view.focus();
  ta.scrollIntoView = (options) => host.scrollIntoView(options);

  // The hidden textarea cannot take focus: the error links (#id) and the field's label
  // go to the editor instead.
  const linkSelector = !ta.id ? "" : `a[href="#${ta.id}"], label[for="${ta.id}"]`;
  onPage(document, "click", (event) => {
    const target = linkSelector && event.target instanceof Element ? event.target.closest(linkSelector) : null;
    if (!target) return;
    event.preventDefault();
    host.scrollIntoView({ block: "center" });
    view.focus();
  });

  // The textarea may be restored by the browser before this script runs (the server
  // draws the draft into it, FR-110). A later restore (back-forward cache) is copied in.
  onPage(window, "pageshow", () => {
    if (ta.value !== view.state.doc.toString()) {
      view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: ta.value } });
    }
  });

  root.addEventListener("hr-language", () => {
    view.dispatch({ effects: language.reconfigure(languageExtension(root.getAttribute("data-lang") || "")) });
  });

  // check-fix-line.js ("Ispraviću rešenje") puts the cursor on a line through this.
  root.hrView = view;
  // The teacher's solution editor shows the line the solution check names (ticket 180).
  if (root.hasAttribute("data-student-editor") || root.hasAttribute("data-teacher-editor")) markErrorLine(view);

  root.classList.add("hr-editor--cm");
  updateCount(view.state.doc.length);
}

// A language picker: <select data-editor-for="TEXTAREA_ID"> whose options carry
// data-highlight switches the editor's language; with data-accept-for="FILE_INPUT_ID" the
// options' data-accept also set that file field's accept list, and data-accept-text-for="ID"
// names an element their data-accept-text fills (FR-53).
function applyPicker(select) {
  const option = select.options[select.selectedIndex];
  if (!option) return;
  const ta = document.getElementById(select.getAttribute("data-editor-for"));
  const root = ta && ta.closest(".hr-editor");
  const lang = option.getAttribute("data-highlight") || "";
  if (root && root.getAttribute("data-lang") !== lang) {
    root.setAttribute("data-lang", lang);
    root.dispatchEvent(new Event("hr-language"));
  }
  const file = document.getElementById(select.getAttribute("data-accept-for") || "");
  const accept = option.getAttribute("data-accept");
  if (file && accept) file.setAttribute("accept", accept);
  const text = document.getElementById(select.getAttribute("data-accept-text-for") || "");
  const words = option.getAttribute("data-accept-text");
  if (text && words) text.textContent = words;
}

function followPicker(select) {
  select.addEventListener("change", () => applyPicker(select));
  // A reload or Back can restore an earlier choice without a change event (Firefox
  // restores form fields; the back-forward cache restores the page).
  applyPicker(select);
  onPage(window, "pageshow", () => applyPicker(select));
}

// "Popravi ovo rešenje" on the result page: the editor is on the same page.
function focusEditorLinks() {
  document.querySelectorAll("[data-focus-editor]").forEach((link) => {
    link.addEventListener("click", (event) => {
      const ta = document.getElementById("code");
      if (!ta) return;
      event.preventDefault();
      ta.scrollIntoView({ block: "center" });
      ta.focus();
    });
  });
}

function init() {
  document.querySelectorAll(".hr-editor[data-student-editor], .hr-editor[data-teacher-editor]").forEach(mount);
  document.querySelectorAll("select[data-editor-for]").forEach(followPicker);
  focusEditorLinks();
}
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
else init();
