%include "io.inc"

section .text
global CMAIN
CMAIN:
    mov ebp, esp; for correct debugging
    GET_DEC 4, ecx          ; n
    xor ebx, ebx            ; the sum
read_next:
    cmp ecx, 0
    jle done
    GET_DEC 4, eax
    add ebx, eax
    dec ecx
    jmp read_next
done:
    PRINT_DEC 4, ebx
    NEWLINE
    xor eax, eax
    ret
