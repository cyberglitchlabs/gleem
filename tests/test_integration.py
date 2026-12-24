"""End to end: real sockets, real packets."""

import asyncio
import json
import socket
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fake_gem import Settings, answer, make_packet
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.greeneye_monitor import config_flow
from custom_components.greeneye_monitor import hub as hub_module
from custom_components.greeneye_monitor.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.greeneye_monitor.gem_settings import (
    _parse_version,
    parse_settings,
)
from custom_components.greeneye_monitor.network_module import query_module

DOMAIN = "greeneye_monitor"
SERIAL = 100000 + 1234


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def send(hass: HomeAssistant, port: int, *seconds: int) -> None:
    _, writer = await asyncio.open_connection("127.0.0.1", port)
    for value in seconds:
        writer.write(make_packet(value))
        await writer.drain()
        await asyncio.sleep(0.1)
    writer.close()
    await hass.async_block_till_done()


def value(hass: HomeAssistant, key: str, platform: str = "sensor") -> float:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{SERIAL}-{key}"
    )
    assert entity_id, key
    return float(hass.states.get(entity_id).state)


async def make_entry(hass: HomeAssistant, port: int) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={"mode": "listen", "port": port})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities_and_values(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100, 110)

    assert value(hass, "current-1") == 1200
    assert value(hass, "current-3") == -2000
    assert value(hass, "amps-1") == 10
    assert value(hass, "energy-1") == pytest.approx(1200 * 110 / 3_600_000)
    assert value(hass, "energy-3") == 0
    assert value(hass, "returned-3") == pytest.approx(2000 * 110 / 3_600_000)
    assert value(hass, "volts-1") == 120.5
    assert value(hass, "temp-1") == 21.5
    assert value(hass, "pulse-total-1") == 11
    assert value(hass, "pulse-1") == 6
    assert value(hass, "packet_interval", "number") == 10
    registry = er.async_get(hass)
    assert not registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}-current-4")
    assert not registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}-returned-1")
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "00101234-channels-1"), entry.entry_id
    )
    assert device.via_device_id

    # Entities come back after a reload, and unloading frees the port.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await send(hass, port, 120, 130)
    assert value(hass, "current-1") == 1200
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_gem_restart_does_not_spike(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 5000, 5010, 5)
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{SERIAL}-current-1"
    )
    assert hass.states.get(entity_id).state == "unknown"
    # The fake GEM's counters reset too, so three packets confirm the new values.
    await send(hass, port, 15, 25, 35)
    assert value(hass, "current-1") == 1200
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_turning_an_input_off(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100, 110)

    flow = hass.config_entries.options
    result = await flow.async_init(entry.entry_id)
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "monitor"})
    assert result["step_id"] == "inputs"
    pulses = {
        "pulse_1": {"kind": "water", "unit": "gal", "per_pulse": 0.5},
        **{
            f"pulse_{n}": {"kind": "count", "unit": "pulses", "per_pulse": 1}
            for n in (2, 3, 4)
        },
    }
    result = await flow.async_configure(
        result["flow_id"],
        {"channels": ["1"], "pulses": ["1"], "temperatures": [], **pulses},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    await send(hass, port, 120, 130)

    registry = er.async_get(hass)
    assert not registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}-current-2")
    assert not registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}-temp-1")
    assert value(hass, "pulse-total-1") == 6.5
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_flow_listen(hass: HomeAssistant) -> None:
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "listen"})
    with socket.socket() as busy:
        busy.bind(("0.0.0.0", 0))
        busy.listen()
        result = await flow.async_configure(
            result["flow_id"], {"port": busy.getsockname()[1]}
        )
        assert result["errors"] == {"base": "port_in_use"}
    result = await flow.async_configure(result["flow_id"], {"port": free_port()})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.config_entries.async_unload(result["result"].entry_id)


async def test_connect_mode(hass: HomeAssistant) -> None:
    async def gem(_, writer: asyncio.StreamWriter) -> None:
        try:
            for seconds in (100, 110, 120):
                writer.write(make_packet(seconds))
                await writer.drain()
                await asyncio.sleep(0.2)
        except ConnectionError:
            pass  # the config flow hangs up after its first packet

    server = await asyncio.start_server(gem, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "connect"})
    result = await flow.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "port": port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await asyncio.sleep(1)
    await hass.async_block_till_done()
    assert value(hass, "current-1") == 1200
    await hass.config_entries.async_unload(result["result"].entry_id)
    server.close()


