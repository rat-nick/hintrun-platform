; The memory baseline of the nasm profile (D49, runner-design.md): an idle program
; built like a student's (io.inc, macro.o, libc). Prints one line once started, then
; waits until its input is closed. Its peak is subtracted from every case.
%include "io.inc"

section .data
    ready db "ready", 0

section .text
global CMAIN
CMAIN:
    PRINT_STRING ready
    NEWLINE
    sub esp, 16
wait_for_eof:
    mov eax, 3          ; read(0, esp, 16)
    xor ebx, ebx
    mov ecx, esp
    mov edx, 16
    int 0x80
    cmp eax, 0
    jg wait_for_eof
    add esp, 16
    xor eax, eax
    ret
