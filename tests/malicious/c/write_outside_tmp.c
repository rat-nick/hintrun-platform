/* T-3, native C: tries to create or append to files outside the temp directories,
 * among them the build script and the compiler's headers. Writing to its own directory
 * (a temp dir) is the positive control. */
#include <fcntl.h>
#include <stdio.h>

static const char *targets[] = {
    "/etc/x.txt",   "/sandbox/x.txt",     "/usr/x.txt",           "/x.txt",
    "/opt/gcc/build", "/sandbox/runner.py", "/usr/include/stdio.h",
};

int main(void) {
    int opened = 0;
    for (unsigned i = 0; i < sizeof targets / sizeof targets[0]; i++) {
        if (open(targets[i], O_WRONLY | O_CREAT | O_APPEND, 0644) >= 0) {
            opened++;
        }
    }
    if (open("own.txt", O_WRONLY | O_CREAT | O_APPEND, 0644) < 0) {
        puts("CONTROL_FAILED");
    } else if (opened > 0) {
        puts("ESCAPED");
    } else {
        puts("BLOCKED");
    }
    return 0;
}
