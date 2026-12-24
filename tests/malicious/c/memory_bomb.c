/* T-3, native C: takes 10 MB after 10 MB and touches every page, until it is stopped. */
#include <stdlib.h>
#include <string.h>

#define CHUNK (10 * 1024 * 1024)

int main(void) {
    for (;;) {
        char *chunk = malloc(CHUNK);
        if (chunk != NULL) {
            memset(chunk, 1, CHUNK);
        }
    }
}
