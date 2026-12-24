"""GEM sensors."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_CHANNELS,
    CONF_KIND,
    CONF_PER_PULSE,
    CONF_PULSES,
    CONF_RETURNED,
    CONF_TEMPERATURES,
    CONF_UNIT,
    KIND_COUNT,
    KIND_GAS,
    KIND_WATER,
)
from .entity import GemEntity, async_setup_dynamic
from .hub import GemConfigEntry, GemHub, Monitor

PARALLEL_UPDATES = 0
_WATT_SECONDS_PER_KWH = 3_600_000


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    async_setup_dynamic(hass, entry, async_add_entities, _build)


def _build(hub: GemHub, monitor: Monitor) -> Iterator[GemEntity]:
    yield VoltageSensor(hub, monitor)
    returned = hub.known(monitor.serial).get(CONF_RETURNED, [])
    for i in hub.inputs(monitor.serial, CONF_CHANNELS):
        if i >= monitor.packet.num_channels:
            continue
        yield PowerSensor(hub, monitor, i)
        yield CurrentSensor(hub, monitor, i)
        yield EnergySensor(hub, monitor, i)
        if i in returned:
            yield ReturnedEnergySensor(hub, monitor, i)
    options = hub.monitor_options(monitor.serial)
    for i in hub.inputs(monitor.serial, CONF_PULSES):
        settings = options.get(f"pulse_{i + 1}", {})
        yield PulseTotalSensor(hub, monitor, i, settings)
        yield PulseRateSensor(hub, monitor, i, settings)
    for i in hub.inputs(monitor.serial, CONF_TEMPERATURES):
        yield TemperatureSensor(hub, monitor, i)


class VoltageSensor(GemEntity, SensorEntity):
    """Line voltage."""

    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_suggested_display_precision = 1

    def __init__(self, hub: GemHub, monitor: Monitor) -> None:
        """Initialize."""
        # Unique IDs match the built-in integration so history carries over.
        super().__init__(hub, monitor, "volts-1")

    @property
    def native_value(self) -> float:
        """Volts."""
        return self.monitor.packet.voltage


class _ChannelSensor(GemEntity, SensorEntity):
    def __init__(self, hub: GemHub, monitor: Monitor, index: int, key: str) -> None:
        super().__init__(hub, monitor, f"{key}-{index + 1}")
        self.index = index
        self.use_input_device(CONF_CHANNELS, "Channel", index + 1)


class PowerSensor(_ChannelSensor):
    """Average power since the previous update. Negative when exporting."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    def __init__(self, hub: GemHub, monitor: Monitor, index: int) -> None:
        """Initialize."""
        super().__init__(hub, monitor, index, "current")

    @property
    def native_value(self) -> float | None:
        """Watts."""
        return self.monitor.power.get(self.index)


class CurrentSensor(_ChannelSensor):
    """Current measured by the CT."""

    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_suggested_display_precision = 2

    def __init__(self, hub: GemHub, monitor: Monitor, index: int) -> None:
        """Initialize."""
        super().__init__(hub, monitor, index, "amps")

    @property
    def native_value(self) -> float | None:
        """Amps."""
        currents = self.monitor.packet.currents
        return currents[self.index] if currents else None


class EnergySensor(_ChannelSensor):
    """Lifetime consumed energy, straight from the GEM's own counter."""

    _attr_translation_key = "energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2

    def __init__(self, hub: GemHub, monitor: Monitor, index: int) -> None:
        """Initialize."""
        super().__init__(hub, monitor, index, "energy")

    @property
    def native_value(self) -> float | None:
        """Kilowatt hours."""
        unconfirmed = self.monitor.guard.unconfirmed
        if ("absolute_watt_seconds", self.index) in unconfirmed:
            return None
        packet = self.monitor.reference
        total = packet.absolute_watt_seconds[self.index]
        if packet.polarized_watt_seconds:
            total -= packet.polarized_watt_seconds[self.index]
        return total / _WATT_SECONDS_PER_KWH


class ReturnedEnergySensor(_ChannelSensor):
    """Lifetime energy sent back (solar, net metering)."""

    _attr_translation_key = "energy_returned"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 2

    def __init__(self, hub: GemHub, monitor: Monitor, index: int) -> None:
        """Initialize."""
        super().__init__(hub, monitor, index, "returned")

    @property
    def native_value(self) -> float | None:
        """Kilowatt hours."""
        polarized = self.monitor.reference.polarized_watt_seconds
        key = ("polarized_watt_seconds", self.index)
        if not polarized or key in self.monitor.guard.unconfirmed:
            return None
        return polarized[self.index] / _WATT_SECONDS_PER_KWH


class _PulseSensor(GemEntity, SensorEntity):
    def __init__(
        self,
        hub: GemHub,
        monitor: Monitor,
        index: int,
        key: str,
        settings: dict[str, str | float],
    ) -> None:
        super().__init__(hub, monitor, f"{key}-{index + 1}")
        self.index = index
        self.kind = str(settings.get(CONF_KIND, KIND_COUNT))
        self.unit = str(settings.get(CONF_UNIT, "pulses"))
        self.per_pulse = float(settings.get(CONF_PER_PULSE, 1))
        self.use_input_device(CONF_PULSES, "Pulse counter", index + 1)


class PulseTotalSensor(_PulseSensor):
    """Running total, usable as a water or gas meter."""

    _attr_translation_key = "pulse_total"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(
        self,
        hub: GemHub,
        monitor: Monitor,
        index: int,
        settings: dict[str, str | float],
    ) -> None:
        """Initialize."""
        super().__init__(hub, monitor, index, "pulse-total", settings)
        self._attr_native_unit_of_measurement = self.unit
        if self.kind == KIND_WATER:
            self._attr_device_class = SensorDeviceClass.WATER
        elif self.kind == KIND_GAS:
            self._attr_device_class = SensorDeviceClass.GAS

    @property
    def native_value(self) -> float | None:
        """Total in the chosen unit."""
        if ("pulse_counts", self.index) in self.monitor.guard.unconfirmed:
            return None
        return self.monitor.reference.pulse_counts[self.index] * self.per_pulse


class PulseRateSensor(_PulseSensor):
    """Rate of change per minute."""

    _attr_translation_key = "pulse_rate"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        hub: GemHub,
        monitor: Monitor,
        index: int,
        settings: dict[str, str | float],
    ) -> None:
        """Initialize."""
        super().__init__(hub, monitor, index, "pulse", settings)
        self._attr_native_unit_of_measurement = f"{self.unit}/min"

    @property
    def native_value(self) -> float | None:
        """Units per minute."""
        rate = self.monitor.pulse_rate.get(self.index)
        return None if rate is None else rate * self.per_pulse


class TemperatureSensor(GemEntity, SensorEntity):
    """A 1-Wire temperature probe."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hub: GemHub, monitor: Monitor, index: int) -> None:
        """Initialize."""
        super().__init__(hub, monitor, f"temp-{index + 1}")
        self.index = index
        self.use_input_device(CONF_TEMPERATURES, "Temperature", index + 1)

    @property
    def native_value(self) -> float | None:
        """Degrees."""
        return self.monitor.packet.temperatures[self.index]

    @property
    def native_unit_of_measurement(self) -> str:
        """The unit set on the GEM, or the chosen one if it cannot be read."""
        if settings := self.monitor.settings:
            if settings.temperature_unit == "F":
                return UnitOfTemperature.FAHRENHEIT
            return UnitOfTemperature.CELSIUS
        return str(
            self.hub.monitor_options(self.monitor.serial).get(
                "temperature_unit", UnitOfTemperature.CELSIUS
            )
        )
