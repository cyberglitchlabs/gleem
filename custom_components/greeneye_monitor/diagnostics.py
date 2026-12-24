"""Diagnostics download."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST, CONF_MAC
from homeassistant.core import HomeAssistant

from .const import CONF_ALLOWED, CONF_MONITORS
from .hub import GemConfigEntry
from .network_module import query_module


def _without_serials(config: dict[str, Any], labels: dict[str, str]) -> dict[str, Any]:
    """Number the GEMs instead of giving their serial numbers."""
    if CONF_MONITORS not in config:
        return config
    monitors = {
        labels.setdefault(key, f"GEM {len(labels) + 1}"): value
        for key, value in config[CONF_MONITORS].items()
    }
    return {**config, CONF_MONITORS: monitors}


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
    labels: dict[str, str] = {}
    data = _without_serials(dict(entry.data), labels)
    options = _without_serials(dict(entry.options), labels)
    return {
        "data": async_redact_data(data, {CONF_HOST, CONF_MAC}),
        "options": async_redact_data(options, {CONF_ALLOWED}),
        "monitors": [
            {
                "gem": labels.get(m.key),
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
