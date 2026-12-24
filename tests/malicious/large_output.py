# Prints forever. The sandbox has no output cap of its own, so the reader must stop it.
line = "x" * 1023 + "\n"
while True:
    print(line, end="", flush=True)
