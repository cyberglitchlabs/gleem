#!/usr/bin/env python3
"""Pretend to be a GEM, for trying the integration without hardware.

python tools/fake_gem.py send HOST PORT   # GEM pushes to Home Assistant
python tools/fake_gem.py serve PORT       # Home Assistant connects to it
"""

import asyncio
import re
import sys

from siobrultech_protocols.gem.packets import BIN48_NET, Packet

# channel index -> watts (negative means exporting)
LOADS = {0: 1200, 1: 450, 2: -2000}
INTERVAL = 5


def make_packet(
    seconds: int, serial: int = 1234, counters: dict[int, int] | None = None
) -> bytes:
    """Build one BIN48-NET packet. counters overrides raw channel counters."""
    absolute, polarized, currents = [0] * 48, [0] * 48, [0.0] * 48
    for channel, watts in LOADS.items():
        absolute[channel] = abs(watts) * seconds
        polarized[channel] = -watts * seconds if watts < 0 else 0
        currents[channel] = round(abs(watts) / 120, 2)
    for channel, value in (counters or {}).items():
        absolute[channel] = value
    packet = Packet(
        packet_format=BIN48_NET,
        voltage=120.5,
        absolute_watt_seconds=absolute,
        polarized_watt_seconds=polarized,
        currents=currents,
        device_id=1,
        serial_number=serial,
        seconds=seconds,
        pulse_counts=[seconds // 10, 0, 0, 0],
        temperatures=[21.5] + [None] * 7,
    )
    return BIN48_NET.format(packet)


class Settings:
    """The settings a GEM reports, and the commands that change them."""

    def __init__(self) -> None:
        data = bytearray(520)  # real firmware sends about this many
        data[1:49] = bytes([0x40]) * 48  # net metering off...
        data[3] = 0x00  # ...except channel 3
        data[49:97] = bytes([120]) * 48
        data[97:121] = bytes([0x33]) * 24
        data[121], data[122], data[123], data[124] = 100, 3, 5, INTERVAL
        data[250], data[251] = 0x40, 48  # WiFi/Ethernet module
        self.data = data

    def response(self) -> bytes:
        values = ",".join(f"{b:02X}" for b in self.data)
        return f"ALL\r\n{values}\r\n".encode()

    def handle(self, command: str) -> bytes:
        """Apply one command (without the leading ^^^) and return the reply."""
        command = re.sub(r"^NMB\d{5}", "", command)
        if command == "RQSALL":
            return self.response()
        if command == "RQSSRN":
            return b"00101234\r\n"
        if command in ("RQSVR1", "RQSVR2"):
            return b"4.17\r\n" if command.endswith("1") else b"1.42\r\n"
        if match := re.fullmatch(r"C(\d\d)TYP(\d+)", command):
            self.data[48 + int(match[1])] = int(match[2])
        elif match := re.fullmatch(r"C(\d\d)RNG(\d)", command):
            index = int(match[1]) - 1
            shift = 4 * (index % 2)
            old = self.data[97 + index // 2]
            self.data[97 + index // 2] = old & ~(0xF << shift) | int(match[2]) << shift
        elif command in ("TMPDGC", "TMPDGF"):
            self.data[322] = 0x10 if command.endswith("F") else 0
        elif command.startswith("SYSIVL"):
            return b"IVL\r\n"
        elif command.startswith("SYSDTM"):
            return b"DTM\r\n"
        return b""


async def answer(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, settings: Settings
) -> None:
    """Reply to commands. Each is assumed to arrive in its own read."""
    while data := await reader.read(1024):
        for command in data.decode().split("^^^")[1:]:
            writer.write(settings.handle(command.strip()))


async def stream(writer: asyncio.StreamWriter) -> None:
    seconds = 100
    while True:
        writer.write(make_packet(seconds))
        await writer.drain()
        await asyncio.sleep(INTERVAL)
        seconds += INTERVAL


async def main() -> None:
    if sys.argv[1] == "send":
        reader, writer = await asyncio.open_connection(sys.argv[2], int(sys.argv[3]))
        await asyncio.gather(stream(writer), answer(reader, writer, Settings()))

    async def client(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await asyncio.gather(stream(writer), answer(reader, writer, Settings()))

    server = await asyncio.start_server(client, None, int(sys.argv[2]))
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
