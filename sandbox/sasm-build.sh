#!/bin/sh
# The build command of the nasm profile (config.toml): assemble and link a student's
# program the way SASM v3.16.0 does on Linux in its default x86 mode (FR-55):
#   nasm -f elf32 program.asm -o program.o        (SASM: NASM::getAssemblerOptions)
#   gcc program.o macro.o -g -o program -m32 -Wl,--no-warn-execstack -no-pie
#                                                 (SASM: GccBasedAssembler::getLinkerOptions,
#                                                  -no-pie because gcc here builds PIE by default)
# Two additions that do not change what the program does: `-g -F dwarf`, so the linker
# can name the student's line in its messages, and `-i` for io.inc, which SASM finds by
# running nasm in its include directory.
#
# Usage: build <source.asm> <program>. Runs without a shell from the runner; the
# arguments are paths the runner makes, never the student's text.
set -eu
asm_file="$1"
program="$2"
nasm -f elf32 -g -F dwarf -i /opt/sasm/include/ -o "$program.o" "$asm_file"
gcc "$program.o" /opt/sasm/macro.o -g -o "$program" -m32 -Wl,--no-warn-execstack -no-pie
rm -f "$program.o"
