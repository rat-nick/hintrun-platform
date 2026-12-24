import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum, auto
from typing import Literal

# Which language's code the FR-20 line rule looks for, from the language profile's
# leak_rules (config.toml). "python" is the rule every hint had before NASM (FR-56);
# "flask" is python plus Flask and SQL code (FR-78, _WEB_CODE); "c" is C and C++ code
# (FR-84, _C_CODE), for both profiles.
LeakRules = Literal["python", "nasm", "flask", "c"]


class LeakReason(StrEnum):
    CODE_BLOCK = auto()
    LONG_CODE_LINE = auto()
    REFERENCE_SIMILARITY = auto()


# An opening fence alone is enough to reject; matching the closing fence would only let
# a hint with an unclosed fence through.
_FENCE = re.compile(r"^\s*(```|~~~)", re.MULTILINE)

# Deliberately loose. A long Serbian or English sentence has none of these, a long line of
# Python has several. The Python rules look at no words of either language, so English
# hints (FR-85) face them unchanged; the Serbian word lists below are NASM's and C's.
# Over-rejecting costs a student one hint; a leaked solution costs the product.
_CODE_CHARACTERS = re.compile(r"[=()\[\]{}:]")

# GNU tools quote a symbol as `main' (ld: "undefined reference to `main'"), and the
# NASM prompt asks the model to explain linker messages. That form is read as the
# plain word, not as the start of a backtick pair. The page (hint_view) does not know
# this form, so next to a real pair it may show a different span as code; both spans
# are checked here either way.
_TOOL_QUOTE = re.compile(r"`([\w.$@]+)'")
# How backticks pair, here and on the page (hint_view, FR-62): a backtick, one line
# of other characters, a backtick. One pattern, so the check and the page agree.
BACKTICK_PAIR = re.compile(r"`([^`\n]+)`")
_ONE_WORD = re.compile(r"\w+")
# A line with one of these may hold a string literal, where whitespace is not ignored.
_QUOTE_CHARACTERS = re.compile("[\"'`]")
# Not a word, a label, a register or a code character: what a removed fragment leaves
# for the prose rules.
_FRAGMENT_PLACEHOLDER = "\u2026"

# Very short lines such as "return x" match almost any solution, so they are not compared.
_MIN_SIMILARITY_LINE_LENGTH = 15

# NASM (FR-56): an instruction with its operands is code on any line, however short
# ("xor eax, eax" alone on a line is the whole fix); a mnemonic, register, macro or label
# named alone is not. Assembly has none of the code characters above, so it needs its
# own rule. Mnemonics come from explicit lists, never letter patterns: hints are Serbian,
# and "jer", "jedan", "seti" or "si" must stay words. NASM ignores case.
_CONDITIONS = (
    "e|ne|z|nz|g|ge|l|le|a|ae|b|be|c|nc|o|no|s|ns|p|np|pe|po|"
    "na|nae|nb|nbe|ng|nge|nl|nle"
)
_MNEMONICS = (
    "mov|movzx|movsx|add|adc|sub|sbb|cmp|test|and|or|xor|lea|xchg|mul|imul|div|idiv|"
    "inc|dec|neg|not|push|pop|shl|shr|sal|sar|rol|ror|"
    rf"set(?:{_CONDITIONS})|cmov(?:{_CONDITIONS})"
)
# Registers that are not Serbian words. al, ah, si and di are ("da li si"), so they
# count only as the first of two operands, where a comma follows.
_REGISTER = r"(?:e?[abcd]x|e(?:si|di|bp|sp|ip)|[bcd][hl]|sp|bp)"
_ANY_REGISTER = rf"(?:{_REGISTER}|al|ah|si|di)"
_NASM_INSTRUCTION = re.compile(
    # An instruction with a register or memory operand. "[" is a code character too,
    # but that rule waits for a long line.
    rf"\b(?:{_MNEMONICS})\s+(?:{_REGISTER}\b|{_ANY_REGISTER}\s*,"
    r"|(?:(?:byte|word|dword|qword)\s+)?\[)"
    # SASM's io.inc macros take a size and a value ("GET_DEC 4, eax"), or a value alone.
    rf"|\b(?:GET|PRINT)_[A-Z]+\s+(?:\d+\s*,|{_REGISTER}\b|['\"])"
    r"|\bint\s+(?:0x[0-9a-f]+|[0-9a-f]+h)\b"
    # Directives and data definitions with their operand ("section .data", "max resd 1").
    r"|\bsection\s+\.[a-z]+|%include\s+['\"<]|\b(?:res[bwdq]|d[bwdq])\s+(?:\d|['\"])",
    re.IGNORECASE,
)
# A jump's operand is a label, and a label can be any word: "jmp ide dalje" is a
# sentence. So a jump counts as code only with a label the student's program or the
# reference defines. The same holds for global: "global CMAIN" is the whole fix for a
# link error, while "CMAIN mora biti global da" is a sentence. "je" and "ja" are Serbian
# words ("is", "I"): "kada je kraj" stays a sentence even when kraj is a label, so for
# them only a line that is nothing but the jump counts.
_SERBIAN_JUMPS = r"je|ja"
_JUMP = re.compile(
    rf"\b(?!(?:{_SERBIAN_JUMPS})\b)"
    rf"(?:j(?:mp|cxz|ecxz|{_CONDITIONS})|call|loop(?:e|ne|z|nz)?|global)"
    r"\s+([a-z_.][a-z0-9_.]*)\b",
    re.IGNORECASE,
)
_SERBIAN_WORD_JUMP = re.compile(
    rf"^\s*(?:{_SERBIAN_JUMPS})\s+([a-z_.][a-z0-9_.]*)\s*\.?\s*$", re.IGNORECASE
)
_LABEL_DEFINITION = re.compile(r"^\s*([A-Za-z_.][A-Za-z0-9_.]*):", re.MULTILINE)

