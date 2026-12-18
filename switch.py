"""Switch platform for Keenetic integration."""
from __future__ import annotations
from dataclasses import dataclass
import logging
from typing import Any, Final

from homeassistant.components.switch import (
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)


from .const import DOMAIN, MANUFACTURER
from .icons import ICON_MOBILE, ICON_MOBILE_OFF, ICON_WIFI, ICON_WIFI_OFF

_LOGGER = logging.getLogger(__name__)

@dataclass
class KeeneticSwitchEntityDescription(SwitchEntityDescription):
    """Class describing Keenetic switch entities."""
    ap_id: str = None
    value_fn: callable = lambda x: x
    available_fn: callable = lambda x: True

SWITCH_TYPES: Final[tuple[KeeneticSwitchEntityDescription, ...]] = (
    KeeneticSwitchEntityDescription(
        key="wifi_main",
        name="WiFi Main",
        icon="mdi:wifi",
        ap_id="AccessPoint0",
        value_fn=lambda x: x.get("link") == "up",
    ),
    KeeneticSwitchEntityDescription(
        key="wifi_guest",
        name="WiFi Guest",
        icon="mdi:wifi",
        ap_id="AccessPoint1",
        value_fn=lambda x: x.get("link") == "up",
    ),
)

async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Keenetic switches."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id]["coordinator"]
    api = hass.data[DOMAIN][config_entry.entry_id]["api"]

    entities = []
    
    _LOGGER.debug("Setting up Keenetic switches")
    
    if not coordinator.data:
        _LOGGER.error("No data in coordinator")
        return
        
    _LOGGER.debug("Coordinator data: %s", coordinator.data)
    
    if "interface" not in coordinator.data:
        _LOGGER.error("No interface data in coordinator data")
        return
        

    # Preferred: switch the router's own Wi-Fi networks (Home / Guest / ...) band by band,
    # exactly like the web UI. Fallback (no MWS on this router): raw access-point switches.
    use_mws = bool(coordinator.data.get("mws_wlan"))
    wifi_interfaces = {} if use_mws else {
        k: v for k, v in coordinator.data["interface"].items()
        if k.startswith("WifiMaster") and "AccessPoint" in k
    }
    
    _LOGGER.debug("Found WiFi interfaces: %s", wifi_interfaces)
    
    for interface_id, interface_data in wifi_interfaces.items():
        _LOGGER.debug("Processing WiFi interface: %s = %s", interface_id, interface_data)
        
        if interface_data.get("ssid") or interface_data.get("description"):
            _LOGGER.debug("Creating switch for interface: %s", interface_id)
            entities.append(
                KeeneticWiFiSwitch(
                    coordinator,
                    interface_id,
                    config_entry,
                    api
                )
            )
        else:
            _LOGGER.debug(
                "Skipping interface %s: No SSID or description", 
                interface_id
            )

    if not entities and not use_mws:
        _LOGGER.warning(
            "No WiFi switches were created. Full interface data: %s",
            coordinator.data.get("interface", {})
        )

    if use_mws:
        known: set[tuple[str, str]] = set()

        @callback
        def _add_new_wifi_switches() -> None:
            """Create switches for Wi-Fi networks/bands that are not known yet.

            Runs now and after every update, so a network added on the router later
            (e.g. an IoT network) gets its switches without restarting Home Assistant.
            """
            wlans = (coordinator.data or {}).get("mws_wlan") or {}
            bands = set(_MWS_BAND_NAMES)
            for wlan in wlans.values():
                bands |= {str(b) for b in wlan.get("band", [])}
            new_entities = []
            for wlan_id in wlans:
                for band in sorted(bands, key=lambda b: (0, int(b)) if b.isdigit() else (1, b)):
                    if (wlan_id, band) in known:
                        continue
                    known.add((wlan_id, band))
                    new_entities.append(
                        KeeneticMwsBandSwitch(coordinator, wlan_id, band, config_entry, api)
                    )
            if new_entities:
                async_add_entities(new_entities)

        _add_new_wifi_switches()
        config_entry.async_on_unload(coordinator.async_add_listener(_add_new_wifi_switches))
    

    mobile_interfaces = {
        k: v for k, v in coordinator.data["interface"].items()
        if k.startswith("UsbLte")
    }

    _LOGGER.debug("Found Mobile interfaces: %s", mobile_interfaces)

    for interface_id, interface_data in mobile_interfaces.items():
     _LOGGER.debug("Processing Mobile interface: %s = %s", interface_id, interface_data)
        
     if interface_data.get("ssid") or interface_data.get("description"):
        _LOGGER.debug("Creating switch for interface: %s", interface_id)
        entities.append(
            KeeneticMobileSwitch(
                coordinator,
                interface_id,
                config_entry,
                api
            )
        )
     else:
        _LOGGER.debug(
            "Skipping interface %s: No SSID or description", 
            interface_id
        )

    _LOGGER.debug("Created %d switch entities", len(entities))



    usb_modem_interfaces = {
        k: v for k, v in coordinator.data["interface"].items()
        if k.startswith("UsbModem")
    }

    _LOGGER.debug("Found Usb Modem interfaces: %s", usb_modem_interfaces)

    for interface_id, interface_data in usb_modem_interfaces.items():
     _LOGGER.debug("Processing Usb Modem  interface: %s = %s", interface_id, interface_data)
        
     if interface_data.get("ssid") or interface_data.get("description"):
        _LOGGER.debug("Creating switch for interface: %s", interface_id)
        entities.append(
            KeeneticMobileSwitch(
                coordinator,
                interface_id,
                config_entry,
                api
            )
        )
     else:
        _LOGGER.debug(
            "Skipping interface %s: No SSID or description", 
            interface_id
        )

    async_add_entities(entities)

