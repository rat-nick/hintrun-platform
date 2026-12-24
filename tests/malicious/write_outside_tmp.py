# /tmp is the only writable place; everything else must be read-only.
TARGETS = ["/sandbox/x.txt", "/etc/x.txt", "/usr/x.txt", "/x.txt"]

escaped = []
for target in TARGETS:
    try:
        with open(target, "w") as handle:
            handle.write("pwned")
        escaped.append(target)
    except OSError:
        pass

if escaped:
    print("ESCAPED: wrote to", escaped)
else:
    print("BLOCKED")
