"""Repairs: approving a GEM that was not seen before."""

from __future__ import annotations

from homeassistant.components.repairs import (
    ConfirmRepairFlow,
    RepairsFlow,
    RepairsFlowResult,
)
from homeassistant.core import HomeAssistant

from .hub import async_approve


class NewGemFlow(ConfirmRepairFlow):
    """Ask whether to use data from a new GEM."""

    def __init__(self, entry_id: str, serial: str) -> None:
        """Initialize."""
        self._entry_id = entry_id
        self._serial = serial

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Add it once confirmed."""
        if user_input is not None and (
            entry := self.hass.config_entries.async_get_entry(self._entry_id)
        ):
            async_approve(self.hass, entry, self._serial)
        return await super().async_step_confirm(user_input)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str]
) -> RepairsFlow:
    """Create the flow for a new GEM, the only fixable issue."""
    return NewGemFlow(data["entry_id"], data["serial"])