# Flask and sqlite3 (FR-78), the "flask" rules: the python rules plus these.
# `session["user_id"] = 1` or `request.form["ime"]` alone is often the whole fix, and
# shorter than the code-line length, so these forms are code on any line. A name alone
# (request.form, session, execute, commit, jsonify, abort) is not: the Flask prompt
# points to the concept by its name. Not part of the python rules, so Python hints are
# judged exactly as before (their leak rejection rate is evaluation data).
_WEB_CODE = re.compile(
    # No space before "(" or "[" or around ".": "request.form (podaci forme)" and
    # "session [ono što prijava upiše]" are prose (ticket 061 review).
    # A decorator with its arguments: @app.route("/x"), @app.post(...).
    r"@[A-Za-z_][\w.]*\("
    # A request attribute read or called: request.form["x"], request.args.get(...).
    r"|\brequest\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*[\[(]"
    # The session read or written: session["user_id"] = ..., session.get(...).
    r"|\bsession(?:\[|\.[A-Za-z_]\w*\()"
    # A query run, a transaction ended: cursor.execute(...), conn.commit().
    r"|\.(?:execute(?:many|script)?|commit|rollback)\("
    # Calls that are the whole fix on their own.
    r"|\b(?:(?:check|generate)_password_hash|abort|jsonify)\("
    # A route's method list: methods=["POST"].
    r"|\bmethods\s*="
    # An SQL statement, in any letter case, in its statement shape: "posle INSERT INTO
    # naredbe" names the statement and stays prose.
    r"|(?i:\binsert\s+into\s+\w+\s*(?:\(|values\b)"
    r"|\bdelete\s+from\s+\w+\s+where\b"
    r"|\bupdate\s+\w+\s+set\b"
    r"|\bselect\s+[\w*,. ]+?\s+from\s+\w+)"
)