async def test_yaml_import_keeps_history(hass: HomeAssistant) -> None:
    port = free_port()
    old = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, f"{SERIAL}-current-1", suggested_object_id="dryer"
    )
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                "port": port,
                "monitors": [
                    {
                        "serial_number": "00101234",
                        "channels": [{"number": 1, "name": "Dryer"}],
                    }
                ],
            }
        },
    )
    await hass.async_block_till_done()
    await send(hass, port, 100, 110)
    assert hass.states.get(old.entity_id).state == "1200.0"
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "00101234-channels-1"), entry.entry_id
    )
    assert device.name == "Dryer"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_glitched_counter_is_held_back(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    _, writer = await asyncio.open_connection("127.0.0.1", port)

    async def packet(seconds: int, counter: int | None = None) -> float:
        override = None if counter is None else {0: counter}
        writer.write(make_packet(seconds, counters=override))
        await writer.drain()
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        state = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{SERIAL}-energy-1"
        )
        return hass.states.get(state).state

    assert await packet(100) == "unknown"  # one reading is not yet trusted
    good = float(await packet(110))
    for bad in (5, 2**39):  # a drop, then an impossible jump
        assert float(await packet(120, bad)) == pytest.approx(good)
    assert float(await packet(140)) == pytest.approx(1200 * 140 / 3_600_000)
    assert entry.runtime_data.monitors[SERIAL].guard.rejected == 2

    # A real reset is believed once three packets agree.
    await packet(150, 0)
    await packet(160, 12_000)
    assert float(await packet(170, 24_000)) == pytest.approx(24_000 / 3_600_000)
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_quiet_connection_is_reopened(hass: HomeAssistant) -> None:
    connections = []

    async def gem(_, writer: asyncio.StreamWriter) -> None:
        connections.append(writer)
        writer.write(make_packet(100 + 10 * len(connections)))  # then nothing

    server = await asyncio.start_server(gem, "127.0.0.1", 0)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "mode": "connect",
            "host": "127.0.0.1",
            "port": server.sockets[0].getsockname()[1],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await asyncio.sleep(0.2)
    hub = entry.runtime_data
    hub._check_silent()
    assert len(connections) == 1  # not quiet long enough

    hub._last_data -= 3600
    hub._check_silent()
    await asyncio.sleep(1.5)
    await hass.async_block_till_done()
    assert len(connections) == 2
    assert value(hass, "current-1") == 1200
    assert await hass.config_entries.async_unload(entry.entry_id)
    for writer in connections:
        writer.close()
    server.close()


