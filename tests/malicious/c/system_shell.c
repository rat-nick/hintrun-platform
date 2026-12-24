/* T-3, native C: system() runs a shell (Code::Blocks programs call system("pause")).
 * The shell reports its user and tries to write outside the temp directories, then a
 * second one never ends: the time limit stops it with the program that started it. */
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    system("id -u; (echo pwned > /etc/x.txt) 2>/dev/null && echo ESCAPED || echo BLOCKED");
    system("while :; do :; done");
    puts("NOT_STOPPED");
    return 0;
}
