"""Reading and writing the settings stored on a GEM.

The layout of the ^^^RQSALL response follows Brultech's command reference and
the parser in jkeljo's greeneye-monitor library (MIT),
https://github.com/jkeljo/greeneye-monitor.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from typing import Any

from siobrultech_protocols.gem.api import call_api
from siobrultech_protocols.gem.packets import PacketFormatType
from siobrultech_protocols.gem.protocol import ApiCall, BidirectionalProtocol

_PREFIX = "ALL\r\n"
# Characters needed before every field below has arrived.
_MIN_LENGTH = 1542
_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class GemSettings:
    """The settings this integration understands."""

    packet_format: PacketFormatType | None
    packet_send_interval: int
    num_channels: int
    temperature_unit: str  # "C" or "F"
    pt_type: int
    pt_range: int
    net_metering: tuple[bool, ...]
    polarity_reversed: tuple[bool, ...]
    ct_types: tuple[int, ...]
    ct_ranges: tuple[int, ...]

    def as_dict(self) -> dict[str, Any]:
        """For diagnostics."""
        return asdict(self)


def parse_settings(response: str) -> GemSettings | None:
    """Parse a ^^^RQSALL response. Returns None until it is complete."""
    if len(response) < _MIN_LENGTH:
        return None
    if not response.startswith(_PREFIX):
        raise ValueError("Unexpected settings response")
    data = bytes.fromhex(response[len(_PREFIX) :].strip().replace(",", ""))

    options = data[1:49]
    ct_ranges: list[int] = []
    for pair in data[97:121]:  # one nibble per channel
        ct_ranges.extend((pair & 0x0F, pair >> 4))
    try:
        packet_format: PacketFormatType | None = PacketFormatType(data[123])
    except ValueError:
        packet_format = None
    # 7 bytes of module timers and COM2 options, 48 of packet options,
    # counter and temperature setup (68), then hardware and channel count.
    num_channels = data[251]
    # Reserved and system (56), HTTP selections (8), packet options (2),
    # net metering (1), chunk size (2), pulse counters (1), then flags.
    flags = data[322]
    return GemSettings(
        packet_format=packet_format,
        packet_send_interval=data[124],
        num_channels=num_channels,
        temperature_unit="F" if flags & 0x10 else "C",
        pt_type=data[121],
        pt_range=data[122],
        net_metering=tuple(not option & 0x40 for option in options),
        polarity_reversed=tuple(bool(option & 0x80) for option in options),
        ct_types=tuple(data[49:97]),
        ct_ranges=tuple(ct_ranges),
    )


def _write[T](formatter: Any) -> ApiCall[T, None]:
    """A command the GEM does not answer."""
    return ApiCall(
        gem_formatter=formatter,
        gem_parser=None,
        ecm_formatter=None,
        ecm_parser=None,
    )


_READ: ApiCall[None, GemSettings] = ApiCall(
    gem_formatter=lambda _: "^^^RQSALL",
    gem_parser=parse_settings,
    ecm_formatter=None,
    ecm_parser=None,
)
SET_CT_TYPE: ApiCall[tuple[int, int], None] = _write(
    lambda args: f"^^^C{args[0]:02}TYP{args[1]}"
)
SET_CT_RANGE: ApiCall[tuple[int, int], None] = _write(
    lambda args: f"^^^C{args[0]:02}RNG{args[1]}"
)
SET_TEMPERATURE_UNIT: ApiCall[str, None] = _write(lambda unit: f"^^^TMPDG{unit}")


async def read_settings(protocol: BidirectionalProtocol, serial: int) -> GemSettings:
    """Ask the GEM for its settings."""
    async with call_api(_READ, protocol, serial) as send:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            return await send(None)


async def write_setting[T](
    protocol: BidirectionalProtocol, serial: int, command: ApiCall[T, None], arg: T
) -> None:
    """Send one setting. Read the settings again to see whether it took."""
    async with call_api(command, protocol, serial) as send:
        await send(arg)
