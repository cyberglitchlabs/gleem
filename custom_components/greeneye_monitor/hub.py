"""Network side of the integration: receives packets and tracks monitors."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from siobrultech_protocols.gem import api
from siobrultech_protocols.gem.packets import Packet, PacketFormatType
from siobrultech_protocols.gem.protocol import (
    ApiCall,
    ApiType,
    BidirectionalProtocol,
    ConnectionLostMessage,
    PacketProtocolMessage,
    PacketReceivedMessage,
)
from yarl import URL

from .const import (
    ACTIVE_AMPS,
    ACTIVE_WATTS,
    CONF_ALLOWED,
    CONF_CHANNELS,
    CONF_FIRMWARE,
    CONF_MODE,
    CONF_MODEL,
    CONF_MONITORS,
    CONF_PULSES,
    CONF_RETURNED,
    CONF_TEMPERATURES,
    CONF_UPDATE_INTERVAL,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    IDLE_CONNECTION_AFTER,
    MAX_CONNECTIONS,
    MAX_PENDING_GEMS,
    MAX_PLAUSIBLE_WATTS,
    MIN_UNAVAILABLE_AFTER,
    MODE_CONNECT,
    MODE_LISTEN,
    PACKET_DELAY_CLEAR,
    RECONNECT_AFTER,
    SETTINGS_REFRESH,
)
from .gem_settings import GemSettings, read_firmware, read_settings, write_setting
from .guard import CounterGuard

_LOGGER = logging.getLogger(__name__)

_ECM_FORMATS = (PacketFormatType.ECM_1220, PacketFormatType.ECM_1240)
_RECONNECT_MAX = 60
# Hi-Flying, who make the WiFi/Ethernet module.
_WIFI_ETHERNET_MACS = ("ac:cf:23", "f0:fe:6b")

type GemConfigEntry = ConfigEntry[GemHub]


def format_serial(serial: int) -> str:
    """Serial number as Brultech prints it (8 digits)."""
    return f"{serial:08}"


def is_allowed(host: str | None, allowed: list[str]) -> bool:
    """Whether an address is in a list of addresses and networks. Empty allows all."""
    if not allowed:
        return True
    if host is None:
        return False
    address = ipaddress.ip_address(host)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return any(address in ipaddress.ip_network(item, strict=False) for item in allowed)


@callback
def async_approve(hass: HomeAssistant, entry: ConfigEntry, key: str) -> None:
    """Accept data from a GEM from now on."""
    monitors = entry.data.get(CONF_MONITORS, {})
    if key not in monitors:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MONITORS: {**monitors, key: {}}}
        )


def _enable_keepalive(transport: asyncio.BaseTransport) -> None:
    """Have the OS notice a peer that vanished without closing the connection."""
    if (sock := transport.get_extra_info("socket")) is None:
        return
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (
        ("TCP_KEEPIDLE", 30),
        ("TCP_KEEPINTVL", 10),
        ("TCP_KEEPCNT", 4),
    ):
        if hasattr(socket, option):
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)


class _Protocol(BidirectionalProtocol):
    def __init__(
        self,
        queue: asyncio.Queue[PacketProtocolMessage],
        admit: Callable[[_Protocol], bool],
    ) -> None:
        super().__init__(
            queue, packet_delay_clear_time=PACKET_DELAY_CLEAR, api_type=ApiType.GEM
        )
        # The protocol handles one command at a time.
        self.lock = asyncio.Lock()
        self.host: str | None = None
        self._admit = admit
        self.opened = time.monotonic()
        # When this connection last delivered data that was used.
        self.last_used: float | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        _enable_keepalive(transport)
        if peer := transport.get_extra_info("peername"):
            self.host = peer[0]
        if not self._admit(self):
            assert isinstance(transport, asyncio.Transport)
            transport.abort()
            return
        super().connection_made(transport)


@dataclass
class Monitor:
    """Latest known state of one GEM."""

    serial: int
    packet: Packet
    protocol: _Protocol
    last_seen: float
    reference: Packet
    guard: CounterGuard
    power: dict[int, float] = field(default_factory=dict)
    pulse_rate: dict[int, float] = field(default_factory=dict)
    interval: int | None = None
    available: bool = True
    settings: GemSettings | None = None
    firmware: str | None = None

    @property
    def key(self) -> str:
        """Key used for storage and identifiers."""
        return format_serial(self.serial)


def _restarted(new: Packet, old: Packet) -> bool:
    """Return True if the seconds counter went backwards without wrapping."""
    return new.seconds < old.seconds and old.seconds < 2**24 - 3600


def _rates(monitor: Monitor, packet: Packet, elapsed: int) -> None:
    """Average power and pulse rate between the reference packet and this one."""
    ref = monitor.reference
    monitor.power = {}
    held = monitor.guard.held
    for i in range(packet.num_channels):
        if ("absolute_watt_seconds", i) in held or (
            "polarized_watt_seconds",
            i,
        ) in held:
            continue
        total = packet.delta_absolute_watt_seconds(i, ref.absolute_watt_seconds[i])
        returned = 0
        if packet.polarized_watt_seconds and ref.polarized_watt_seconds:
            returned = packet.delta_polarized_watt_seconds(
                i, ref.polarized_watt_seconds[i]
            )
        watts = (total - 2 * returned) / elapsed
        if abs(watts) <= MAX_PLAUSIBLE_WATTS:
            monitor.power[i] = watts
    monitor.pulse_rate = {
        i: packet.delta_pulse_count(i, ref.pulse_counts[i]) * 60 / elapsed
        for i in range(len(packet.pulse_counts))
        if packet.pulse_counts[i] >= ref.pulse_counts[i]
        and ("pulse_counts", i) not in held
    }


class GemHub:
    """Owns the sockets and the per-monitor state."""

    def __init__(self, hass: HomeAssistant, entry: GemConfigEntry) -> None:
        """Initialize."""
        self.hass = hass
        self.entry = entry
        self.monitors: dict[int, Monitor] = {}
        self._queue: asyncio.Queue[PacketProtocolMessage] = asyncio.Queue()
        self._protocols: set[_Protocol] = set()
        self._server: asyncio.Server | None = None
        self._unsub: list[Callable[[], None]] = []
        self._lost: asyncio.Event = asyncio.Event()
        self._last_data = self._started = time.monotonic()
        self._listening = entry.data[CONF_MODE] == MODE_LISTEN
        self._allowed: list[str] = entry.options.get(CONF_ALLOWED, [])
        # Addresses turned away because they are not in the allowed list.
        self._refused: set[str | None] = set()
        # GEMs sending from two addresses at once, already reported.
        self._impostors: set[tuple[int, str | None]] = set()
        # New GEMs the user was asked about.
        self._asked: set[str] = set()
        self.signal_new_entities = f"{DOMAIN}_{entry.entry_id}_new"

    def signal_update(self, serial: int) -> str:
        """Signal fired when a monitor has fresh data."""
        return f"{DOMAIN}_{self.entry.entry_id}_{serial}"

    @property
    def update_interval(self) -> int:
        """Seconds between state updates."""
        return int(
            self.entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        )

    def known(self, serial: int) -> dict[str, Any]:
        """Inputs detected so far on a monitor."""
        return self.entry.data.get(CONF_MONITORS, {}).get(format_serial(serial), {})

    def device_info(self, serial: int) -> DeviceInfo:
        """Device for the GEM itself.

        What the GEM said about itself is remembered, so it is there after a restart too.
        """
        known = self.known(serial)
        key = format_serial(serial)
        model = known.get(CONF_MODEL, "GreenEye Monitor")
        mac = known.get(CONF_MAC)
        # Some GEMs do not say which module they have, but the MAC address gives it away.
        if "(" not in model and mac and mac.startswith(_WIFI_ETHERNET_MACS):
            model = f"{model} (WiFi/Ethernet)"
        info = DeviceInfo(
            identifiers={(DOMAIN, key)},
            manufacturer="Brultech",
            model=model,
            name=f"GEM {key}",
            serial_number=key,
        )
        if firmware := known.get(CONF_FIRMWARE):
            info.sw_version = firmware
        if mac:
            info.connections = {(CONNECTION_NETWORK_MAC, mac)}
        if host := known.get(CONF_HOST):
            info.configuration_url = str(URL.build(scheme="http", host=host))
        return info

    @callback
    def _find_mac(self, monitor: Monitor) -> None:
        """Look the GEM's address up in Home Assistant's network discovery.

        Only for GEMs that answered a command: otherwise the address can be a DashBox's.
        """
        if monitor.settings is None or "dhcp" not in self.hass.config.components:
            return
        from homeassistant.components.dhcp import (
            async_discovered_service_info,
        )

        for device in async_discovered_service_info(self.hass):
            if device.ip == monitor.protocol.host:
                mac = format_mac(device.macaddress)
                self._remember(monitor.serial, **{CONF_MAC: mac})
                return

    @callback
    def _remember(self, serial: int, **values: Any) -> None:
        """Store facts about a GEM and show them on its device."""
        known = self.known(serial)
        if all(known.get(key) == value for key, value in values.items()):
            return
        monitors = {**self.entry.data.get(CONF_MONITORS, {})}
        monitors[format_serial(serial)] = {**known, **values}
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_MONITORS: monitors}
        )
        dr.async_get(self.hass).async_get_or_create_from_info(
            config_entry_id=self.entry.entry_id, device_info=self.device_info(serial)
        )

    def monitor_options(self, serial: int) -> dict[str, Any]:
        """User settings for a monitor."""
        return self.entry.options.get(CONF_MONITORS, {}).get(format_serial(serial), {})

    def inputs(self, serial: int, kind: str) -> list[int]:
        """Zero-based inputs that should have entities.

        A list chosen by the user wins over auto-detection.
        """
        options = self.monitor_options(serial)
        if kind in options:
            return [int(n) - 1 for n in options[kind]]
        return list(self.known(serial).get(kind, []))

    def _protocol(self) -> _Protocol:
        protocol = _Protocol(self._queue, self._admit)
        self._protocols.add(protocol)
        self._last_data = time.monotonic()
        return protocol

    @callback
    def _admit(self, protocol: _Protocol) -> bool:
        """Decide whether a connection may stay open."""
        if not self._listening:
            return True
        host = protocol.host
        if not is_allowed(host, self._allowed):
            if host not in self._refused and len(self._refused) < MAX_CONNECTIONS:
                self._refused.add(host)
                _LOGGER.warning(
                    "Refused a connection from %s, which is not an allowed address",
                    host,
                )
            return False
        if len(self._protocols) > MAX_CONNECTIONS:
            # Drop the one least likely to be a GEM: never useful, then oldest.
            worst = min(self._protocols, key=lambda p: (p.last_used or 0, p.opened))
            if worst is protocol:
                return False
            self._protocols.discard(worst)
            worst.close()
        return True

    @callback
    def _is_trusted(self, serial: int, protocol: _Protocol) -> bool:
        """Whether to use a packet that arrived on the listening port.

        Anything that can reach the port can claim any serial number.
        """
        key = format_serial(serial)
        monitors = self.entry.data.get(CONF_MONITORS, {})
        if monitors and key not in monitors:
            self._ask_to_add(key, protocol.host)
            return False
        monitor = self.monitors.get(serial)
        if (
            monitor is None
            or not monitor.available
            or monitor.protocol not in self._protocols
            or monitor.protocol.host == protocol.host
        ):
            return True
        # The GEM is still connected from elsewhere, so this is not it.
        impostor = (serial, protocol.host)
        if impostor not in self._impostors and len(self._impostors) < MAX_CONNECTIONS:
            self._impostors.add(impostor)
            _LOGGER.warning(
                "Ignoring data from %s, which claims to be GEM %s at %s",
                protocol.host,
                key,
                monitor.protocol.host,
            )
        return False

    @callback
    def _ask_to_add(self, key: str, host: str | None) -> None:
        """Offer a GEM that was not seen before as a repair."""
        if key in self._asked or len(self._asked) >= MAX_PENDING_GEMS:
            return
        self._asked.add(key)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._new_gem_issue(key),
            data={"entry_id": self.entry.entry_id, "serial": key},
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="new_gem",
            translation_placeholders={"serial": key, "host": str(host)},
        )

    def _new_gem_issue(self, key: str) -> str:
        return f"new_gem_{self.entry.entry_id}_{key}"

    @callback
    def _report_refused(self) -> None:
        """Explain missing data when the allowed list may be the reason."""
        issue_id = f"refused_{self.entry.entry_id}"
        if any(monitor.available for monitor in self.monitors.values()):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        elif self._refused and time.monotonic() - self._started > MIN_UNAVAILABLE_AFTER:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="refused",
                translation_placeholders={
                    "hosts": ", ".join(sorted(map(str, self._refused)))
                },
            )

    @callback
    def _close_idle_connections(self) -> None:
        """Close incoming connections that have not delivered anything useful."""
        if not self._listening:
            return
        limit = time.monotonic() - IDLE_CONNECTION_AFTER
        for protocol in list(self._protocols):
            if (protocol.last_used or protocol.opened) < limit:
                self._protocols.discard(protocol)
                protocol.close()

    async def async_start(self) -> None:
        """Open the server or the outgoing connection. Raises OSError."""
        data = self.entry.data
        loop = asyncio.get_running_loop()
        if data[CONF_MODE] == MODE_CONNECT:
            async with asyncio.timeout(10):
                await loop.create_connection(
                    self._protocol, data[CONF_HOST], data[CONF_PORT]
                )
            self.entry.async_create_background_task(
                self.hass, self._reconnect(), f"{DOMAIN}_reconnect"
            )
        else:
            self._server = await loop.create_server(
                self._protocol, None, data[CONF_PORT]
            )
        self.entry.async_create_background_task(
            self.hass, self._consume(), f"{DOMAIN}_consume"
        )
        self._unsub = [
            async_track_time_interval(
                self.hass, self._check_silent, timedelta(seconds=10)
            ),
            async_track_time_interval(
                self.hass, self._refresh_settings, SETTINGS_REFRESH
            ),
        ]

    async def async_stop(self) -> None:
        """Close all sockets."""
        while self._unsub:
            self._unsub.pop()()
        for key in self._asked:
            issue = ir.async_get(self.hass).async_get_issue(
                DOMAIN, self._new_gem_issue(key)
            )
            # Deleting an ignored one would forget that it was ignored.
            if issue and issue.dismissed_version is None:
                ir.async_delete_issue(self.hass, DOMAIN, issue.issue_id)
        ir.async_delete_issue(self.hass, DOMAIN, f"refused_{self.entry.entry_id}")
        if self._server:
            self._server.close()
        for protocol in self._protocols:
            protocol.close()
        self._protocols.clear()
        if self._server:
            await self._server.wait_closed()
            self._server = None

    async def _reconnect(self) -> None:
        data = self.entry.data
        loop = asyncio.get_running_loop()
        while True:
            await self._lost.wait()
            self._lost.clear()
            delay = 1
            while True:
                await asyncio.sleep(delay)
                try:
                    async with asyncio.timeout(10):
                        await loop.create_connection(
                            self._protocol, data[CONF_HOST], data[CONF_PORT]
                        )
                    break
                except OSError, TimeoutError:
                    delay = min(delay * 2, _RECONNECT_MAX)

    async def _consume(self) -> None:
        while True:
            message = await self._queue.get()
            try:
                if isinstance(message, PacketReceivedMessage):
                    assert isinstance(message.protocol, _Protocol)
                    self._handle_packet(message.packet, message.protocol)
                elif isinstance(message, ConnectionLostMessage):
                    self._protocols.discard(message.protocol)  # type: ignore[arg-type]
                    self._lost.set()
            except Exception:
                _LOGGER.exception("Error handling a GreenEye Monitor message")

    @callback
    def _handle_packet(self, packet: Packet, protocol: _Protocol) -> None:
        if packet.packet_format.type in _ECM_FORMATS:
            _LOGGER.debug("Ignoring a packet from an ECM; only GEMs are supported")
            return
        serial = packet.device_id * 100000 + packet.serial_number
        if self._listening and not self._is_trusted(serial, protocol):
            return
        now = self._last_data = protocol.last_used = time.monotonic()
        monitor = self.monitors.get(serial)
        first = monitor is None
        guard = monitor.guard if monitor else CounterGuard()
        packet = guard.clean(packet)
        if monitor is None:
            monitor = Monitor(serial, packet, protocol, now, packet, guard)
            self.monitors[serial] = monitor
            publish = True
        else:
            previous = monitor.packet
            monitor.protocol = protocol
            monitor.last_seen = now
            monitor.packet = packet
            if not _restarted(packet, previous):
                monitor.interval = packet.delta_seconds(previous.seconds)
            publish = not monitor.available
            if not monitor.available:
                _LOGGER.info("GEM %s is sending data again", monitor.key)
                monitor.available = True
            if _restarted(packet, monitor.reference):
                monitor.reference = packet
                monitor.power = {}
                monitor.pulse_rate = {}
                publish = True
            else:
                elapsed = packet.delta_seconds(monitor.reference.seconds)
                # The first power reading is published as soon as possible.
                if elapsed > 0 and (
                    elapsed >= self.update_interval or not monitor.power
                ):
                    _rates(monitor, packet, elapsed)
                    monitor.reference = packet
                    publish = True
        detected = self._detect(monitor)
        if protocol.host:
            self._remember(monitor.serial, **{CONF_HOST: protocol.host})
        if CONF_MAC not in self.known(serial):
            self._find_mac(monitor)
        if first:
            self._schedule_settings_read(serial)
        if first or detected:
            async_dispatcher_send(self.hass, self.signal_new_entities, serial)
        if publish or detected:
            async_dispatcher_send(self.hass, self.signal_update(serial))

    @callback
    def _detect(self, monitor: Monitor) -> bool:
        """Remember inputs that show signs of life; add entities for new ones."""
        packet = monitor.packet
        known = self.known(monitor.serial)
        found: dict[str, set[int]] = {
            kind: set(known.get(kind, []))
            for kind in (CONF_CHANNELS, CONF_RETURNED, CONF_PULSES, CONF_TEMPERATURES)
        }
        for i in range(packet.num_channels):
            if (packet.currents and packet.currents[i] >= ACTIVE_AMPS) or abs(
                monitor.power.get(i, 0)
            ) >= ACTIVE_WATTS:
                found[CONF_CHANNELS].add(i)
            if packet.polarized_watt_seconds and packet.polarized_watt_seconds[i]:
                found[CONF_RETURNED].add(i)
        found[CONF_PULSES].update(i for i, n in enumerate(packet.pulse_counts) if n)
        found[CONF_TEMPERATURES].update(
            i for i, t in enumerate(packet.temperatures) if t
        )
        new = {kind: sorted(values) for kind, values in found.items()}
        is_new_monitor = monitor.key not in self.entry.data.get(CONF_MONITORS, {})
        changed = is_new_monitor or any(new[k] != known.get(k, []) for k in new)
        if changed:
            monitors = {**self.entry.data.get(CONF_MONITORS, {})}
            monitors[monitor.key] = {**known, **new}
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_MONITORS: monitors}
            )
        return changed

    @callback
    def _check_silent(self, _now: Any = None) -> None:
        self._drop_quiet_connection()
        self._close_idle_connections()
        limit = max(MIN_UNAVAILABLE_AFTER, 3 * self.update_interval)
        for monitor in self.monitors.values():
            if monitor.available and time.monotonic() - monitor.last_seen > max(
                limit, 5 * (monitor.interval or 0)
            ):
                monitor.available = False
                _LOGGER.info("GEM %s stopped sending data", monitor.key)
                async_dispatcher_send(self.hass, self.signal_update(monitor.serial))
        self._report_refused()

    @callback
    def _drop_quiet_connection(self) -> None:
        """Close an outgoing connection that stopped delivering data.

        A half-open connection never reports an error, so waiting for one is
        not enough. Closing it makes _reconnect open a new one.
        """
        if self.entry.data[CONF_MODE] != MODE_CONNECT:
            return
        slowest = max((m.interval or 0 for m in self.monitors.values()), default=0)
        if time.monotonic() - self._last_data <= max(RECONNECT_AFTER, 3 * slowest):
            return
        for protocol in list(self._protocols):
            _LOGGER.debug("No data from the GEM; reconnecting")
            protocol.close()
        self._last_data = time.monotonic()

    def _schedule_settings_read(self, serial: int) -> None:
        self.entry.async_create_background_task(
            self.hass, self._try_read_settings(serial), f"{DOMAIN}_settings"
        )

    @callback
    def _refresh_settings(self, _now: Any = None) -> None:
        for serial, monitor in self.monitors.items():
            if monitor.available:
                self._schedule_settings_read(serial)

    async def _try_read_settings(self, serial: int) -> None:
        try:
            await self.async_read_settings(serial)
        except HomeAssistantError:
            _LOGGER.info(
                "Could not read settings from GEM %s; a DashBox cannot pass them on",
                format_serial(serial),
            )
            return
        monitor = self.monitors[serial]
        self._find_mac(monitor)
        if monitor.firmware is None:
            await self._read_firmware(monitor)

    async def _read_firmware(self, monitor: Monitor) -> None:
        async with monitor.protocol.lock:
            try:
                monitor.firmware = await read_firmware(monitor.protocol, monitor.serial)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("GEM %s did not give its firmware: %r", monitor.key, err)
                return
        self._remember(monitor.serial, **{CONF_FIRMWARE: monitor.firmware})

    async def async_read_settings(self, serial: int) -> GemSettings:
        """Read the settings from the GEM and publish them."""
        protocol = self.monitors[serial].protocol
        async with protocol.lock:
            try:
                settings = await read_settings(protocol, serial)
            except Exception as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="read_failed"
                ) from err
        monitor = self.monitors[serial]
        monitor.settings = settings
        self._remember(monitor.serial, **{CONF_MODEL: settings.model})
        async_dispatcher_send(self.hass, self.signal_new_entities, serial)
        async_dispatcher_send(self.hass, self.signal_update(serial))
        return settings

    async def async_write_setting(
        self,
        serial: int,
        command: ApiCall[Any, None],
        arg: Any,
        took: Callable[[GemSettings], bool],
    ) -> None:
        """Change one setting, then read it back to confirm."""
        protocol = self.monitors[serial].protocol
        async with protocol.lock:
            try:
                await write_setting(protocol, serial, command, arg)
            except Exception as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="command_failed"
                ) from err
        if not took(await self.async_read_settings(serial)):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_applied"
            )

    async def async_set_packet_interval(self, serial: int, seconds: int) -> None:
        """Tell the GEM how often to send packets."""
        protocol = self.monitors[serial].protocol
        async with protocol.lock:
            await self._command(api.set_packet_send_interval(protocol, seconds, serial))

    async def async_sync_clock(self, serial: int) -> None:
        """Set the GEM clock to Home Assistant's time."""
        protocol = self.monitors[serial].protocol
        async with protocol.lock:
            now = dt_util.now().replace(tzinfo=None) + protocol.packet_delay_clear_time
            await self._command(api.set_date_and_time(protocol, now, serial))

    async def _command(self, command: Any) -> None:
        try:
            ok = await command
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from err
        if not ok:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            )
