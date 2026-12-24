/* The memory baseline of the c profile (D49, D56): an idle program built like a
 * student's (sandbox/gcc-build.sh, libc). Prints one line once started, then waits
 * until its input is closed. Its peak is subtracted from every case. */
#include <stdio.h>

int main(void) {
    puts("ready");
    fflush(stdout);
    while (getchar() != EOF) {
    }
    return 0;
}
