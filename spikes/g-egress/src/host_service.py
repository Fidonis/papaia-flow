"""Service on the Docker host (host network namespace), port 56610 on all interfaces."""

import socket

s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 56610))  # noqa: S104 - deliberate: the probe target
s.listen()
while True:
    conn, _ = s.accept()
    conn.sendall(b"docker-host-service\n")
    conn.close()
