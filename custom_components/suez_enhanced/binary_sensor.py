"""API connectivity diagnostic for SUEZ Enhanced."""
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SuezApiConnectivitySensor(coordinator, entry)])


class SuezApiConnectivitySensor(CoordinatorEntity, BinarySensorEntity):
    """Last observed API connectivity, independent of local sensor availability."""

    _attr_has_entity_name = True
    _attr_name = "API connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        counter = entry.data["counter_id"]
        self._attr_unique_id = f"{counter}_api_connectivity"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, counter)},
            "name": f"SUEZ {counter}",
            "manufacturer": "SUEZ",
        }

    @property
    def is_on(self):
        return self.coordinator.data.get("api_available")

    @property
    def extra_state_attributes(self):
        return {
            "last_error": self.coordinator.data.get("last_api_error"),
            "data_source": self.coordinator.data.get("data_source"),
        }