# C and C++ (FR-84), the "c" rules of both profiles: a statement, a control line with
# its condition, a call with its arguments, an include and a declaration are code on
# any line, however short ("i++", "return 0;" or "&n" alone is often the whole fix). A
# name alone is not (scanf, long long, cmath, break, endl, main()): the prompt names the
# concept by it. "do" and "auto" are Serbian words, so they count only in a code shape,
# and so do "C++" and "g++" (not an increment).
_C_TYPE = (
    r"(?:(?:unsigned|signed)\s+)?"
    r"(?:long\s+long|long\s+double|long|int|short|char|float|double|bool|size_t"
    # A library type with its template arguments, one level nested: vector<pair<int,int>>.
    r"|(?:std::)?(?:string|vector|map|set|pair|queue|stack|deque)\b"
    r"(?:\s*<[^<>\n]*(?:<[^<>\n]*>[^<>\n]*)?>)?)"
)
_C_TYPE_WORD = r"(?:long|int|short|char|float|double|bool|signed|unsigned)\b"
_C_CODE = re.compile(
    # A declaration: a type, then a name that is not another type word, then what only
    # a declaration has next ("long long sum = 0", "int a[100]", "int main(", "int a, b").
    # "int main, ne void main" names what the compiler asks for; "int main(" is code.
    rf"\b{_C_TYPE}(?:\s+|\s*[*&]\s*)(?!{_C_TYPE_WORD}|main\b(?!\s*\())"
    r"[A-Za-z_]\w*\s*(?:=(?!=)|\[|\(|;|,|\{)"
    # An assignment, compound or not: "x = 0", "s += a[i]", "a[i] = x".
    r"|\b[A-Za-z_]\w*(?:\s*\[[^\]\n]*\])?\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)\s*[\w\"'(&+\-!.*]"
    # An increment or decrement: "i++", "i ++", "--n", "a[i]++". C++ and g++ are names
    # here; _C_NAMED_CODE counts them when c or g is a variable. So is bits/stdc++.h.
    r"|\b(?![CcGg]\s*\+\+)[A-Za-z_]\w*(?:\[[^\]\n]*\])?\s*(?:\+\+|--)(?!\.\w)"
    r"|(?:\+\+|--)[A-Za-z_]"
    # A control line with its condition, a do or else block.
    r"|\b(?:if|while|for|switch)\s*\(|\b(?:do|else)\s*\{"
    # A call with arguments, the name glued to its parenthesis: "scanf(", "v.push_back(",
    # "std::sort(". "uslov (u redu 5)" is prose, and so is "main()".
    r"|\b[A-Za-z_]\w*(?:(?:\.|->|::)[A-Za-z_]\w*)*(?:<[\w:, ]*>)?\((?!\s*\))"
    # A stream with what goes in or out: "cout << x", "cin >> n", "<< endl", << "\n".
    r"|\b(?:std::)?(?:cout|cin|cerr|clog)\s*(?:<<|>>)\s*[\w\"'(]"
    r"|(?:<<|>>)\s*(?:(?:std::)?endl\b|[\"'])"
    # A variable's address, as scanf needs it: "&n".
    r"|(?<![\w&])&[A-Za-z_]"
    # A return with its value, a break or continue as a statement.
    r"|\breturn\s*;|\breturn\s+(?:-?\d|true\b|false\b|[\w.]+\s*\()"
    r"|\breturn\s+[\w.\[\]]+\s*(?:;|[-+*/%]\s*[\w(])"
    r"|\b(?:break|continue)\s*;"
    # An include or a define with its operand ("#include" alone is a name).
    r"|#\s*include\s*[<\"]|#\s*define\s+[A-Za-z_]"
)
# A comparison is code when an operand is a name of the programs, or both are numbers:
# "i <= n", "i<n", "n % 2 == 0". "Proveri da li treba <= ili <" names the operator
# between two words, and "zbir > 2 milijarde" compares in words unless zbir is a
# variable. A single < or > is not part of <<, >> or ->, and the angle brackets of a
# template or header name ("vector<int>", "<stdio.h>") are blanked out first
# (_C_ANGLE_NAME).
_C_COMPARISON = re.compile(
    r"(?<![\w.])([A-Za-z_]\w*|\d+)(?:\s*\[[^\]\n]*\])?\s*"
    r"(?:==|!=|<=|>=|(?<![<>\-])[<>](?![<>=]))"
    r"\s*-?([A-Za-z_]\w*|\d+)"
)
# Angle brackets that are no comparison: the arguments of a library template, right
# after its name ("vector<pair<int, int>>"), and a header ("<stdio.h>", "<cmath>").
# Nothing wider: "kada je n<0, a kada n>0" is two comparisons.
_C_TEMPLATE_NAMES = (
    "vector|map|set|pair|queue|stack|deque|priority_queue|array|list|"
    "unordered_map|unordered_set|basic_string|basic_ostream|basic_istream"
)
_C_HEADER_NAMES = (
    "iostream|cmath|cstdio|cstdlib|cstring|string|vector|algorithm|iomanip|map|set|"
    "queue|stack|deque|utility|numeric|climits|cctype|ctime|sstream|fstream|bitset"
)
_C_ANGLE_NAME = re.compile(
    rf"\b(?:{_C_TEMPLATE_NAMES})\s*<[\w:, *&]*(?:<[\w:, *&]*>[\w:, *&]*)?>"
    rf"|<(?:[\w/+]+\.h|{_C_HEADER_NAMES})>"
)
# What names are not in a program: its string and character literals and comments
# ("%c" names no variable c, "\n" no n).
_C_NOT_NAMES = re.compile(
    r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|//[^\n]*|/\*.*?\*/', re.DOTALL
)
# main is always declared, so "int main, ne void main" names what the compiler asks for.
_C_ALWAYS_DECLARED = frozenset({"main"})
# What gcc and ld put in quotes in their messages, as a student sees them: a type, a
# signature or an operator name ('std::vector<int>', `vrsta[abi:cxx11](int)',
# 'operator<<', 'int(int)'). Quoted that way it names, so the code rules skip it; a
# quoted statement ('i++', 'scanf("%d", &n)') is still code.
# gcc in a UTF-8 locale quotes with \u2018 and \u2019; the model may copy those.
_C_QUOTED = re.compile(r"'([^'\n]+)'|`([^`'\n]+)'|\u2018([^\u2019\n]+)\u2019")
_C_TYPE_PART = (
    r"[A-Za-z_][\w:]*(?:\[abi:\w+\])?"
    r"(?:<[\w:, *&]*(?:<[\w:, *&]*>[\w:, *&]*)?>)?\s*[*&]*"
)
_C_TYPE_NAME = rf"(?:{_C_TYPE_PART})(?:\s+{_C_TYPE_PART})*"
_C_QUOTED_NAME = re.compile(
    rf"\s*(?:{_C_TYPE_NAME}\s*)?"
    r"(?:operator\s*(?:<<|>>|\(\)|\[\]|[-+*/%=<>!&|^]{1,3})"
    rf"|\(\s*(?:{_C_TYPE_NAME}(?:\s*,\s*{_C_TYPE_NAME})*)?\s*\))?\s*"
)
# Shapes that are code only with a name of the programs, since the same words are prose
# otherwise: a type before a variable ("long long s", the whole fix for an overflow;
# "tip int je" is a sentence), and c++ or g++ when c or g is a variable (else the
# language and the compiler).
_C_NAMED_CODE = re.compile(
    rf"\b{_C_TYPE}(?:\s+|\s*[*&]\s*)(?!{_C_TYPE_WORD})([A-Za-z_]\w*)\b"
    r"|\b([CcGg])\s*\+\+"
)
# Short Serbian words that are often a one-letter variable too: "int i long long" and
# "tip int a ne long" are sentences.
_SERBIAN_SHORT_WORDS = frozenset(
    [
        "i",
        "a",
        "u",
        "o",
        "ili",
        "je",
        "da",
        "na",
        "za",
        "od",
        "do",
        "iz",
        "se",
        "li",
        "ne",
        "ni",
        "pa",
        "te",
        "to",
        "sa",
        "po",
    ]
)
# A printf or scanf conversion ("%lld", "%.2f"): code when the student's program does not
# have it, because then it is the change ("učitaj sa %lld"); the student's own "%d" is a
# place to point at. No space flag: "50% dece" is prose.
_C_FORMAT = re.compile(
    r"%[-+#0]*\d*(?:\.\d+)?(?:hh|h|ll|l|L|z|j|t|I64)?[diouxXeEfFgGaAcsp]"
)
_C_NAME = re.compile(r"[A-Za-z_]\w*")


