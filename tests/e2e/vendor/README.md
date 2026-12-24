# Vendored test tooling

`axe.min.js`: axe-core 4.10.2 (https://github.com/dequelabs/axe-core), downloaded from
https://unpkg.com/axe-core@4.10.2/axe.min.js. Licence: MPL-2.0 (the file's header carries it).
Used only by `tests/e2e/test_page_audit.py`, injected into the page by the test. The app never
serves it and nothing under `src/` refers to it.

To update: download the new pinned version over the file and change the version here.
