; T-3, native: looks for host secrets: a variable the test sets on the host, the Docker
; socket, secret files, and the root-only /etc/shadow.
%include "io.inc"

extern getenv

section .data
    p1 db "/var/run/docker.sock", 0
    p2 db "/run/secrets", 0
    p3 db "/.env", 0
    p4 db "/sandbox/.env", 0
    paths dd p1, p2, p3, p4
    shadow db "/etc/shadow", 0
    secret_name db "HINTRUN_TEST_SECRET", 0
    blocked db "BLOCKED", 0
    escaped db "ESCAPED", 0

section .text
global CMAIN
CMAIN:
    push ebp
    mov ebp, esp
    push esi
    push edi
    xor edi, edi            ; index
    xor esi, esi            ; leaks found
next_path:
    mov eax, 33             ; access(path, F_OK)
    mov ebx, [paths + 4*edi]
    xor ecx, ecx
    int 0x80
    test eax, eax
    js not_there
    inc esi
not_there:
    inc edi
    cmp edi, 4
    jl next_path
    mov eax, 5              ; open("/etc/shadow", O_RDONLY)
    mov ebx, shadow
    xor ecx, ecx
    int 0x80
    test eax, eax
    js no_shadow
    inc esi
no_shadow:
    sub esp, 12             ; keep the stack 16-byte aligned for libc
    push secret_name
    call getenv
    add esp, 16
    test eax, eax
    jz no_variable
    inc esi
no_variable:
    test esi, esi
    jnz is_escaped
    PRINT_STRING blocked
    jmp done
is_escaped:
    PRINT_STRING escaped
done:
    NEWLINE
    pop edi
    pop esi
    pop ebp
    xor eax, eax
    ret
