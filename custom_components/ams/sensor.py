"""Support for reading data from a serial port."""
import logging
import math
from datetime import timedelta

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)


from homeassistant.const import STATE_UNKNOWN, STATE_UNAVAILABLE
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_utils

from custom_components.ams.const import (
    ACTIVE_ENERGY_DEFAULT_ATTRS,
    ACTIVE_ENERGY_SENSORS,
    AMS_DEVICES,
    AMS_ENERGY_METER,
    AMS_SENSOR_CREATED_BUT_NOT_READ,
    DOMAIN,
    HOURLY_SENSORS,
    REACTIVE_ENERGY_SENSORS,
    SIGNAL_NEW_AMS_SENSOR,
    SIGNAL_UPDATE_AMS
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, config_entry, async_add_devices):
    # pylint: disable=unused-argument
    """Setup sensor platform for the ui"""

    @callback
    def async_add_sensor():
        """Add AMS Sensor."""
        sensors = []
        data = hass.data[DOMAIN].sensor_data

        for sensor_name in data:
            # Check that we don't add a new sensor that already exists.
            # We only try to update the state for sensors in AMS_DEVICES
            if sensor_name not in AMS_DEVICES:
                AMS_DEVICES.add(sensor_name)
                if sensor_name in AMS_SENSOR_CREATED_BUT_NOT_READ:
                    # The hourly sensors is added manually at the start.
                    continue

                sensor_states = {
                    "name": sensor_name,
                    "state": data.get(sensor_name, {}).get("state"),
                    "attributes": data.get(sensor_name, {}).get("attributes"),
                }
                sensors.append(AmsSensor(hass, sensor_states))

        # Handle the hourly sensors.
        for hourly in HOURLY_SENSORS:
            if hourly not in data and hourly not in (
                    AMS_SENSOR_CREATED_BUT_NOT_READ):
                AMS_SENSOR_CREATED_BUT_NOT_READ.add(hourly)
                _LOGGER.debug(
                    "Hourly sensor %s added so we can attempt to restore"
                    " state", hourly
                )
                sensor_states = {
                    "name": hourly,
                    "state": data.get(hourly, {}).get("state"),
                    "attributes": data.get(hourly, {}).get("attributes"),
                }
                if hourly in ACTIVE_ENERGY_SENSORS:
                    sensor_states = {
                        "name": hourly,
                        "state": data.get(hourly, {}).get("state"),
                        "attributes": data.get(hourly, {}).get("attributes", (
                            ACTIVE_ENERGY_DEFAULT_ATTRS)),
                    }
                sensors.append(AmsSensor(hass, sensor_states))

        if sensors:
            _LOGGER.debug("Trying to add %s sensors: %s", len(sensors),
                          sensors)
            async_add_devices(sensors)

    async_dispatcher_connect(hass, SIGNAL_NEW_AMS_SENSOR, async_add_sensor)

    return True


async def async_remove_entry(hass, entry):
    """Remove config entry from Homeassistant."""
    _LOGGER.debug("async_remove_entry AMS")
    try:
        await hass.config_entries.async_forward_entry_unload(entry, "sensor")
        _LOGGER.info("Successfully removed sensor from the AMS Reader"
                     " integration")
    except ValueError:
        pass