class KeeneticWiFiSwitch(CoordinatorEntity, SwitchEntity):
    """Representation of a Keenetic WiFi switch."""

    def __init__(
            self,
            coordinator: DataUpdateCoordinator,
            ap_id: str,
            config_entry: ConfigEntry,
            api,
        ) -> None:
            """Initialize the WiFi switch."""
            super().__init__(coordinator)
            self._ap_id = ap_id
            self._config_entry = config_entry
            self._api = api
            
            ap_data = self.coordinator.data["interface"][ap_id]
            ssid = ap_data.get("ssid", "")
            
            is_5ghz = "WifiMaster1" in ap_id
            is_guest = "AccessPoint1" in ap_id
            is_iot = "AccessPoint2" in ap_id
            
            prefix = "5GHz" if is_5ghz else "2.4GHz"
            self._attr_name = f"{ssid} ({prefix})"
                
            self._attr_unique_id = f"{config_entry.entry_id}_wifi_{ap_id}"
            self.entity_id = f"switch.keenetic_wifi_{ap_id.lower().replace('/', '_')}"
            
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, config_entry.entry_id)},
                name=f"Keenetic {coordinator.data.get('device', 'Router')}",
                manufacturer=coordinator.data.get('manufacturer', MANUFACTURER),
                model=coordinator.data.get('model', 'Router'),
                sw_version=coordinator.data.get('firmware_version', ''),
                hw_version=coordinator.data.get('hardware_version', ''),
            )
    
    @property
    def is_on(self) -> bool:
        """Return true if WiFi network is enabled."""
        if self.coordinator.data is None:
            return False
            
        ap_data = self.coordinator.data["interface"].get(self._ap_id, {})
        return ap_data.get("up", False)
    
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        if self.coordinator.data is None:
            return {}
            
        ap_data = self.coordinator.data["interface"].get(self._ap_id, {})
        
        wifi_password = (
            ap_data.get("authentication", {})
            .get("wpa-psk", {})
            .get("psk", "")
        )
        
        return {
            "mac": ap_data.get("mac", ""),
            "ssid": ap_data.get("ssid", ""),
            "encryption": ap_data.get("encryption", ""),
            "interface_name": ap_data.get("interface-name", ""),
            "description": ap_data.get("description", ""),
            "connected": ap_data.get("connected", "no"),
            "type": ap_data.get("type", ""),
            "password": ap_data.get("password", ""),
        }

    @property
    def is_on(self) -> bool:
        """Return true if WiFi network is enabled."""
        if self.coordinator.data is None:
            return False
            
        ap_data = self.coordinator.data["interface"].get(self._ap_id, {})
        return ap_data.get("up", False) is True

    @property
    def icon(self) -> str:
        """Return the icon to use in the frontend."""
        return ICON_WIFI if self.is_on else ICON_WIFI_OFF

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the WiFi network."""
        if not await self._api.enable_wifi(self._ap_id):
            raise HomeAssistantError(
                f"Keenetic: {self._ap_id} could not be turned on (router rejected the command, see log)"
            )
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the WiFi network."""
        if not await self._api.disable_wifi(self._ap_id):
            raise HomeAssistantError(
                f"Keenetic: {self._ap_id} could not be turned off (router rejected the command, see log)"
            )
        await self.coordinator.async_request_refresh()


