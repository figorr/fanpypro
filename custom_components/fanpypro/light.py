import asyncio
import logging
import time
from functools import partial

from homeassistant.components.light import LightEntity, ColorMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import RestoreEntity

from .const import *

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    mode = entry.data.get(CONF_MODE, CONF_MODE_REMOTE)
    if mode == CONF_MODE_DIRECT:
        return

    prefix = entry.data.get(CONF_PREFIX, "ventilador")
    name = entry.data.get(CONF_NAME, prefix)

    async_add_entities([
        FanpyProLightEntity(hass, entry, prefix, name),
    ])


class FanpyProLightEntity(LightEntity, RestoreEntity):

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, prefix: str, name: str) -> None:
        self._lock = asyncio.Lock()
        self._last_tx_time = 0.0
        self._rf_toggle_cancel = None
        self._rf_toggle_token = 0
        self._entry = entry
        self._prefix = prefix
        self._attr_name = f"FanpyPro {name} Luz"
        self._attr_unique_id = f"{CONF_ENTITY_PREFIX}_{prefix}_luz"
        self._attr_supported_color_modes = {ColorMode.ONOFF}
        self._attr_color_mode = ColorMode.ONOFF
        self._attr_is_on = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.hass.data.setdefault(DOMAIN, {}).setdefault(self._entry.entry_id, {})["light_entity"] = self
        last_state = await self.async_get_last_state()
        if last_state is not None:
            self._attr_is_on = last_state.state == "on"
        self.async_write_ha_state()

    async def async_process_rf_command(self, matching_commands: list[str]) -> None:
        async with self._lock:
            if time.monotonic() - self._last_tx_time < RF_ECHO_WINDOW:
                _LOGGER.debug("Suppressed RF echo (%.1fs since last TX)", time.monotonic() - self._last_tx_time)
                return
            if "luz_on" in matching_commands and "luz_off" in matching_commands:
                self._schedule_rf_toggle()
                return
            for c in matching_commands:
                if c == "luz_on":
                    self._attr_is_on = True
                elif c == "luz_off":
                    self._attr_is_on = False
                else:
                    continue
                self.async_write_ha_state()
                _LOGGER.debug("Light updated from RF: is_on=%s", self._attr_is_on)
                return

    def _cancel_pending_rf_toggle(self) -> None:
        """Invalidate a pending RF toggle (an explicit HA action wins)."""
        self._rf_toggle_token += 1
        if self._rf_toggle_cancel is not None:
            self._rf_toggle_cancel()
            self._rf_toggle_cancel = None

    def _schedule_rf_toggle(self) -> None:
        """Coalesce every RF event of one burst into a single toggle.

        A physical remote repeats the same frame several times and ESPHome can
        deliver more than one event per press. The toggle is delayed until
        RF_TOGGLE_DEBOUNCE seconds pass without new events for this entity.
        """
        self._cancel_pending_rf_toggle()
        token = self._rf_toggle_token
        self._rf_toggle_cancel = async_call_later(
            self.hass, RF_TOGGLE_DEBOUNCE, partial(self._apply_rf_toggle, token)
        )

    async def _apply_rf_toggle(self, token: int, _now) -> None:
        if token != self._rf_toggle_token:
            return
        self._rf_toggle_cancel = None
        async with self._lock:
            if token != self._rf_toggle_token:
                return
            self._attr_is_on = not self._attr_is_on
            self.async_write_ha_state()
            _LOGGER.debug(
                "Light toggled from RF (debounced): is_on=%s", self._attr_is_on
            )

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_pending_rf_toggle()
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs) -> None:
        async with self._lock:
            self._cancel_pending_rf_toggle()
            self._attr_is_on = True
            self.async_write_ha_state()
            self._last_tx_time = time.monotonic()
            await self.hass.services.async_call(
                "script", f"{self._prefix}_luz_on", {}, blocking=True
            )

    async def async_turn_off(self, **kwargs) -> None:
        async with self._lock:
            self._cancel_pending_rf_toggle()
            self._attr_is_on = False
            self.async_write_ha_state()
            self._last_tx_time = time.monotonic()
            await self.hass.services.async_call(
                "script", f"{self._prefix}_luz_off", {}, blocking=True
            )