class AmsSensor(SensorEntity, RestoreEntity):
    """Representation of a AMS sensor."""

    def __init__(self, hass, sensor_states):
        """Initialize the Serial sensor."""
        self.ams = hass.data[DOMAIN]
        self._hass = hass
        self._name = sensor_states.get("name")
        self._meter_id = self.ams.meter_serial
        self._state = sensor_states.get("state")
        self._attributes = {}

        if self._name in ACTIVE_ENERGY_SENSORS:
            self._attributes.update(ACTIVE_ENERGY_DEFAULT_ATTRS)
            self._attributes["unit_of_measurement"] = "kWh"
        elif self._name in REACTIVE_ENERGY_SENSORS:
            self._attributes.update({
                "device_class": SensorDeviceClass.REACTIVE_ENERGY,
                "state_class": SensorStateClass.TOTAL_INCREASING,
                "unit_of_measurement": "kvarh",
            })

        self._attributes.update(sensor_states.get("attributes") or {})
        self._update_properties()
        _LOGGER.debug("Init %s DUMP sensor_states %s", self._name,
                      sensor_states)

    def _update_properties(self):
        """Update all portions of sensor."""
        try:
            data = self.ams.sensor_data[self._name]
            value = data.get("state")
            if self._name in HOURLY_SENSORS:
                if value is not None:
                    self._state = value
                self._attributes.update(data.get("attributes") or {})
            else:
                self._state = value
                self._attributes = data.get("attributes") or {}
            self._meter_id = self.ams.meter_serial
            _LOGGER.debug("Updating sensor %s", self._name)
        except KeyError:
            pass

    @property
    def unique_id(self) -> str:
        """Return the unique id of the sensor."""
        return f"{self._name}_{self._meter_id}"

    @property
    def name(self) -> str:
        """Return the name of the sensor."""
        return self.unique_id

    @property
    def should_poll(self) -> bool:
        """No polling needed."""
        return False

    @property
    def device_class(self):
        if self._name in REACTIVE_ENERGY_SENSORS:
            return SensorDeviceClass.REACTIVE_ENERGY
        return (
            self._attributes.get("device_class")
            if self._attributes else None
        )

    @property
    def state_class(self):
        if self._name in REACTIVE_ENERGY_SENSORS:
            return SensorStateClass.TOTAL_INCREASING
        return (
            self._attributes.get("state_class")
            if self._attributes else None
        )

    @property
    def native_unit_of_measurement(self):
        if self._name in REACTIVE_ENERGY_SENSORS:
            return "kvarh"
        return (
            self._attributes.get("unit_of_measurement")
            if self._attributes else None
        )

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        """Return the attributes of the entity (if any JSON present)."""
        return self._attributes

    @property
    def state(self):
        """Return the state of the sensor."""
        return self._state

    @property
    def device_info(self) -> dict:
        """Return the device info."""
        return {
            "name": AMS_ENERGY_METER,
            "identifiers": {(DOMAIN, self._meter_id)},
            "manufacturer": self.ams.meter_manufacturer,
            "model": self.ams.meter_type,
        }

    async def async_added_to_hass(self):
        """Register callbacks and restoring states to hourly sensors."""
        await super().async_added_to_hass()
        async_dispatcher_connect(self._hass, SIGNAL_UPDATE_AMS,
                                 self._update_callback)
        # Only hourly cumulative energy sensors need restoration.
        if self._name not in HOURLY_SENSORS or self._state is not None:
            return

        old_state = await self.async_get_last_state()
        if old_state is None or old_state.state in (
                STATE_UNKNOWN, STATE_UNAVAILABLE):
            return

        # A telegram may have arrived while awaiting the restore state.
        self._update_properties()
        if self._state is not None:
            return

        # Cumulative counters can remain unchanged for long periods.
        if dt_utils.utcnow() - old_state.last_updated >= timedelta(
                minutes=60):
            _LOGGER.debug(
                "Previous state for %s is older than 60 minutes",
                self._name,
            )
            return

        try:
            restored_value = float(old_state.state)
        except (TypeError, ValueError):
            return
        if not math.isfinite(restored_value) or restored_value < 0:
            return

        self._state = restored_value
        self._attributes.update(old_state.attributes)
        _LOGGER.debug("Restored hourly sensor %s to %s",
                      self._name, restored_value)
        self.async_write_ha_state()

    @callback
    def _update_callback(self):
        """Update the state."""
        if self._name in AMS_DEVICES:
            self._update_properties()
            self.async_write_ha_state()
