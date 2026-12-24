"""Per-channel settings that are shown but not changed here."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_CHANNELS
from .entity import GemSettingEntity, async_setup_dynamic
from .hub import GemConfigEntry, GemHub, Monitor


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    async_setup_dynamic(hass, entry, async_add_entities, _build)


def _build(hub: GemHub, monitor: Monitor) -> Iterator[ChannelFlag]:
    if not monitor.settings:
        return
    for i in hub.inputs(monitor.serial, CONF_CHANNELS):
        yield ChannelFlag(hub, monitor, i, "net_metering")
        yield ChannelFlag(hub, monitor, i, "polarity_reversed")


class ChannelFlag(GemSettingEntity, BinarySensorEntity):
    """An on/off channel option."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub: GemHub, monitor: Monitor, index: int, name: str) -> None:
        """Initialize."""
        super().__init__(hub, monitor, f"{name}-{index + 1}")
        self.index = index
        self.field = name
        self._attr_translation_key = name
        self.use_input_device(CONF_CHANNELS, "Channel", index + 1)

    @property
    def is_on(self) -> bool | None:
        """As read from the GEM."""
        settings = self.monitor.settings
        return getattr(settings, self.field)[self.index] if settings else None
