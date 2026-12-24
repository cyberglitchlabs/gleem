"""Config and options flows."""

from __future__ import annotations

import asyncio
import ipaddress
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import selector
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from siobrultech_protocols.gem import api
from siobrultech_protocols.gem.protocol import (
    ApiType,
    BidirectionalProtocol,
    PacketProtocol,
    PacketProtocolMessage,
    PacketReceivedMessage,
)

from .const import (
    CONF_ALLOWED,
    CONF_CHANNELS,
    CONF_KIND,
    CONF_MODE,
    CONF_MONITORS,
    CONF_NAMES,
    CONF_PER_PULSE,
    CONF_PULSES,
    CONF_TEMPERATURES,
    CONF_UNIT,
    CONF_UPDATE_INTERVAL,
    DEFAULT_PORT,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    KIND_COUNT,
    MODE_CONNECT,
    MODE_LISTEN,
    PACKET_DELAY_CLEAR,
    PULSE_UNITS,
)
from .hub import format_serial, is_allowed

_PORT = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1, max=65535, mode=selector.NumberSelectorMode.BOX
    )
)


async def _test_listen(port: int) -> str | None:
    try:
        server = await asyncio.get_running_loop().create_server(
            asyncio.Protocol, None, port
        )
    except OSError:
        return "port_in_use"
    server.close()
    await server.wait_closed()
    return None


async def _test_connect(host: str, port: int) -> str | None:
    """Connect and wait briefly for a packet."""
    queue: asyncio.Queue[PacketProtocolMessage] = asyncio.Queue()
    protocol = PacketProtocol(queue)
    try:
        async with asyncio.timeout(10):
            await asyncio.get_running_loop().create_connection(
                lambda: protocol, host, port
            )
    except OSError, TimeoutError:
        return "cannot_connect"
    try:
        async with asyncio.timeout(20):
            while not isinstance(await queue.get(), PacketReceivedMessage):
                pass
    except TimeoutError:
        return "no_data"
    finally:
        protocol.close()
    return None


async def _read_serial(host: str, port: int) -> str | None:
    """Return the serial number if a GEM answers at this address."""
    protocol = BidirectionalProtocol(
        asyncio.Queue(),
        packet_delay_clear_time=PACKET_DELAY_CLEAR,
        api_type=ApiType.GEM,
    )
    try:
        async with asyncio.timeout(10):
            await asyncio.get_running_loop().create_connection(
                lambda: protocol, host, port
            )
        return format_serial(await api.get_serial_number(protocol))
    except Exception:  # noqa: BLE001  # some other device that shares the MAC prefix
        return None
    finally:
        protocol.close()


class GemConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the integration."""

    VERSION = 1
    _host: str
    _serial: str

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> GemOptionsFlow:
        """Return the options flow."""
        return GemOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose who opens the connection."""
        return self.async_show_menu(
            step_id="user", menu_options=[MODE_LISTEN, MODE_CONNECT]
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """A device with a network module like the GEM's showed up."""
        self._host = discovery_info.ip
        await self.async_set_unique_id(format_mac(discovery_info.macaddress))
        self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})
        entries = self._async_current_entries()
        for entry in entries:
            monitors = entry.data.get(CONF_MONITORS, {}).values()
            if self._host in (
                entry.data.get(CONF_HOST),
                *(monitor.get(CONF_HOST) for monitor in monitors),
            ):
                return self.async_abort(reason="already_configured")
        # Many products use these modules, so make sure that it is a GEM.
        if (serial := await _read_serial(self._host, DEFAULT_PORT)) is None:
            return self.async_abort(reason="not_gem")
        if any(serial in entry.data.get(CONF_MONITORS, {}) for entry in entries):
            return self.async_abort(reason="already_configured")
        self._serial = serial
        self.context["title_placeholders"] = {"name": f"GEM {serial}"}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the GEM that was found."""
        if user_input is not None:
            return self._finish(
                f"GreenEye Monitor ({self._host})",
                {
                    CONF_MODE: MODE_CONNECT,
                    CONF_HOST: self._host,
                    CONF_PORT: DEFAULT_PORT,
                },
            )
        self._set_confirm_only()
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"serial": self._serial, "host": self._host},
        )

    async def async_step_listen(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """GEMs send packets to Home Assistant."""
        errors: dict[str, str] = {}
        if user_input is not None:
            port = int(user_input[CONF_PORT])
            data = {CONF_MODE: MODE_LISTEN, CONF_PORT: port}
            self._async_abort_entries_match(data)
            if error := await _test_listen(port):
                errors["base"] = error
            else:
                return self._finish(f"GreenEye Monitor (port {port})", data)
        return self.async_show_form(
            step_id=MODE_LISTEN,
            data_schema=probatio.Schema(
                {probatio.Required(CONF_PORT, default=DEFAULT_PORT): _PORT}
            ),
            errors=errors,
        )

    async def async_step_connect(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Home Assistant connects to a GEM."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = int(user_input[CONF_PORT])
            data = {CONF_MODE: MODE_CONNECT, CONF_HOST: host, CONF_PORT: port}
            self._async_abort_entries_match(data)
            if error := await _test_connect(host, port):
                errors["base"] = error
            else:
                return self._finish(f"GreenEye Monitor ({host})", data)
        return self.async_show_form(
            step_id=MODE_CONNECT,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOST): str,
                    probatio.Required(CONF_PORT, default=DEFAULT_PORT): _PORT,
                }
            ),
            errors=errors,
        )

    def _finish(self, title: str, data: dict[str, Any]) -> ConfigFlowResult:
        if self.source == "reconfigure":
            entry = self._get_reconfigure_entry()
            keep = {CONF_MONITORS: entry.data.get(CONF_MONITORS, {})}
            return self.async_update_reload_and_abort(
                entry, title=title, data={**keep, **data}
            )
        return self.async_create_entry(title=title, data=data)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change host, port or direction."""
        return self.async_show_menu(
            step_id="reconfigure", menu_options=[MODE_LISTEN, MODE_CONNECT]
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the built-in integration's YAML, keeping names."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")
        monitors: dict[str, Any] = {}
        for conf in cv.ensure_list(import_data.get(CONF_MONITORS)):
            names: dict[str, str] = {}
            found: dict[str, Any] = {CONF_NAMES: names}
            groups = (
                (CONF_CHANNELS, conf.get("channels")),
                (CONF_PULSES, conf.get("pulse_counters")),
                (
                    CONF_TEMPERATURES,
                    (conf.get("temperature_sensors") or {}).get("sensors"),
                ),
            )
            for kind, items in groups:
                items = cv.ensure_list(items)
                found[kind] = sorted(int(item["number"]) - 1 for item in items)
                for item in items:
                    names[f"{kind}-{item['number']}"] = item["name"]
            monitors[f"{int(conf['serial_number']):08}"] = found
        port = int(import_data[CONF_PORT])
        return self.async_create_entry(
            title=f"GreenEye Monitor (port {port})",
            data={CONF_MODE: MODE_LISTEN, CONF_PORT: port, CONF_MONITORS: monitors},
        )


class GemOptionsFlow(OptionsFlowWithReload):
    """Update rate, which inputs are in use, and pulse meters."""

    _serial: str

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Top menu."""
        options = ["general", "monitor"]
        if self.config_entry.data[CONF_MODE] == MODE_LISTEN:
            options.append("access")
        return self.async_show_menu(step_id="init", menu_options=options)

    async def async_step_access(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which addresses may send data."""
        errors: dict[str, str] = {}
        hub = getattr(self.config_entry, "runtime_data", None)
        monitors = hub.monitors.values() if hub else ()
        current = {m.protocol.host for m in monitors if m.available and m.protocol.host}
        if user_input is not None:
            allowed = [item.strip() for item in user_input.get(CONF_ALLOWED, [])]
            allowed = [item for item in allowed if item]
            try:
                for item in allowed:
                    ipaddress.ip_network(item, strict=False)
                blocked = [host for host in current if not is_allowed(host, allowed)]
            except ValueError:
                errors["base"] = "bad_address"
            else:
                if blocked:
                    errors["base"] = "blocks_gem"
            if not errors:
                return self.async_create_entry(
                    data={**self.config_entry.options, CONF_ALLOWED: allowed}
                )
            suggested = user_input.get(CONF_ALLOWED, [])
        else:
            suggested = self.config_entry.options.get(CONF_ALLOWED, [])
        return self.async_show_form(
            step_id="access",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(
                        CONF_ALLOWED, description={"suggested_value": suggested}
                    ): selector.TextSelector(selector.TextSelectorConfig(multiple=True))
                }
            ),
            description_placeholders={"hosts": ", ".join(sorted(current)) or "-"},
            errors=errors,
        )

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How often entities update."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_UPDATE_INTERVAL: int(user_input[CONF_UPDATE_INTERVAL]),
                }
            )
        current = self.config_entry.options.get(
            CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL
        )
        return self.async_show_form(
            step_id="general",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_UPDATE_INTERVAL, default=current
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1,
                            max=300,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
        )

    async def async_step_monitor(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a GEM."""
        serials = sorted(self.config_entry.data.get(CONF_MONITORS, {}))
        if not serials:
            return self.async_abort(reason="no_monitors")
        if user_input is None and len(serials) > 1:
            return self.async_show_form(
                step_id="monitor",
                data_schema=probatio.Schema(
                    {probatio.Required("serial"): probatio.In(serials)}
                ),
            )
        self._serial = user_input["serial"] if user_input else serials[0]
        return await self.async_step_inputs()

    async def async_step_inputs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose inputs in use and describe the pulse counters."""
        known = self.config_entry.data[CONF_MONITORS][self._serial]
        monitors = self.config_entry.options.get(CONF_MONITORS, {})
        current = monitors.get(self._serial, {})
        errors: dict[str, str] = {}
        if user_input is not None:
            for n in range(1, 5):
                pulse = user_input.get(f"pulse_{n}", {})
                if pulse.get(CONF_UNIT) not in PULSE_UNITS[pulse.get(CONF_KIND)]:
                    errors["base"] = "bad_unit"
            if not errors:
                return self.async_create_entry(
                    data={
                        **self.config_entry.options,
                        CONF_MONITORS: {**monitors, self._serial: user_input},
                    }
                )

        def multi(kind: str, count: int) -> tuple[probatio.Optional, Any]:
            default = current.get(kind, [str(i + 1) for i in known.get(kind, [])])
            return probatio.Optional(kind, default=default), selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[str(n) for n in range(1, count + 1)], multiple=True
                )
            )

        schema: dict[Any, Any] = dict(
            [
                multi(CONF_CHANNELS, 48),
                multi(CONF_PULSES, 4),
                multi(CONF_TEMPERATURES, 8),
            ]
        )
        units = sorted({unit for group in PULSE_UNITS.values() for unit in group})
        for n in range(1, 5):
            pulse = current.get(f"pulse_{n}", {})
            schema[probatio.Required(f"pulse_{n}")] = section(
                probatio.Schema(
                    {
                        probatio.Required(
                            CONF_KIND, default=pulse.get(CONF_KIND, KIND_COUNT)
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=list(PULSE_UNITS), translation_key="kind"
                            )
                        ),
                        probatio.Required(
                            CONF_UNIT, default=pulse.get(CONF_UNIT, "pulses")
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(options=units)
                        ),
                        probatio.Required(
                            CONF_PER_PULSE, default=pulse.get(CONF_PER_PULSE, 1.0)
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0, step="any", mode=selector.NumberSelectorMode.BOX
                            )
                        ),
                    }
                ),
                {"collapsed": True},
            )
        schema[
            probatio.Required(
                "temperature_unit", default=current.get("temperature_unit", "°C")
            )
        ] = selector.SelectSelector(selector.SelectSelectorConfig(options=["°C", "°F"]))
        return self.async_show_form(
            step_id="inputs", data_schema=probatio.Schema(schema), errors=errors
        )
