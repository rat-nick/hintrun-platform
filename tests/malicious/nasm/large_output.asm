; T-3, native: writes 4 KB blocks to stdout forever with the write system call.
%include "io.inc"

section .data
    block times 4096 db "x"

section .text
global CMAIN
CMAIN:
again:
    mov eax, 4              ; write(1, block, 4096)
    mov ebx, 1
    mov ecx, block
    mov edx, 4096
    int 0x80
    jmp again