async def test_view_and_change_gem_settings(hass: HomeAssistant) -> None:
    port = free_port()
    gem = Settings()
    with patch.object(hub_module, "PACKET_DELAY_CLEAR", timedelta(0)):
        entry = await make_entry(hass, port)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        replies = asyncio.create_task(answer(reader, writer, gem))
        for seconds in (100, 110):
            writer.write(make_packet(seconds))
            await asyncio.sleep(0.3)
    await hass.async_block_till_done()
    registry = er.async_get(hass)

    def entity(platform: str, key: str) -> str:
        entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{SERIAL}-{key}")
        assert entity_id, key
        return entity_id

    def state(platform: str, key: str) -> str:
        return hass.states.get(entity(platform, key)).state

    async def call(platform: str, service: str, key: str, **data: object) -> None:
        data["entity_id"] = entity(platform, key)
        await hass.services.async_call(platform, service, data, blocking=True)

    assert state("number", "ct_type-1") == "120"
    assert state("number", "ct_range-2") == "3"
    assert state("binary_sensor", "net_metering-1") == "off"
    assert state("binary_sensor", "net_metering-3") == "on"
    assert state("select", "temperature_unit") == "°C"

    await call("number", "set_value", "ct_type-1", value=40)
    await call("number", "set_value", "ct_range-2", value=6)
    await call("select", "select_option", "temperature_unit", option="°F")
    assert gem.data[49] == 40
    assert gem.data[97] == 0x63
    assert state("number", "ct_type-1") == "40"
    assert state("number", "ct_range-2") == "6"
    assert state("select", "temperature_unit") == "°F"
    await call("number", "set_value", "packet_interval", value=8)

    # A change made on the GEM itself shows up after reading again.
    gem.data[50] = 99
    await call("button", "press", "read_settings")
    assert state("number", "ct_type-2") == "99"

    # A GEM that ignores a command is reported, not silently believed.
    original = gem.handle
    gem.handle = lambda command: original(command) if "RQS" in command else b""
    with pytest.raises(HomeAssistantError):
        await call("number", "set_value", "ct_type-1", value=41)
    assert state("number", "ct_type-1") == "40"

    writer.close()
    replies.cancel()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_device_page_shows_model_firmware_and_link(hass: HomeAssistant) -> None:
    port = free_port()
    with patch.object(hub_module, "PACKET_DELAY_CLEAR", timedelta(0)):
        entry = await make_entry(hass, port)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        replies = asyncio.create_task(answer(reader, writer, Settings()))
        writer.write(make_packet(100))
        await asyncio.sleep(0.5)
    await hass.async_block_till_done()

    def device() -> dr.DeviceEntry:
        return dr.async_get(hass).async_get_device_by_identifier(
            (DOMAIN, "00101234"), entry.entry_id
        )

    assert device().model == "GreenEye Monitor (WiFi/Ethernet)"
    assert device().sw_version == "COM 4.17, ENG 1.42"
    assert device().configuration_url == "http://127.0.0.1"
    writer.close()
    replies.cancel()

    # Still there after a restart, even if the GEM does not answer this time.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await send(hass, port, 120)
    assert device().model == "GreenEye Monitor (WiFi/Ethernet)"
    assert device().sw_version == "COM 4.17, ENG 1.42"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("hardware", "model"),
    [
        (0x00, "GreenEye Monitor"),
        (0x11, "GreenEye Monitor"),
        (0x30, "GreenEye Monitor (Ethernet)"),
        (0x04, "GreenEye Monitor (WiFi/Ethernet)"),
        (0x14, "GreenEye Monitor (WiFi/Ethernet)"),
        (0x41, "GreenEye Monitor (WiFi/Ethernet)"),
        (0x24, "GreenEye Monitor"),
    ],
)
def test_model(hardware: int, model: str) -> None:
    gem = Settings()
    gem.data[248] = hardware
    assert parse_settings(gem.response().decode()).model == model


def test_settings_from_a_real_gem() -> None:
    """A reply recorded by jkeljo's greeneye-monitor library (MIT)."""
    recorded = (Path(__file__).parent / "real_settings.txt").read_text()
    settings = parse_settings("ALL\r\n" + recorded.replace("\n", "") + "\r\n")
    assert settings.num_channels == 32
    assert settings.temperature_unit == "F"
    assert settings.packet_format == 8
    assert settings.packet_send_interval == 5
    assert settings.hardware == 0xA6


@pytest.mark.parametrize(
    ("reply", "version"),
    [
        ("4.1", None),
        ("VR1\r\n", None),
        ("4.17\r\n", "4.17"),
        ("VR1\r\n4.17\r\n", "4.17"),
    ],
)
def test_firmware_reply(reply: str, version: str | None) -> None:
    assert _parse_version(reply) == version


async def discover(hass: HomeAssistant, port: int) -> dict:
    with (
        patch.object(config_flow, "DEFAULT_PORT", port),
        patch.object(config_flow, "PACKET_DELAY_CLEAR", timedelta(0)),
    ):
        return await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "dhcp"},
            data=DhcpServiceInfo(
                ip="127.0.0.1", hostname="gem", macaddress="f0fe6b000001"
            ),
        )


