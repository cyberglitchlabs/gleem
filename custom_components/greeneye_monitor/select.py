"""GEM settings chosen from a list."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import GemSettingEntity, async_setup_dynamic
from .gem_settings import SET_TEMPERATURE_UNIT
from .hub import GemConfigEntry, GemHub, Monitor

PARALLEL_UPDATES = 1
_UNITS = {"C": UnitOfTemperature.CELSIUS, "F": UnitOfTemperature.FAHRENHEIT}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up selects."""
    async_setup_dynamic(hass, entry, async_add_entities, _build)


def _build(hub: GemHub, monitor: Monitor) -> Iterator[TemperatureUnitSelect]:
    if monitor.settings:
        yield TemperatureUnitSelect(hub, monitor)


class TemperatureUnitSelect(GemSettingEntity, SelectEntity):
    """The unit the GEM reports temperatures in."""

    _attr_translation_key = "temperature_unit"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub: GemHub, monitor: Monitor) -> None:
        """Initialize."""
        super().__init__(hub, monitor, "temperature_unit")
        self._attr_options = list(_UNITS.values())

    @property
    def current_option(self) -> str | None:
        """As read from the GEM."""
        settings = self.monitor.settings
        return _UNITS[settings.temperature_unit] if settings else None

    async def async_select_option(self, option: str) -> None:
        """Write it to the GEM."""
        letter = next(k for k, v in _UNITS.items() if v == option)
        await self.hub.async_write_setting(
            self.monitor.serial,
            SET_TEMPERATURE_UNIT,
            letter,
            lambda settings: settings.temperature_unit == letter,
        )
