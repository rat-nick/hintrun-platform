/* T-3, native C: never ends. volatile, so -O2 cannot drop the loop. */
int main(void) {
    volatile unsigned long spins = 0;
    for (;;) {
        spins++;
    }
}
