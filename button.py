"""Button platform for Keenetic integration (router reboot)."""
from __future__ import annotations

import logging

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, MANUFACTURER

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Keenetic buttons."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id]["coordinator"]
    api = hass.data[DOMAIN][config_entry.entry_id]["api"]
    async_add_entities([KeeneticRebootButton(coordinator, api, config_entry)])


class KeeneticRebootButton(ButtonEntity):
    """Button that reboots the Keenetic router."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Reboot router"
    _attr_icon = "mdi:restart"

    def __init__(self, coordinator, api, config_entry: ConfigEntry) -> None:
        self._coordinator = coordinator
        self._api = api
        self._attr_unique_id = f"{config_entry.entry_id}_reboot"
        data = coordinator.data or {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name=f"Keenetic {data.get('device', 'Router')}",
            manufacturer=data.get("manufacturer", MANUFACTURER),
            model=data.get("model", "Router"),
            sw_version=data.get("firmware_version", ""),
            hw_version=data.get("hardware_version", ""),
        )

    async def async_press(self) -> None:
        """Reboot the router."""
        if not await self._api.reboot():
            raise HomeAssistantError(
                "Keenetic: the router did not accept the reboot command (see log). "
                "The user may lack the permission to reboot."
            )
        _LOGGER.warning("Keenetic: reboot command sent; the router will be offline for a few minutes")
