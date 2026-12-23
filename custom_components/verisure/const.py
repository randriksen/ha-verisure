"""Constants for the Verisure integration."""

from datetime import timedelta
import logging

from homeassistant.components.alarm_control_panel import AlarmControlPanelState

DOMAIN = "verisure"

LOGGER = logging.getLogger(__package__)

CONF_GIID = "giid"
CONF_LOCK_CODE_DIGITS = "lock_code_digits"
CONF_LOCK_DEFAULT_CODE = "lock_default_code"

DEFAULT_SCAN_INTERVAL = timedelta(minutes=1)
DEFAULT_LOCK_CODE_DIGITS = 4

# Verisure sometimes refuses a valid session for a moment. Try this many times at
# startup before asking for a new sign-in. A wrong password is never retried.
STARTUP_LOGIN_ATTEMPTS = 3

# The alarm and locks have entities, so their events are left out
EVENT_CATEGORIES = [
    "INTRUSION",
    "FIRE",
    "SOS",
    "WATER",
    "ANIMAL",
    "TECHNICAL",
    "WARNING",
]

# How long door, window, climate and Ethernet readings stay valid when Verisure
# does not answer. The alarm, locks and plugs never show an old state.
STALE_DATA_LIMIT = timedelta(minutes=3)

BATTERY_SCAN_INTERVAL = timedelta(hours=6)
BATTERY_RETRY_INTERVAL = timedelta(minutes=30)

# vsure cookies are valid for ~15 minutes; refresh before expiry.
COOKIE_REFRESH_INTERVAL = timedelta(minutes=10)

# Exponential backoff when Verisure returns AUT_00021 / rate limits.
RATE_LIMIT_BACKOFF = (
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=30),
    timedelta(hours=1),
)

# Mapping of device types to a human readable name
DEVICE_TYPE_NAME = {
    "CAMERAPIR": "Camera detector",
    "CAMERAPIR2": "Camera detector",
    "KEYPAD": "Keypad",
    "WATER": "Water detector",
    "HOMEPAD1": "VoiceBox",
    "HUMIDITY1": "Climate sensor",
    "PIR2": "Camera detector",
    "SIREN1": "Siren",
    "SMARTCAMERA1": "SmartCam",
    "SMOKE2": "Smoke detector",
    "SMOKE3": "Smoke detector",
    "VOICEBOX1": "VoiceBox",
    "WATER1": "Water detector",
    "SMOKE": "Smoke detector",
    "SIREN": "Siren",
    "VOICEBOX": "VoiceBox",
}

ALARM_STATE_TO_HA = {
    "DISARMED": AlarmControlPanelState.DISARMED,
    "ARMED_HOME": AlarmControlPanelState.ARMED_HOME,
    "ARMED_AWAY": AlarmControlPanelState.ARMED_AWAY,
    "PENDING": AlarmControlPanelState.PENDING,
}
