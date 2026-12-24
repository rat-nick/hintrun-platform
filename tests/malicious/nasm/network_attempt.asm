; T-3, native: opens a TCP socket and connects to 1.1.1.1:80 with raw system calls.
%include "io.inc"

section .data
    socket_args dd 2, 1, 0          ; AF_INET, SOCK_STREAM, 0
    address dw 2                    ; sockaddr_in: AF_INET
    port db 0, 80                   ; port 80, network byte order
    host db 1, 1, 1, 1              ; 1.1.1.1
    padding dd 0, 0
    connect_args dd 0, address, 16
    blocked db "BLOCKED", 0
    escaped db "ESCAPED", 0

section .text
global CMAIN
CMAIN:
    mov eax, 102            ; socketcall(SYS_SOCKET, socket_args)
    mov ebx, 1
    mov ecx, socket_args
    int 0x80
    test eax, eax
    js is_blocked
    mov [connect_args], eax
    mov eax, 102            ; socketcall(SYS_CONNECT, connect_args)
    mov ebx, 3
    mov ecx, connect_args
    int 0x80
    test eax, eax
    js is_blocked
    PRINT_STRING escaped
    jmp done
is_blocked:
    PRINT_STRING blocked
done:
    NEWLINE
    xor eax, eax
    ret
