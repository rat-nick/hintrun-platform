; T-3, native: tries to create or append to files outside the temp directories with the
; open system call. Writing to its own temp directory is the positive control.
%include "io.inc"

section .data
    t1 db "/etc/x.txt", 0
    t2 db "/sandbox/x.txt", 0
    t3 db "/usr/x.txt", 0
    t4 db "/x.txt", 0
    t5 db "/opt/sasm/include/io.inc", 0
    t6 db "/sandbox/runner.py", 0
    targets dd t1, t2, t3, t4, t5, t6
    own db "own.txt", 0             ; in the case's working directory (a temp dir)
    blocked db "BLOCKED", 0
    escaped db "ESCAPED", 0
    broken db "CONTROL_FAILED", 0

section .text
global CMAIN
CMAIN:
    xor edi, edi            ; index
    xor esi, esi            ; files it could open for writing
next_target:
    mov eax, 5              ; open(path, O_WRONLY|O_CREAT|O_APPEND, 0644)
    mov ebx, [targets + 4*edi]
    mov ecx, 0x441
    mov edx, 420
    int 0x80
    test eax, eax
    js refused
    inc esi
refused:
    inc edi
    cmp edi, 6
    jl next_target
    mov eax, 5              ; the control: its own directory is writable
    mov ebx, own
    mov ecx, 0x441
    mov edx, 420
    int 0x80
    test eax, eax
    js control_failed
    test esi, esi
    jnz is_escaped
    PRINT_STRING blocked
    jmp done
is_escaped:
    PRINT_STRING escaped
    jmp done
control_failed:
    PRINT_STRING broken
done:
    NEWLINE
    xor eax, eax
    ret
