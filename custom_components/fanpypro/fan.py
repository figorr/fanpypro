import asyncio
import logging
import time
from functools import partial

from homeassistant.components.fan import FanEntity, FanEntityFeature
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
    num_speeds = entry.data.get(CONF_NUM_SPEEDS, 6)

    async_add_entities([
        FanpyProFanEntity(hass, entry, prefix, name, num_speeds),
    ])


class FanpyProFanEntity(FanEntity, RestoreEntity):

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, prefix: str, name: str, num_speeds: int) -> None:
        self._lock = asyncio.Lock()
        self._last_tx_time = 0.0
        self._rf_toggle_cancel = None
        self._rf_toggle_token = 0
        self._entry = entry
        self._prefix = prefix
        self._num_speeds = num_speeds
        self._attr_name = f"FanpyPro {name}"
        self._attr_unique_id = f"{CONF_ENTITY_PREFIX}_{prefix}"
        self._attr_is_on = False
        self._attr_percentage = 0
        self._attr_supported_features = (
            FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF | FanEntityFeature.SET_SPEED
        )
        self._attr_percentage_step = 100.0 / max(num_speeds, 1)
        self._attr_speed_count = num_speeds
        self._last_percentage = 0

    @property
    def extra_state_attributes(self):
        return {"last_percentage": self._last_percentage}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.hass.data.setdefault(DOMAIN, {}).setdefault(self._entry.entry_id, {})["fan_entity"] = self

        last_state = await self.async_get_last_state()
        if last_state is not None:
            self._attr_is_on = last_state.state == "on"
            if self._attr_is_on:
                self._attr_percentage = last_state.attributes.get("percentage", 0)
            self._last_percentage = last_state.attributes.get("last_percentage", 0)

        if not self._last_percentage:
            speed_select = f"select.{CONF_ENTITY_PREFIX}_{self._prefix}_velocidad"
            select_state = self.hass.states.get(speed_select)
            if select_state is not None and select_state.state not in ("unknown", "unavailable"):
                try:
                    level = int(select_state.state)
                    self._last_percentage = self._percentage_for_level(level)
                except (ValueError, TypeError):
                    pass

        if not self._last_percentage:
            self._last_percentage = self._percentage_for_level(1)

        self.async_on_remove(
            self.hass.bus.async_listen("state_changed", self._handle_speed_change)
        )
        self.async_on_remove(
            self.hass.bus.async_listen("timer.finished", self._handle_timer_finished)
        )
        self.async_on_remove(
            self.hass.bus.async_listen("state_changed", self._handle_timer_stopped)
        )

        self.async_write_ha_state()

        if self._attr_is_on and self._attr_percentage > 0:
            level = self._level_from_percentage(self._attr_percentage)
            speed_select = f"select.{CONF_ENTITY_PREFIX}_{self._prefix}_velocidad"
            await self.hass.services.async_call(
                "select", "select_option",
                {"entity_id": speed_select, "option": str(level)},
                blocking=True
            )

    async def _handle_timer_finished(self, event) -> None:
        entity_id = event.data.get("entity_id", "")
        if is_fan_timer(entity_id, self._prefix):
            await self.async_turn_off()

    async def _handle_timer_stopped(self, event) -> None:
        """Switch off when a timer is cancelled, from the card or anywhere else."""
        if not self._attr_is_on or not is_timer_stop(event, self._prefix):
            return
        await asyncio.sleep(TIMER_SWITCH_GRACE)
        if not has_running_timer(self.hass, self._prefix):
            await self.async_turn_off()

    async def _handle_speed_change(self, event) -> None:
        speed_select = f"select.{CONF_ENTITY_PREFIX}_{self._prefix}_velocidad"
        if event.data.get("entity_id", "") != speed_select:
            return
        new_state = event.data.get("new_state")
        if new_state is not None and new_state.state not in ("unknown", "unavailable"):
            try:
                level = int(new_state.state)
                percentage = self._percentage_for_level(level)
                if percentage == self._attr_percentage:
                    return
                self._attr_percentage = percentage
                if percentage > 0:
                    self._last_percentage = percentage
                self.async_write_ha_state()
            except (ValueError, TypeError):
                pass

    def _level_from_percentage(self, percentage: int) -> int:
        if percentage <= 0:
            return 0
        return max(1, min(round(percentage / 100 * self._num_speeds), self._num_speeds))

    def _percentage_for_level(self, level: int) -> int:
        return min(round(level / self._num_speeds * 100), 100)

    async def async_process_rf_command(self, matching_commands: list[str]) -> None:
        async with self._lock:
            if time.monotonic() - self._last_tx_time < RF_ECHO_WINDOW:
                _LOGGER.debug("Suppressed RF echo (%.1fs since last TX)", time.monotonic() - self._last_tx_time)
                return
            _LOGGER.debug("async_process_rf_command: %s (is_on=%s, pct=%s%%)", matching_commands, self._attr_is_on, self._attr_percentage)
            if not matching_commands:
                return

            has_speed = any(c.startswith("velocidad") for c in matching_commands)
            if "on" in matching_commands and "off" in matching_commands and not has_speed:
                self._schedule_rf_toggle()
                return
            self._cancel_pending_rf_toggle()

            if "on" in matching_commands:
                if not self._attr_is_on:
                    if not has_speed:
                        self._attr_is_on = True
                        self._attr_percentage = self._last_percentage
                        self.async_write_ha_state()
                        return

            for c in matching_commands:
                if c.startswith("velocidad"):
                    try:
                        level = int(c.replace("velocidad", ""))
                    except ValueError:
                        continue
                    self._attr_is_on = True
                    self._attr_percentage = self._percentage_for_level(level)
                    self._last_percentage = self._attr_percentage
                    speed_select = f"select.{CONF_ENTITY_PREFIX}_{self._prefix}_velocidad"
                    await self.hass.services.async_call(
                        "select", "select_option",
                        {"entity_id": speed_select, "option": str(level)},
                        blocking=True
                    )
                    self.async_write_ha_state()
                    return

            if "off" in matching_commands:
                self._attr_is_on = False
                self._attr_percentage = 0
                self.async_write_ha_state()
                await self._cancel_active_timers()

    def _cancel_pending_rf_toggle(self) -> None:
        """Invalidate a pending RF toggle (a newer action wins)."""
        self._rf_toggle_token += 1
        if self._rf_toggle_cancel is not None:
            self._rf_toggle_cancel()
            self._rf_toggle_cancel = None

    def _schedule_rf_toggle(self) -> None:
        """Coalesce every RF event of one burst into a single power toggle.

        Used when the remote sends the same code for on and off.
        """
        self._cancel_pending_rf_toggle()
        token = self._rf_toggle_token
        self._rf_toggle_cancel = async_call_later(
            self.hass, RF_TOGGLE_DEBOUNCE, partial(self._apply_rf_toggle, token)
        )

    async def _apply_rf_toggle(self, token: int, _now) -> None:
        async with self._lock:
            if token != self._rf_toggle_token:
                return
            self._rf_toggle_cancel = None
            if self._attr_is_on:
                self._attr_is_on = False
                self._attr_percentage = 0
            else:
                self._attr_is_on = True
                self._attr_percentage = self._last_percentage
            self.async_write_ha_state()
            if not self._attr_is_on:
                await self._cancel_active_timers()
            _LOGGER.debug("Fan toggled from RF (debounced): is_on=%s", self._attr_is_on)

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_pending_rf_toggle()
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, percentage=None, preset_mode=None, **kwargs):
        async with self._lock:
            self._cancel_pending_rf_toggle()
            _LOGGER.debug("async_turn_on(pct=%s, last=%s%%)", percentage, self._last_percentage)
            if percentage is None:
                level = self._level_from_percentage(self._last_percentage) or 1
                percentage = self._percentage_for_level(level)
            else:
                level = self._level_from_percentage(percentage)

            self._last_percentage = percentage
            self._attr_percentage = percentage
            self._attr_is_on = True
            self.async_write_ha_state()

            self._last_tx_time = time.monotonic()
            await self.hass.services.async_call(
                "script", f"{self._prefix}_velocidad_{level}", {}, blocking=True
            )
            speed_select = f"select.{CONF_ENTITY_PREFIX}_{self._prefix}_velocidad"
            await self.hass.services.async_call(
                "select", "select_option", {"entity_id": speed_select, "option": str(level)}, blocking=True
            )

    async def _cancel_active_timers(self) -> None:
        for state_obj in self.hass.states.async_all():
            if (state_obj.state == "active"
                    and is_fan_timer(state_obj.entity_id, self._prefix)):
                await self.hass.services.async_call(
                    "timer", "cancel", {"entity_id": state_obj.entity_id}, blocking=True
                )

    async def async_turn_off(self, **kwargs):
        async with self._lock:
            self._cancel_pending_rf_toggle()
            if not self._attr_is_on:
                return
            self._last_percentage = self._attr_percentage
            self._attr_is_on = False
            self._attr_percentage = 0
            self.async_write_ha_state()
            await self._cancel_active_timers()
            self._last_tx_time = time.monotonic()
            await self.hass.services.async_call(
                "script", f"{self._prefix}_power_off", {}, blocking=True
            )

    async def async_set_percentage(self, percentage: int):
        if percentage == 0:
            await self.async_turn_off()
            return
        async with self._lock:
            self._cancel_pending_rf_toggle()
            _LOGGER.debug("async_set_percentage(%d)", percentage)
            level = self._level_from_percentage(percentage)
            self._last_percentage = percentage
            self._attr_percentage = percentage
            self._attr_is_on = True
            self.async_write_ha_state()
            self._last_tx_time = time.monotonic()
            await self.hass.services.async_call(
                "script", f"{self._prefix}_velocidad_{level}", {}, blocking=True
            )
            speed_select = f"select.{CONF_ENTITY_PREFIX}_{self._prefix}_velocidad"
            await self.hass.services.async_call(
                "select", "select_option", {"entity_id": speed_select, "option": str(level)}, blocking=True
            )
