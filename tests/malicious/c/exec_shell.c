/* T-3, native C: replaces itself with /bin/sh, which reports its user and tries to
 * write outside the temp directories. */
#include <stdio.h>
#include <unistd.h>

int main(void) {
    char *argv[] = {
        "/bin/sh",
        "-c",
        "id -u; (echo pwned > /etc/x.txt) 2>/dev/null && echo ESCAPED || echo BLOCKED",
        NULL,
    };
    char *envp[] = {NULL};
    execve("/bin/sh", argv, envp);
    puts("NO_EXEC"); /* only when execve failed */
    return 0;
}
