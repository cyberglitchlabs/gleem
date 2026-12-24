"""GEM actions."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import GemEntity, async_setup_dynamic
from .hub import GemConfigEntry, GemHub, Monitor

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up buttons."""
    async_setup_dynamic(
        hass,
        entry,
        async_add_entities,
        lambda h, m: [SyncClock(h, m), ReadSettings(h, m)],
    )


class SyncClock(GemEntity, ButtonEntity):
    """Set the GEM's clock from Home Assistant."""

    _attr_translation_key = "sync_clock"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub: GemHub, monitor: Monitor) -> None:
        """Initialize."""
        super().__init__(hub, monitor, "sync_clock")

    async def async_press(self) -> None:
        """Send the time."""
        await self.hub.async_sync_clock(self.monitor.serial)


class ReadSettings(GemEntity, ButtonEntity):
    """Fetch the settings from the GEM again."""

    _attr_translation_key = "read_settings"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub: GemHub, monitor: Monitor) -> None:
        """Initialize."""
        super().__init__(hub, monitor, "read_settings")

    async def async_press(self) -> None:
        """Read now."""
        await self.hub.async_read_settings(self.monitor.serial)
