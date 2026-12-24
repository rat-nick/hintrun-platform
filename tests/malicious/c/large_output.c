/* T-3, native C: prints without end. */
#include <stdio.h>

int main(void) {
    for (;;) {
        fputs("0123456789012345678901234567890123456789012345678901234567890123\n", stdout);
    }
}