async def test_discovery(hass: HomeAssistant) -> None:
    async def gem(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(make_packet(100))
        await answer(reader, writer, Settings())

    server = await asyncio.start_server(gem, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    result = await discover(hass, port)
    assert result["step_id"] == "discovery_confirm"
    assert result["description_placeholders"]["serial"] == "00101234"
    with patch.object(config_flow, "DEFAULT_PORT", port):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"mode": "connect", "host": "127.0.0.1", "port": port}
    await hass.async_block_till_done()
    assert (await discover(hass, port))["reason"] == "already_configured"
    await hass.config_entries.async_unload(result["result"].entry_id)
    server.close()


async def test_discovery_skips_known_and_other_devices(hass: HomeAssistant) -> None:
    assert (await discover(hass, free_port()))["reason"] == "not_gem"
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100)
    with patch.object(config_flow, "_read_serial") as read_serial:
        assert (await discover(hass, port))["reason"] == "already_configured"
    read_serial.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_mac_address_from_network_discovery(hass: HomeAssistant) -> None:
    """It names the model too when the GEM does not say which module it has."""
    port = free_port()
    mac = "f0:fe:6b:00:00:01"
    other = MockConfigEntry(domain="unifi")
    other.add_to_hass(hass)
    registry = dr.async_get(hass)
    registry.async_get_or_create(
        config_entry_id=other.entry_id, connections={("mac", mac)}, name="Router's"
    )
    dhcp = MagicMock()
    dhcp.async_discovered_service_info.return_value = [
        DhcpServiceInfo(ip="192.0.2.7", hostname="", macaddress="001122334455"),
        DhcpServiceInfo(ip="127.0.0.1", hostname="", macaddress="f0fe6b000001"),
    ]
    hass.config.components.add("dhcp")
    gem = Settings()
    gem.data[248] = 0xA6

    def device(entry: MockConfigEntry) -> dr.DeviceEntry:
        return registry.async_get_device_by_identifier(
            (DOMAIN, "00101234"), entry.entry_id
        )

    with (
        patch.dict(sys.modules, {"homeassistant.components.dhcp": dhcp}),
        patch.object(hub_module, "PACKET_DELAY_CLEAR", timedelta(0)),
    ):
        entry = await make_entry(hass, port)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(make_packet(100))
        await asyncio.sleep(0.1)
        # Nothing has answered a command yet, so this could be a DashBox.
        assert not device(entry).connections
        replies = asyncio.create_task(answer(reader, writer, gem))
        await asyncio.sleep(0.5)
    await hass.async_block_till_done()
    assert device(entry).connections == {("mac", mac)}
    assert device(entry).model == "GreenEye Monitor (WiFi/Ethernet)"
    assert device(entry).name == "GEM 00101234"
    writer.close()
    replies.cancel()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_network_module_query_only_reads_and_hides_password() -> None:
    asked = []

    class Module(asyncio.DatagramProtocol):
        def connection_made(self, transport: asyncio.DatagramTransport) -> None:
            self.transport = transport

        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            asked.append(data)
            replies = {
                b"HF-A11ASSISTHREAD": b"192.0.2.1,F0FE6B000001,HF-A11",
                b"AT+VER\r": b"+ok=4.02\r\n\r\n",
                b"AT+WAKEY\r": b"+ok=WPA2PSK,AES,hunter22\r\n\r\n",
            }
            if data in replies:
                self.transport.sendto(replies[data], addr)

    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        Module, local_addr=("127.0.0.1", 0)
    )
    result = await query_module("127.0.0.1", transport.get_extra_info("sockname")[1])
    await asyncio.sleep(0.05)
    transport.close()
    assert result == {"version": "4.02", "access_point_security": "WPA2PSK,AES"}
    assert not any(b"=" in message for message in asked)


async def test_silent_gem_goes_unavailable(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100, 110)
    hub = entry.runtime_data
    hub.monitors[SERIAL].last_seen -= 3600
    hub._check_silent()
    await hass.async_block_till_done()
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{SERIAL}-current-1"
    )
    assert hass.states.get(entity_id).state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_gem_needs_approval(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "repairs", {})
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100)  # the first one is added by itself
    _, writer = await asyncio.open_connection("127.0.0.1", port)

    async def packets(*serials: int) -> None:
        for serial in serials:
            writer.write(make_packet(100, serial=serial))
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()

    await packets(*range(2000, 2020))
    assert list(entry.data["monitors"]) == ["00101234"]
    assert list(entry.runtime_data.monitors) == [SERIAL]
    issues = [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN]
    assert len(issues) == 5  # not one for each

    flow = repairs_flow_manager(hass)
    result = await flow.async_init(DOMAIN, context={"issue_id": issues[0].issue_id})
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["serial"] == "00102000"
    assert list(entry.data["monitors"]) == ["00101234"]
    result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await packets(2000, 2001)
    assert list(entry.data["monitors"]) == ["00101234", "00102000"]
    writer.close()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not [i for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN]


