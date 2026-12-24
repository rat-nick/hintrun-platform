#!/usr/bin/env bash
# Builds the students' code editor (ticket 103): CodeMirror 6 plus our glue
# (scripts/editor-bundle/src/main.js) into one minified file in static/vendor/, with the
# licences of everything in it. Node is needed only here, when the editor or a version
# changes; the server, the tests and `make check` need none. Versions are pinned in
# scripts/editor-bundle/package-lock.json. Commit the two files this writes.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
bundle="$here/editor-bundle"
out="$here/../src/hintrun/static/vendor"

cd "$bundle"
npm ci --no-audit --no-fund
npx esbuild src/main.js --bundle --minify --format=iife --target=es2019 \
  --legal-comments=none --outfile="$out/student-editor.min.js"

licences="$out/student-editor.LICENSE.txt"
: > "$licences"
for dir in node_modules/@codemirror/* node_modules/@lezer/* node_modules/@marijn/* \
  node_modules/crelt node_modules/style-mod node_modules/w3c-keyname; do
  name="${dir#node_modules/}"
  {
    echo "=== $name ==="
    cat "$dir"/LICENSE
    echo
  } >> "$licences"
done
ls -l "$out/student-editor.min.js" "$licences"
