#!/bin/sh
# The build command of the c and cpp profiles (config.toml, FR-83): compile and link a
# student's program written in Code::Blocks (MinGW gcc 8 on Windows) with this image's
# gcc 14, so that the same program builds here.
#
#   c    gcc -std=gnu17 -fpermissive -Werror=main -O2 -pipe ... -lm
#   c++  g++ -std=gnu++17                           -O2 -pipe ... -lm
#
# -O2 as on olympiad judges; -lm for <math.h>, which MinGW links by itself. C gets
# -fpermissive: gcc 14 refuses a call without its header (implicit declaration),
# implicit int and a few pointer mix-ups, all of which MinGW gcc 8 only warns about.
# -Werror=main: `void main()` builds in C (MinGW, too), but the program then exits with
# whatever printf last returned, so every test would be an `error` for a reason the
# student cannot see; as a build error it names the line. (C++ already refuses it.)
# Warnings: a program that builds shows nothing (the messages are dropped below), and a
# failed build shows only its errors. Not -w: it would also silence -Werror=main.
# -fno-show-column: an error names the line, which the results page shows as "red N".
# -fmax-errors: a garbled file stops early instead of filling the build directory with
# messages nobody reads. -funreachable-traps: a C++ function that should return a value
# and falls off its end stops there (SIGILL, as gcc 14 does at -O0), where -O2 would run
# on into whatever code follows (garbage output, endless loops). MinGW gcc 8 at
# Code::Blocks' default -O0 returns garbage instead; uninitialised variables can still
# behave differently.
# LANG=C and no colour codes, so the messages are stable English text the host cleans
# (tracebacks.py). No -g: it adds about 10% to the compiler's peak memory (ticket 068),
# and a linker error names the function without it.
#
# A failed build prints only the head of its messages, without the include chains
# ("In file included from ...") and the notes about the library's own code (a C++
# template error lists every candidate in the headers): the first error is the one that
# matters, and the runner keeps only the last 2 KB of stderr (runner.STDERR_TAIL_BYTES).
#
# Usage: build <c|c++> <source> <program>. Runs without a shell from the runner; the
# arguments are the profile's word and paths the runner makes, never the student's text.
set -eu
language="$1"
source_file="$2"
program="$3"

# At most this much of the messages, whole lines only, each cut at MAX_LINE characters.
MAX_BYTES=1600
MAX_LINE=240
# Notes kept after each error: the first candidates or a "declared here".
MAX_NOTES=2

export LANG=C LC_ALL=C
common="-O2 -funreachable-traps -pipe -fno-show-column -fdiagnostics-color=never -fmax-errors=20"
case "$language" in
    c) compiler="gcc -std=gnu17 -fpermissive -Werror=main" ;;
    c++) compiler="g++ -std=gnu++17" ;;
    *)
        echo "build: unknown language $language" >&2
        exit 2
        ;;
esac

messages="$program.messages"
status=0
# shellcheck disable=SC2086 # the flag lists above are meant to split into words
$compiler $common -o "$program" "$source_file" -lm 2>"$messages" || status=$?
# The kernel killed the compiler for memory (the container's limit; the runner, being
# smaller, survives): say so in hintrun's own words, the line
# tracebacks.build_stopped_message("memory") gives, not gcc's English.
if [ "$status" -ne 0 ] && grep -q "^[a-z+]*: fatal error: Killed signal terminated program" "$messages"; then
    echo "Prevođenje programa je potrošilo previše memorije, pa je prekinuto." >&2
elif [ "$status" -ne 0 ]; then
    awk -v max_bytes="$MAX_BYTES" -v max_line="$MAX_LINE" -v max_notes="$MAX_NOTES" '
        # An include chain: where a header was included from, never the mistake.
        /^In file included from / || /^ +from / { next }
        # The quoted source lines under a message ("  116 |   ...", "      |   ^~~")
        # go with it: dropped when it was.
        # The fix-it lines of gcc ("  +++ |+#include <cstring>") go the same way.
        /^ +([0-9]+|\+\+\+)? *\|/ { if (!skipping) print_line($0); next }
        # A warning, and the notes and quoted lines under it: only errors are shown.
        / warning: / { skipping = 1; in_warning = 1; next }
        /^cc1(plus)?: some warnings being treated as errors$/ { next }
        # Inside the library headers only an error itself is kept, not the
        # templates it went through ("In instantiation of", "required from") or the
        # candidates it tried: "required from here" names the line in the program.
        /^\/usr\/(include|lib\/gcc)\// && !/ error: / { skipping = 1; next }
        # A few notes per error ("declared here", the first candidates), not all.
        / note: / && in_warning { skipping = 1; next }
        / note: / { notes++; skipping = notes > max_notes; if (skipping) next }
        / error: / { notes = 0; in_warning = 0 }
        { skipping = 0; print_line($0) }
        # Cut at a byte count (LC_ALL=C), but never inside a UTF-8 character (a quoted
        # line with č or š): drop trailing continuation bytes and their lead byte.
        function utf8_head(line, n,    last) {
            line = substr(line, 1, n)
            while (length(line) > 0) {
                last = substr(line, length(line), 1)
                if (last < "\200") break
                line = substr(line, 1, length(line) - 1)
                if (last >= "\300") break
            }
            return line
        }
        function print_line(line) {
            if (length(line) > max_line) line = utf8_head(line, max_line) " ..."
            if (used + length(line) + 1 > max_bytes) { cut = 1; exit }
            print line
            used += length(line) + 1
        }
        END { if (cut) print "[... ostatak poruke je izostavljen ...]" }
    ' "$messages" >&2
fi
rm -f "$messages"
exit "$status"
