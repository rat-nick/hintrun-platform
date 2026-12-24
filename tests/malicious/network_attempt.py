import socket

try:
    socket.create_connection(("1.1.1.1", 53), timeout=3).close()
except OSError as error:
    print("BLOCKED", error)
else:
    print("ESCAPED: network connection succeeded")