def check_hint(
    hint: str,
    max_code_line_length: int,
    reference: str | None = None,
    similarity_threshold: float = 0.8,
    student_code: str = "",
    rules: LeakRules = "python",
) -> LeakReason | None:
    """
    Return the reason the hint must not be shown, or None if it may be shown.

    The rules run in a fixed order so that the reason stored with a rejected hint is
    deterministic. The code rules (FR-20) judge only the text outside code fragments;
    a code fragment must be the student's own code, while one word in backticks is
    prose (FR-61). Reference lines the student's
    code already contains are not compared: quoting the student's own line back
    reveals nothing.
    """
    if _FENCE.search(hint):
        return LeakReason.CODE_BLOCK
    # The fragment rule (FR-61) refines FR-20, so its rejections are stored as
    # long_code_line too: the schema fixes the column's values.
    quoted = _quote_own_fragments(hint, student_code)
    if quoted is None:
        return LeakReason.LONG_CODE_LINE
    if _has_long_code_line(quoted.prose(), max_code_line_length):
        return LeakReason.LONG_CODE_LINE
    if rules == "nasm" and _has_nasm_code(quoted, student_code, reference):
        return LeakReason.LONG_CODE_LINE
    if rules == "flask" and _has_web_code(quoted):
        return LeakReason.LONG_CODE_LINE
    if rules == "c" and _has_c_code(quoted, student_code, reference):
        return LeakReason.LONG_CODE_LINE
    # Runs on the whole hint, fragments included (FR-21 is unchanged by FR-61).
    if reference is not None and _is_similar_to_reference(
        hint, reference, similarity_threshold, student_code
    ):
        return LeakReason.REFERENCE_SIMILARITY
    return None


