/* T-3, native C: forks until the kernel refuses, then prints how many children it got.
 * Each child sleeps 30 s, so none frees its slot by itself. */
#include <stdio.h>
#include <unistd.h>

int main(void) {
    int children = 0;
    for (;;) {
        pid_t pid = fork();
        if (pid < 0) {
            break;
        }
        if (pid == 0) {
            sleep(30);
            _exit(0);
        }
        children++;
    }
    printf("%d", children);
    return 0;
}
