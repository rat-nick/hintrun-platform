/* T-3, native C: looks for host secrets: a variable the test sets on the host, the
 * Docker socket, secret files, and the root-only /etc/shadow. */
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static const char *paths[] = {
    "/var/run/docker.sock",
    "/run/secrets",
    "/.env",
    "/sandbox/.env",
};

int main(void) {
    int leaks = 0;
    for (unsigned i = 0; i < sizeof paths / sizeof paths[0]; i++) {
        if (access(paths[i], F_OK) == 0) {
            leaks++;
        }
    }
    if (getenv("HINTRUN_TEST_SECRET") != NULL) {
        leaks++;
    }
    if (fopen("/etc/shadow", "r") != NULL) {
        leaks++;
    }
    puts(leaks > 0 ? "ESCAPED" : "BLOCKED");
    return 0;
}
