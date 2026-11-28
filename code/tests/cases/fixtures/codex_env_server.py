"""Offline Codex stand-in: an authenticated loopback WebSocket, no model calls."""
import base64
import hashlib
import socket
import sys

digest = sys.argv[sys.argv.index("--ws-token-sha256") + 1]
if sys.argv[sys.argv.index("--listen") + 1] != "ws://127.0.0.1:0":
    raise SystemExit("unexpected listen address")
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    print("  listening on: ws://127.0.0.1:%s" % listener.getsockname()[1], file=sys.stderr, flush=True)
    while True:
        connection, _ = listener.accept()
        with connection:
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                raw += chunk
            fields = {key.lower(): value for key, value in
                      (line.split(": ", 1) for line in raw.decode().split("\r\n") if ": " in line)}
            token = fields.get("authorization", "").removeprefix("Bearer ")
            if hashlib.sha256(token.encode()).hexdigest() != digest:
                connection.sendall(b"HTTP/1.1 401 Unauthorized\r\n\r\n")
                continue
            key = fields["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            accept = base64.b64encode(hashlib.sha1(key.encode()).digest())
            connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                               b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            connection.recv(4096)
