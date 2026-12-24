"""Diagnostics download."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_MAC
from homeassistant.core import HomeAssistant

from .hub import GemConfigEntry
from .network_module import query_module


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GemConfigEntry
) -> dict[str, Any]:
    """Return the configuration and the last packet from each GEM."""
    hosts = {
        m.key: m.protocol.host
        for m in entry.runtime_data.monitors.values()
        if m.protocol.host
    }
    modules = dict(
        zip(
            hosts, await asyncio.gather(*map(query_module, hosts.values())), strict=True
        )
    )
    return {
        "data": async_redact_data(dict(entry.data), {CONF_HOST, CONF_MAC}),
        "options": dict(entry.options),
        "monitors": [
            {
                "format": m.packet.type,
                "interval": m.interval,
                "available": m.available,
                "rejected_readings": m.guard.rejected,
                "firmware": m.firmware,
                "network_module": modules.get(m.key),
                "settings": m.settings.as_dict() if m.settings else None,
                "voltage": m.packet.voltage,
                "seconds": m.packet.seconds,
                "absolute_watt_seconds": m.packet.absolute_watt_seconds,
                "polarized_watt_seconds": m.packet.polarized_watt_seconds,
                "currents": m.packet.currents,
                "pulse_counts": m.packet.pulse_counts,
                "temperatures": m.packet.temperatures,
            }
            for m in entry.runtime_data.monitors.values()
        ],
    }