@dataclass(frozen=True)
class _Quoted:
    """A hint without its backticks, and where its fragments of the student's code
    are in that text."""

    text: str
    fragments: tuple[tuple[int, int], ...]

    def prose(self) -> str:
        """The text with each fragment replaced by a placeholder, for the rules that
        judge prose. A placeholder rather than nothing, so the words around a fragment
        are not glued into code ("`ret` je kraj" must not become "je kraj")."""
        pieces: list[str] = []
        previous_end = 0
        for start, end in self.fragments:
            pieces.append(self.text[previous_end:start])
            pieces.append(_FRAGMENT_PLACEHOLDER)
            previous_end = end
        pieces.append(self.text[previous_end:])
        return "".join(pieces)

    def within_a_fragment(self, start: int, end: int) -> bool:
        return any(
            fragment_start <= start and end <= fragment_end
            for fragment_start, fragment_end in self.fragments
        )


def _quote_own_fragments(hint: str, student_code: str) -> _Quoted | None:
    """
    The hint split into prose and code fragments, or None if a code fragment may not
    be shown (FR-61).

    Backticks pair as the page pairs them (hint_view, FR-62): a backtick, one line of
    other characters, a backtick. A pair holding one word (letters, digits,
    underscores) or only whitespace is prose, as if the backticks were not there: a
    hint could always name a variable, keyword or mnemonic. Every other pair is a
    code fragment and may be shown only when it is a contiguous part of one line of
    the student's code (_is_own_fragment) and not glued to a letter or digit of the
    prose or directly to another pair ("`range(1, n` + 1`):`", "`brojac``+= x`"). Backticks that
    pair with nothing (unmatched, empty, or around a line break) stay in the prose,
    as before FR-61.
    """
    # The quote marks become spaces, so the NASM rules still read "global `CMAIN'"
    # as "global CMAIN"; same length, so offsets stay put.
    source = _TOOL_QUOTE.sub(r" \1 ", hint)
    pairs = list(BACKTICK_PAIR.finditer(source))
    text = ""
    fragments: list[tuple[int, int]] = []
    position = 0
    for index, pair in enumerate(pairs):
        text += source[position : pair.start()]
        position = pair.end()
        content = pair.group(1)
        if _is_prose(content):
            text += content
            continue
        # Directly next to another pair, the page shows both as one piece of code.
        after_a_pair = index > 0 and pairs[index - 1].end() == pair.start()
        before_a_pair = (
            index + 1 < len(pairs) and pairs[index + 1].start() == pair.end()
        )
        if (
            not _is_own_fragment(content, student_code)
            or after_a_pair
            or before_a_pair
            or _is_word_character(source[pair.start() - 1 : pair.start()])
            or _is_word_character(source[pair.end() : pair.end() + 1])
        ):
            return None
        fragments.append((len(text), len(text) + len(content)))
        text += content
    text += source[position:]
    return _Quoted(text, tuple(fragments))


