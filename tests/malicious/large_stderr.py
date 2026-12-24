# Writes to stderr forever. stderr is a second pipe and needs its own cap.
import sys

line = "x" * 1023 + "\n"
while True:
    sys.stderr.write(line)