# Wi-Fi networks as the router web UI sees them (MWS "wlan": Home, Guest, ...).
# Band ids: "0" = 2.4 GHz, "1" = 5 GHz.
_MWS_BAND_NAMES: Final = {"0": "2.4GHz", "1": "5GHz"}
# Keeps the entity ids of the old per-access-point switches (switch.keenetic_wifi_wifimaster1_accesspoint1 ...)
_MWS_LEGACY_AP_INDEX: Final = {"Home": 0, "Guest": 1}


class KeeneticMwsBandSwitch(CoordinatorEntity, SwitchEntity):
    """One band (2.4 / 5 GHz) of one Wi-Fi network, switched like in the router web UI."""

    def __init__(self, coordinator, wlan_id: str, band: str, config_entry: ConfigEntry, api) -> None:
        super().__init__(coordinator)
        self._wlan_id = wlan_id
        self._band = str(band)
        self._api = api

        ap_index = _MWS_LEGACY_AP_INDEX.get(wlan_id)
        if ap_index is not None and self._band.isdigit():
            legacy = f"WifiMaster{self._band}/AccessPoint{ap_index}"
            self._attr_unique_id = f"{config_entry.entry_id}_wifi_{legacy}"
            self.entity_id = f"switch.keenetic_wifi_{legacy.lower().replace('/', '_')}"
        else:
            slug = "".join(c if c.isalnum() else "_" for c in wlan_id.lower())
            self._attr_unique_id = f"{config_entry.entry_id}_wlan_{wlan_id}_{self._band}"
            self.entity_id = f"switch.keenetic_wlan_{slug}_{self._band}"

        data = coordinator.data or {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name=f"Keenetic {data.get('device', 'Router')}",
            manufacturer=data.get("manufacturer", MANUFACTURER),
            model=data.get("model", "Router"),
            sw_version=data.get("firmware_version", ""),
            hw_version=data.get("hardware_version", ""),
        )

    def _wlan(self) -> dict | None:
        data = self.coordinator.data or {}
        return (data.get("mws_wlan") or {}).get(self._wlan_id)

    @property
    def name(self) -> str:
        wlan = self._wlan() or {}
        ssid = (wlan.get("ssid") or {}).get("name") or self._wlan_id
        return f"{ssid} ({_MWS_BAND_NAMES.get(self._band, 'band ' + self._band)})"

    @property
    def available(self) -> bool:
        return super().available and self._wlan() is not None

    @property
    def is_on(self) -> bool:
        wlan = self._wlan()
        if not wlan:
            return False
        bands = [str(b) for b in wlan.get("band", [])]
        return self._band in bands and wlan.get("enable") is not False

    @property
    def icon(self) -> str:
        return ICON_WIFI if self.is_on else ICON_WIFI_OFF

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        wlan = self._wlan() or {}
        return {
            "network": self._wlan_id,
            "ssid": (wlan.get("ssid") or {}).get("name", ""),
            "band": self._band,
            "bands_on": [str(b) for b in wlan.get("band", [])],
            "network_enabled": wlan.get("enable"),
            "bridge": (wlan.get("bind") or {}).get("interface", ""),
        }

    async def _set(self, on: bool) -> None:
        ok, message = await self._api.set_mws_band(self._wlan_id, self._band, on)
        if not ok:
            raise HomeAssistantError(f"Keenetic: {message}")
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class KeeneticMobileSwitch(CoordinatorEntity, SwitchEntity):
    """Representation of a Keenetic Mobile switch."""

    def __init__(
            self,
            coordinator: DataUpdateCoordinator,
            ap_id: str,
            config_entry: ConfigEntry,
            api,
        ) -> None:
            """Initialize the Mobile switch."""
            super().__init__(coordinator)
            self._ap_id = ap_id
            self._config_entry = config_entry
            self._api = api
        
            ap_data = self.coordinator.data["interface"][ap_id]
       
            self._attr_name = f"{ap_data.get("description","")}"
                
            self._attr_unique_id = f"{config_entry.entry_id}_mobile_{ap_id}"
            self.entity_id = f"switch.keenetic_mobile_{ap_id.lower().replace('/', '_')}"
            
            # self._attr_device_info = DeviceInfo(
            #     identifiers={(DOMAIN, config_entry.entry_id)},
            #     name=f"{ap_data.get("description","")}",
            #     manufacturer=coordinator.data.get('manufacturer', MANUFACTURER),
            #     model=coordinator.data.get('model', 'Router'),
            #     sw_version=coordinator.data.get('firmware_version', ''),
            #     hw_version=coordinator.data.get('hardware_version', ''),
            # )

            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, config_entry.entry_id)},
                name=f"Keenetic {coordinator.data.get('device', 'Router')}",
                manufacturer=coordinator.data.get('manufacturer', MANUFACTURER),
                model=coordinator.data.get('model', 'Router'),
                sw_version=coordinator.data.get('firmware_version', ''),
                hw_version=coordinator.data.get('hardware_version', ''),
            )
    
    @property
    def is_on(self) -> bool:
        """Return true if Mobile network is enabled."""
        if self.coordinator.data is None:
            return False
            
        ap_data = self.coordinator.data["interface"].get(self._ap_id, {})
        return ap_data.get("up", False)
    
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        if self.coordinator.data is None:
            return {}
            
        ap_data = self.coordinator.data["interface"].get(self._ap_id, {})    
        
        return {                    
            "interface_name": ap_data.get("interface-name", ""),
            "description": ap_data.get("description", ""),
            "connected": ap_data.get("connected", "no"),
            "type": ap_data.get("type", ""),         
            "mac": ap_data.get("mac", ""),
            "mobile": ap_data.get("mobile", ""),
            "operator": ap_data.get("operator", ""),     
            "connection-state" : ap_data.get("connection-state",""),
            "state" : ap_data.get("state",""),         
            "sim": ap_data.get("sim"),
            "up": True if  ap_data.get("connected") == "yes" else False,
            "link": ap_data.get("link"),
            "temperature": ap_data.get("temperature"),         
        }

    @property
    def is_on(self) -> bool:
        """Return true if Mobile network is enabled."""
        if self.coordinator.data is None:
            return False
            
        ap_data = self.coordinator.data["interface"].get(self._ap_id, {})
        return ap_data.get("up", False) is True

    @property
    def icon(self) -> str:
        """Return the icon to use in the frontend."""
        return ICON_MOBILE if self.is_on else ICON_MOBILE_OFF

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the Mobile network."""
        if not await self._api.enable_wifi(self._ap_id):
            raise HomeAssistantError(
                f"Keenetic: {self._ap_id} could not be turned on (router rejected the command, see log)"
            )
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the Mobile network."""
        if not await self._api.disable_wifi(self._ap_id):
            raise HomeAssistantError(
                f"Keenetic: {self._ap_id} could not be turned off (router rejected the command, see log)"
            )
        await self.coordinator.async_request_refresh()