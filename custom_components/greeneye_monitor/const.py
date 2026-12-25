"""Constants for the GreenEye Monitor integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "greeneye_monitor"

CONF_MODE: Final = "mode"
MODE_LISTEN: Final = "listen"
MODE_CONNECT: Final = "connect"

CONF_MONITORS: Final = "monitors"
CONF_CHANNELS: Final = "channels"
CONF_RETURNED: Final = "returned"
CONF_PULSES: Final = "pulses"
CONF_TEMPERATURES: Final = "temperatures"
CONF_NAMES: Final = "names"
CONF_MODEL: Final = "model"
CONF_FIRMWARE: Final = "firmware"

CONF_ALLOWED: Final = "allowed"
CONF_UPDATE_INTERVAL: Final = "update_interval"
CONF_KIND: Final = "kind"
CONF_UNIT: Final = "unit"
CONF_PER_PULSE: Final = "per_pulse"

KIND_COUNT: Final = "count"
KIND_WATER: Final = "water"
KIND_GAS: Final = "gas"
PULSE_UNITS: Final = {
    KIND_COUNT: ["pulses"],
    KIND_WATER: ["gal", "L", "ft³", "m³"],
    KIND_GAS: ["ft³", "CCF", "m³"],
}

DEFAULT_PORT: Final = 8000
DEFAULT_UPDATE_INTERVAL: Final = 10
MIN_UNAVAILABLE_AFTER: Final = 60

# A channel is treated as having a CT on it once it shows this much.
ACTIVE_AMPS: Final = 0.1
ACTIVE_WATTS: Final = 2.0
# Anything above this is a counter reset or corruption, not a real load.
MAX_PLAUSIBLE_WATTS: Final = 1_000_000
MAX_PLAUSIBLE_PULSES_PER_SECOND: Final = 1_000
# Drop and reopen an outgoing connection that has been quiet this long.
RECONNECT_AFTER: Final = 30
# Pick up changes made on the GEM's own web page.
SETTINGS_REFRESH: Final = timedelta(hours=1)
# In Listen mode, anything on the network can connect. Limit what that costs.
MAX_CONNECTIONS: Final = 16
MAX_PENDING_GEMS: Final = 5
# A GEM sends at least every 255 seconds.
IDLE_CONNECTION_AFTER: Final = 600
# How long the GEM gets to flush packets before a command is sent.
PACKET_DELAY_CLEAR: Final = timedelta(seconds=3)