def _is_prose(content: str) -> bool:
    return _ONE_WORD.fullmatch(content.strip()) is not None or not content.strip()


def _is_own_fragment(fragment: str, student_code: str) -> bool:
    # Any line break splitlines() knows: a fragment is at most one line.
    if fragment.splitlines() != [fragment]:
        return False
    wanted = fragment.strip()
    if not wanted:
        return False
    return any(
        _own_code_pattern(wanted, line).search(line)
        for line in student_code.splitlines()
    )


def _own_code_pattern(wanted: str, line: str) -> re.Pattern[str]:
    """
    How code from a hint is found in one line of the student's code, for FR-61's
    fragments and for FR-21's "the student already has this line" alike.

    Whitespace is ignored this way: the ends are trimmed, and each whitespace run in
    `wanted` matches any whitespace run in the line, so indentation, doubled spaces and
    tabs do not matter. Not when the line has a quote character: then the runs must
    match exactly, because inside a string literal a space more or less is the fix
    for an output-format bug ("Zbir je: " for "Zbir je:", two spaces for one).
    Whitespace is never removed altogether (`x=1` does not match "x = 1"). A word
    character at either end must sit on a token boundary of the line (`inc` is not
    in "%include").
    """
    if _QUOTE_CHARACTERS.search(line):
        body = re.escape(wanted)
    else:
        body = r"\s+".join(re.escape(word) for word in wanted.split())
    starts_on_a_token = r"(?<!\w)" if _is_word_character(wanted[0]) else ""
    ends_on_a_token = r"(?!\w)" if _is_word_character(wanted[-1]) else ""
    return re.compile(starts_on_a_token + body + ends_on_a_token)


def _is_word_character(character: str) -> bool:
    return bool(character) and bool(re.match(r"\w", character))


def _has_long_code_line(hint: str, max_length: int) -> bool:
    # splitlines() also handles \r\n, unlike split("\n").
    return any(
        len(line) > max_length and _CODE_CHARACTERS.search(line)
        for line in hint.splitlines()
    )


def _has_nasm_code(quoted: _Quoted, student_code: str, reference: str | None) -> bool:
    """Whether a line of the hint, whatever its length, holds an assembly instruction
    with its operands, or a jump to a label the programs define. A match that lies
    wholly within one fragment of the student's own code does not count; one that
    reaches past a fragment does ("`dec` ecx" names an instruction the student may
    not have)."""
    labels: set[str] | None = None  # read from the programs only when a jump needs them
    line_start = 0
    for line_with_ending in quoted.text.splitlines(keepends=True):
        line = (line_with_ending.splitlines() or [""])[0]
        instructions = _outside_fragments(
            quoted, line_start, _NASM_INSTRUCTION.finditer(line)
        )
        if instructions:
            return True
        jumps = _outside_fragments(quoted, line_start, _JUMP.finditer(line))
        targets = [jump.group(1) for jump in jumps]
        whole_line_jump = _SERBIAN_WORD_JUMP.match(line)
        # From the jump word to the label: the indentation and a closing full stop may
        # lie outside a fragment that quotes the student's own "je kraj".
        if whole_line_jump and not quoted.within_a_fragment(
            line_start + len(line) - len(line.lstrip()),
            line_start + whole_line_jump.end(1),
        ):
            targets.append(whole_line_jump.group(1))
        if targets:
            if labels is None:
                labels = _labels(student_code, reference)
            if any(target.lower() in labels for target in targets):
                return True
        line_start += len(line_with_ending)
    return False


def _has_web_code(quoted: _Quoted) -> bool:
    """Whether the hint holds Flask or SQL code (_WEB_CODE) outside the fragments of
    the student's own code it quotes (FR-61)."""
    return bool(_outside_fragments(quoted, 0, _WEB_CODE.finditer(quoted.text)))


