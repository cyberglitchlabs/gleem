"""Read-only questions for the Hi-Flying module that puts a WiFi/Ethernet GEM online.

Modules from this maker take AT commands over UDP. Only queries are sent here; nothing on
the module is changed.
"""

from __future__ import annotations

import asyncio

_PORT = 48899
_HELLO = b"HF-A11ASSISTHREAD"
_TIMEOUT_SECONDS = 2


class _Replies(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.queue.put_nowait(data)


async def query_module(host: str, port: int = _PORT) -> dict[str, str | None] | None:
    """Return the module's version and WiFi access point security.

    Returns None if nothing answers. The WiFi password is part of the module's reply and
    is dropped here.
    """
    try:
        transport, replies = await asyncio.get_running_loop().create_datagram_endpoint(
            _Replies, remote_addr=(host, port)
        )
    except OSError:
        return None

    async def ask(message: bytes) -> str | None:
        transport.sendto(message)
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                return (await replies.queue.get()).decode("ascii", "replace").strip()
        except TimeoutError:
            return None

    async def value(command: str) -> str | None:
        reply = await ask(f"AT+{command}\r".encode())
        if reply is None or not reply.startswith("+ok="):
            return None
        return reply.removeprefix("+ok=")

    try:
        if await ask(_HELLO) is None:
            return None
        transport.sendto(b"+ok")
        version = await value("VER")
        security = await value("WAKEY")  # auth,encryption,password
        transport.sendto(b"AT+Q\r")
    finally:
        transport.close()
    return {
        "version": version,
        "access_point_security": ",".join(security.split(",")[:2])
        if security
        else None,
    }