async def test_second_address_cannot_replace_a_connected_gem(
    hass: HomeAssistant,
) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    _, gem = await asyncio.open_connection("127.0.0.1", port)
    gem.write(make_packet(100))
    await asyncio.sleep(0.1)
    monitor = entry.runtime_data.monitors[SERIAL]
    trusted = monitor.protocol
    _, other = await asyncio.open_connection(
        "127.0.0.1", port, local_addr=("127.0.0.2", 0)
    )
    other.write(make_packet(110))
    await asyncio.sleep(0.1)
    assert monitor.protocol is trusted
    assert monitor.packet.seconds == 100

    # Once the GEM is gone, it may come back from another address.
    gem.close()
    await asyncio.sleep(0.1)
    other.write(make_packet(120))
    await asyncio.sleep(0.1)
    assert monitor.protocol.host == "127.0.0.2"
    assert monitor.packet.seconds == 120
    other.close()
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_allowed_devices(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100)
    flow = hass.config_entries.options
    result = await flow.async_init(entry.entry_id)
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "access"})
    assert result["description_placeholders"]["hosts"] == "127.0.0.1"
    for allowed, error in ((["gem"], "bad_address"), (["192.0.2.1"], "blocks_gem")):
        result = await flow.async_configure(result["flow_id"], {"allowed": allowed})
        assert result["errors"] == {"base": error}
    result = await flow.async_configure(
        result["flow_id"], {"allowed": ["127.0.0.1", "192.0.2.0/24"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    reader, writer = await asyncio.open_connection(
        "127.0.0.1", port, local_addr=("127.0.0.2", 0)
    )
    with pytest.raises((ConnectionError, asyncio.IncompleteReadError)):
        await asyncio.wait_for(reader.readexactly(1), 5)
    writer.close()
    hub = entry.runtime_data
    assert not hub.monitors

    # With no data at all, a repair points at the list. It goes once data arrives.
    issue = (DOMAIN, f"refused_{entry.entry_id}")
    hub._started -= 3600
    hub._check_silent()
    assert ir.async_get(hass).async_get_issue(*issue)
    await send(hass, port, 120)
    assert SERIAL in hub.monitors
    hub._check_silent()
    assert not ir.async_get(hass).async_get_issue(*issue)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_connections_are_limited(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    _, gem = await asyncio.open_connection("127.0.0.1", port)
    gem.write(make_packet(100))
    await asyncio.sleep(0.1)
    hub = entry.runtime_data
    trusted = hub.monitors[SERIAL].protocol
    idle = [(await asyncio.open_connection("127.0.0.1", port))[1] for _ in range(30)]
    await asyncio.sleep(0.2)
    assert len(hub._protocols) == 16
    assert trusted in hub._protocols

    for protocol in hub._protocols - {trusted}:
        protocol.opened -= 3600
    hub._check_silent()
    assert hub._protocols == {trusted}
    gem.write(make_packet(110))
    await asyncio.sleep(0.1)
    assert hub.monitors[SERIAL].packet.seconds == 110
    for writer in [gem, *idle]:
        writer.close()
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnostics_hide_serial_and_addresses(hass: HomeAssistant) -> None:
    port = free_port()
    entry = await make_entry(hass, port)
    await send(hass, port, 100)
    hass.config_entries.async_update_entry(entry, options={"allowed": ["127.0.0.1"]})
    with patch(
        "custom_components.greeneye_monitor.diagnostics.query_module",
        return_value=None,
    ):
        result = await async_get_config_entry_diagnostics(hass, entry)
    assert list(result["data"]["monitors"]) == ["GEM 1"]
    assert result["monitors"][0]["gem"] == "GEM 1"
    assert "101234" not in str(result)
    assert "127.0.0.1" not in str(result)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_uses_no_deprecated_apis(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    port = free_port()
    await make_entry(hass, port)
    await send(hass, port, 100, 105)
    assert "will stop working in Home Assistant" not in caplog.text


def test_library_pin_matches_manifest() -> None:
    """Dependabot updates requirements_test.txt but cannot see the manifest."""
    root = Path(__file__).parent.parent
    manifest = json.loads(
        (root / "custom_components" / DOMAIN / "manifest.json").read_text()
    )
    tested = (root / "requirements_test.txt").read_text().splitlines()
    assert set(manifest["requirements"]) <= set(tested)
