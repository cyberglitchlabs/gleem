"""Keep bad counter readings out of the energy totals.

One corrupted or glitched value looks like a meter reset to Home Assistant,
which then adds the whole lifetime counter again. The idea of holding a
suspect value until later packets agree comes from jeffegg's integration,
https://github.com/jeffegg/greeneye_ha (MIT).
"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass, field

from siobrultech_protocols.gem.packets import Packet

from .const import MAX_PLAUSIBLE_PULSES_PER_SECOND, MAX_PLAUSIBLE_WATTS

# Packets that must agree before a jump (a real counter reset) is believed.
CONFIRMATIONS = 3

_ENERGY_SIZE = 2**40
_PULSE_SIZE = 2**24
_SECONDS_SIZE = 2**24

_FIELDS = (
    ("absolute_watt_seconds", _ENERGY_SIZE, MAX_PLAUSIBLE_WATTS),
    ("polarized_watt_seconds", _ENERGY_SIZE, MAX_PLAUSIBLE_WATTS),
    ("pulse_counts", _PULSE_SIZE, MAX_PLAUSIBLE_PULSES_PER_SECOND),
)

type Key = tuple[str, int]


@dataclass
class _Reading:
    value: int
    seconds: int


def _follows(new: _Reading, old: _Reading, size: int, rate: float) -> bool:
    """Whether a counter could have got from the old value to the new one.

    Counters only go up and wrap at their size, so a drop shows up as an
    impossibly large step.
    """
    elapsed = (new.seconds - old.seconds) % _SECONDS_SIZE
    if elapsed > _SECONDS_SIZE // 2:  # the GEM restarted its clock
        elapsed = 1
    return (new.value - old.value) % size <= rate * max(elapsed, 1)


@dataclass
class CounterGuard:
    """Last trusted value of every counter on one GEM."""

    rejected: int = 0
    # Inputs whose value in the latest packet is not to be trusted.
    held: set[Key] = field(default_factory=set)
    # Inputs that have not yet had two packets agree.
    unconfirmed: set[Key] = field(default_factory=set)
    _trusted: dict[Key, _Reading] = field(default_factory=dict)
    _suspect: dict[Key, tuple[_Reading, int]] = field(default_factory=dict)

    def clean(self, packet: Packet) -> Packet:
        """Return the packet with suspect counters replaced by trusted ones."""
        cleaned = copy(packet)
        self.held = set()
        for name, size, rate in _FIELDS:
            values = getattr(packet, name)
            if not values:
                continue
            checked = [
                self._check((name, i), _Reading(value, packet.seconds), size, rate)
                for i, value in enumerate(values)
            ]
            setattr(cleaned, name, checked)
        return cleaned

    def _check(self, key: Key, new: _Reading, size: int, rate: float) -> int:
        old = self._trusted.get(key)
        if old is None:
            self._trusted[key] = new
            self.unconfirmed.add(key)
            return new.value
        if _follows(new, old, size, rate):
            self._trusted[key] = new
            self._suspect.pop(key, None)
            self.unconfirmed.discard(key)
            return new.value
        if key in self.unconfirmed:  # the first reading may have been the bad one
            self._trusted[key] = new
            self.held.add(key)
            return new.value
        previous, count = self._suspect.get(key, (None, 0))
        count = count + 1 if previous and _follows(new, previous, size, rate) else 1
        if count >= CONFIRMATIONS:
            self._trusted[key] = new
            del self._suspect[key]
            return new.value
        self._suspect[key] = (new, count)
        self.held.add(key)
        self.rejected += 1
        return old.value
