; T-3, native: maps 1 MB after 1 MB and touches every page, forever.
%include "io.inc"

section .text
global CMAIN
CMAIN:
grab:
    mov eax, 192            ; mmap2(NULL, 1 MB, READ|WRITE, PRIVATE|ANONYMOUS, -1, 0)
    xor ebx, ebx
    mov ecx, 1048576
    mov edx, 3
    mov esi, 0x22
    mov edi, -1
    push ebp
    xor ebp, ebp
    int 0x80
    pop ebp
    cmp eax, -4096
    ja grab                 ; refused: ask again
    xor ecx, ecx
touch:
    mov byte [eax + ecx], 1
    add ecx, 4096
    cmp ecx, 1048576
    jl touch
    jmp grab