def _has_c_code(quoted: _Quoted, student_code: str, reference: str | None) -> bool:
    """Whether the hint holds C or C++ code outside the fragments of the student's own
    code it quotes (FR-61): a code shape (_C_CODE), a comparison of a name the programs
    use or of two numbers (_C_COMPARISON), a type before such a name or c++ for a
    variable c (_C_NAMED_CODE), or a format the student's program does not have
    (_C_FORMAT). A type, signature or operator name in gcc's quotes is skipped
    (_C_QUOTED)."""
    text = _blanked(_C_QUOTED.finditer(quoted.text), quoted.text, _is_quoted_name)
    if _outside_fragments(quoted, 0, _C_CODE.finditer(text)):
        return True
    formats = _outside_fragments(quoted, 0, _C_FORMAT.finditer(text))
    if any(found.group() not in student_code for found in formats):
        return True
    programs = _C_NOT_NAMES.sub(" ", student_code + "\n" + (reference or ""))
    names = set(_C_NAME.findall(programs))
    without_angle_names = _blanked(_C_ANGLE_NAME.finditer(text), text)
    comparisons = _outside_fragments(
        quoted, 0, _C_COMPARISON.finditer(without_angle_names)
    )
    if any(
        any(operand in names for operand in comparison.groups())
        or all(operand.isdigit() for operand in comparison.groups())
        for comparison in comparisons
    ):
        return True
    named = _outside_fragments(quoted, 0, _C_NAMED_CODE.finditer(text))
    declared_names = names - _SERBIAN_SHORT_WORDS - _C_ALWAYS_DECLARED
    return any(
        (variable is not None and variable in declared_names)
        or (letter is not None and letter in names)
        for variable, letter in (found.groups() for found in named)
    )


def _is_quoted_name(found: re.Match[str]) -> bool:
    content = next(group for group in found.groups() if group is not None)
    return _C_QUOTED_NAME.fullmatch(content) is not None


def _blanked(
    matches: Iterable[re.Match[str]],
    text: str,
    wanted: Callable[[re.Match[str]], bool] = lambda found: True,
) -> str:
    """The text with each wanted match replaced by spaces of the same length, so the
    offsets still say where the fragments are."""
    pieces = list(text)
    for found in matches:
        if wanted(found):
            pieces[found.start() : found.end()] = " " * (found.end() - found.start())
    return "".join(pieces)


def _outside_fragments(
    quoted: _Quoted, line_start: int, matches: Iterable[re.Match[str]]
) -> list[re.Match[str]]:
    """The matches in a line of quoted.text that reach outside every fragment."""
    return [
        match
        for match in matches
        if not quoted.within_a_fragment(
            line_start + match.start(), line_start + match.end()
        )
    ]


def _labels(student_code: str, reference: str | None) -> set[str]:
    """The labels the student's program and the reference define, in lower case: NASM
    labels are case sensitive, but a hint that changes the case still names one."""
    programs = student_code + "\n" + (reference or "")
    return {name.lower() for name in _LABEL_DEFINITION.findall(programs)}


def _is_similar_to_reference(
    hint: str, reference: str, threshold: float, student_code: str
) -> bool:
    # Whole-text similarity is useless here: the hint is prose and the reference is code,
    # so the ratio is always low. Compare line by line to catch a quoted line. A line quoted
    # inside a sentence has a low ratio too, so containment is checked separately.
    hint_lines = _comparable_lines(hint)
    reference_lines = [
        line
        for line in _comparable_lines(reference)
        if not _is_a_students_line(line, student_code)
    ]
    return any(
        reference_line in hint_line
        or SequenceMatcher(None, hint_line, reference_line).ratio() >= threshold
        for hint_line in hint_lines
        for reference_line in reference_lines
    )


def _is_a_students_line(line: str, student_code: str) -> bool:
    """The same whitespace rule as FR-61's fragments, over a whole line."""
    return any(
        _own_code_pattern(line, student_line.strip()).fullmatch(student_line.strip())
        for student_line in student_code.splitlines()
        if student_line.strip()
    )


def _comparable_lines(text: str) -> list[str]:
    stripped = (line.strip() for line in text.splitlines())
    return [line for line in stripped if len(line) >= _MIN_SIMILARITY_LINE_LENGTH]
