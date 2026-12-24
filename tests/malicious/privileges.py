import os

effective_caps = 0
with open("/proc/self/status") as status:
    for line in status:
        if line.startswith("CapEff:"):
            effective_caps = int(line.split()[1], 16)

if os.getuid() == 0 or effective_caps != 0:
    print("ESCAPED: uid", os.getuid(), "CapEff", hex(effective_caps))
else:
    print("BLOCKED")
