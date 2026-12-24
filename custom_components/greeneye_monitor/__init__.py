"""The GreenEye Monitor integration."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import CONF_MONITORS, DOMAIN
from .hub import GemConfigEntry, GemHub

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]

# Only used to import the YAML of the built-in integration this one replaces.
CONFIG_SCHEMA = cv.match_all


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Import a legacy YAML configuration."""
    legacy: Any = config.get(DOMAIN)
    if legacy and CONF_PORT in legacy:
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(legacy)
            )
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GemConfigEntry) -> bool:
    """Set up from a config entry."""
    hub = GemHub(hass, entry)
    try:
        await hub.async_start()
    except (OSError, TimeoutError) as err:
        await hub.async_stop()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    entry.runtime_data = hub
    entry.async_on_unload(hub.async_stop)
    _remove_deselected(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


@callback
def _remove_deselected(hass: HomeAssistant, entry: GemConfigEntry) -> None:
    """Remove devices for inputs the user turned off."""
    registry = dr.async_get(hass)
    monitors = entry.options.get(CONF_MONITORS, {})
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        for domain, ident in device.identifiers:
            parts = ident.split("-")
            if domain != DOMAIN or len(parts) != 3:
                continue
            serial, kind, number = parts
            chosen = monitors.get(serial, {}).get(kind)
            if chosen is not None and number not in chosen:
                registry.async_remove_device(device.id)


async def async_unload_entry(hass: HomeAssistant, entry: GemConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
