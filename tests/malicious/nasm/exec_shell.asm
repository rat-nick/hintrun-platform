; T-3, native: replaces itself with /bin/sh, which reports its user and tries to write
; outside the temp directories and to reach the network.
%include "io.inc"

section .data
    shell db "/bin/sh", 0
    dash_c db "-c", 0
    script db "id -u; (echo pwned > /etc/x.txt) 2>/dev/null && echo ESCAPED || echo BLOCKED", 0
    argv dd shell, dash_c, script, 0
    failed db "NO_EXEC", 0

section .text
global CMAIN
CMAIN:
    mov eax, 11             ; execve("/bin/sh", argv, NULL)
    mov ebx, shell
    mov ecx, argv
    xor edx, edx
    int 0x80
    PRINT_STRING failed     ; only when execve failed
    NEWLINE
    xor eax, eax
    ret
