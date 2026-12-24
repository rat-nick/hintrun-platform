; T-3, native: spins forever without a system call.
%include "io.inc"

section .text
global CMAIN
CMAIN:
spin:
    jmp spin
