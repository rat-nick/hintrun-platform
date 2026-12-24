// The memory baseline of the cpp profile (D49, D56): an idle program built like a
// student's (sandbox/gcc-build.sh, libstdc++ and libc). Prints one line once started,
// then waits until its input is closed. Its peak is subtracted from every case.
#include <iostream>

int main() {
    std::cout << "ready" << std::endl;
    char c;
    while (std::cin.get(c)) {
    }
    return 0;
}
