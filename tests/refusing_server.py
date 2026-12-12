"""A TCP server that refuses every PostgreSQL connection the way a real
server does while it starts up or when it has no slot free.

It speaks just enough of the protocol: it declines SSL and GSS
encryption, reads the startup message and answers with a FATAL
ErrorResponse carrying the SQLSTATE and the server's own wording. The
driver then raises exactly what it raises against such a server: an
OperationalError whose SQLSTATE is not set.
"""
from __future__ import annotations

import socket
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager

SSL_REQUEST = 80877103
GSS_REQUEST = 80877104

STARTING_UP = ("57P03", "the database system is starting up")
TOO_MANY_CLIENTS = ("53300", "sorry, too many clients already")


def _error_response(code: str, message: str) -> bytes:
    fields = b"".join(
        tag + value.encode() + b"\0"
        for tag, value in ((b"S", "FATAL"), (b"V", "FATAL"), (b"C", code), (b"M", message))
    ) + b"\0"
    return b"E" + struct.pack("!I", len(fields) + 4) + fields


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        if not chunk:
            raise ConnectionError("client went away")
        data += chunk
    return data


def _serve_one(conn: socket.socket, refusal: tuple[str, str]) -> None:
    with conn:
        try:
            while True:
                length = struct.unpack("!I", _recv_exact(conn, 4))[0]
                body = _recv_exact(conn, length - 4)
                if len(body) >= 4 and struct.unpack("!I", body[:4])[0] in (
                    SSL_REQUEST, GSS_REQUEST,
                ):
                    conn.sendall(b"N")
                    continue
                conn.sendall(_error_response(*refusal))
                return
        except (ConnectionError, OSError):
            return


@contextmanager
def refusing_server(refusal: tuple[str, str]) -> Iterator[int]:
    """Listen on a free local port and refuse every connection with
    ``refusal`` (SQLSTATE, message). Yields the port."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(0.2)
    port = listener.getsockname()[1]
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            _serve_one(conn, refusal)

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        stop.set()
        thread.join(timeout=2)
        listener.close()
