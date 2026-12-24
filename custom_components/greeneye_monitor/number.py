"""GEM settings that can be changed."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from siobrultech_protocols.gem.protocol import ApiCall

from .const import CONF_CHANNELS
from .entity import GemEntity, GemSettingEntity, async_setup_dynamic
from .gem_settings import SET_CT_RANGE, SET_CT_TYPE
from .hub import GemConfigEntry, GemHub, Monitor

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up numbers."""
    async_setup_dynamic(hass, entry, async_add_entities, _build)


def _build(hub: GemHub, monitor: Monitor) -> Iterator[GemEntity]:
    yield PacketInterval(hub, monitor)
    if not monitor.settings:
        return
    for i in hub.inputs(monitor.serial, CONF_CHANNELS):
        yield CtSetting(hub, monitor, i, "ct_type", SET_CT_TYPE, 1, 255)
        yield CtSetting(hub, monitor, i, "ct_range", SET_CT_RANGE, 0, 9)


class PacketInterval(GemEntity, NumberEntity):
    """How often the GEM sends data. The value shown is what is observed."""

    _attr_translation_key = "packet_interval"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_min_value = 1
    _attr_native_max_value = 255
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, hub: GemHub, monitor: Monitor) -> None:
        """Initialize."""
        super().__init__(hub, monitor, "packet_interval")

    @property
    def native_value(self) -> int | None:
        """Seconds between the last two packets."""
        return self.monitor.interval

    async def async_set_native_value(self, value: float) -> None:
        """Change the interval on the GEM."""
        await self.hub.async_set_packet_interval(self.monitor.serial, int(value))


class CtSetting(GemSettingEntity, NumberEntity):
    """CT type or range of one channel, as stored on the GEM."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        hub: GemHub,
        monitor: Monitor,
        index: int,
        name: str,
        command: ApiCall[tuple[int, int], None],
        low: int,
        high: int,
    ) -> None:
        """Initialize."""
        super().__init__(hub, monitor, f"{name}-{index + 1}")
        self.index = index
        self.field = f"{name}s"
        self.command = command
        self._attr_translation_key = name
        self._attr_native_min_value = low
        self._attr_native_max_value = high
        self.use_input_device(CONF_CHANNELS, "Channel", index + 1)

    @property
    def native_value(self) -> int | None:
        """As read from the GEM."""
        settings = self.monitor.settings
        return getattr(settings, self.field)[self.index] if settings else None

    async def async_set_native_value(self, value: float) -> None:
        """Write it to the GEM."""
        number = int(value)
        await self.hub.async_write_setting(
            self.monitor.serial,
            self.command,
            (self.index + 1, number),
            lambda settings: getattr(settings, self.field)[self.index] == number,
        )
