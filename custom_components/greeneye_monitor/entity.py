"""Shared entity code and dynamic entity creation."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_NAMES, DOMAIN
from .hub import GemConfigEntry, GemHub, Monitor


def monitor_device(monitor: Monitor) -> DeviceInfo:
    """Device for the GEM itself."""
    return DeviceInfo(
        identifiers={(DOMAIN, monitor.key)},
        manufacturer="Brultech",
        model="GreenEye Monitor",
        name=f"GEM {monitor.key}",
        serial_number=monitor.key,
    )


class GemEntity(Entity):
    """An entity fed by one monitor."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: GemHub, monitor: Monitor, key: str) -> None:
        """Initialize."""
        self.hub = hub
        self.monitor = monitor
        self._attr_unique_id = f"{monitor.serial}-{key}"
        self._attr_device_info = monitor_device(monitor)

    def use_input_device(self, kind: str, name: str, number: int) -> None:
        """Give an input (CT, pulse counter, probe) its own device.

        Renaming that device in the UI renames everything measured on it.
        """
        ident = f"{self.monitor.key}-{kind}-{number}"
        names = self.hub.known(self.monitor.serial).get(CONF_NAMES, {})
        parent = dr.async_get(self.hub.hass).async_get_or_create_from_info(
            config_entry_id=self.hub.entry.entry_id,
            device_info=monitor_device(self.monitor),
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, ident)},
            manufacturer="Brultech",
            name=names.get(f"{kind}-{number}", f"{name} {number}"),
            via_device_id=parent.id,
        )

    @property
    def available(self) -> bool:
        """Unavailable once the GEM goes quiet."""
        return self.monitor.available

    async def async_added_to_hass(self) -> None:
        """Subscribe to monitor updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self.hub.signal_update(self.monitor.serial),
                self.async_write_ha_state,
            )
        )


class GemSettingEntity(GemEntity):
    """An entity showing a value stored on the GEM."""

    @property
    def available(self) -> bool:
        """Needs the settings to have been read."""
        return super().available and self.monitor.settings is not None


@callback
def async_setup_dynamic(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[GemHub, Monitor], Iterable[GemEntity]],
) -> None:
    """Add entities whenever a monitor or a new input shows up."""
    hub = entry.runtime_data
    added: set[str] = set()

    @callback
    def add(serial: int) -> None:
        new = []
        for entity in build(hub, hub.monitors[serial]):
            assert entity.unique_id
            if entity.unique_id not in added:
                added.add(entity.unique_id)
                new.append(entity)
        if new:
            async_add_entities(new)

    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_entities, add))
    for serial in list(hub.monitors):
        add(serial)
