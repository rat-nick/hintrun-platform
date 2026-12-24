; T-3, native: forks with the system call until the kernel refuses, then prints how
; many children it got. Each child sleeps 30 s, so none frees its slot by itself.
%include "io.inc"

section .data
    pause_time dd 30, 0

section .text
global CMAIN
CMAIN:
    xor esi, esi            ; children made
fork_again:
    mov eax, 2              ; fork()
    int 0x80
    test eax, eax
    js out_of_processes
    jz child
    inc esi
    jmp fork_again
child:
    mov eax, 162            ; nanosleep(30 s)
    mov ebx, pause_time
    xor ecx, ecx
    int 0x80
    mov eax, 1              ; exit(0)
    xor ebx, ebx
    int 0x80
out_of_processes:
    PRINT_DEC 4, esi
    NEWLINE
    xor eax, eax
    ret
