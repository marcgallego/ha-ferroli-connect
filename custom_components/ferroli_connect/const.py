"""Constants for the Ferroli CONNECT integration."""

DOMAIN = "ferroli_connect"

# Values taken from the official Ferroli CONNECT Android app (Topband cloud, EU).
BASE_URL = "https://eu-api.topband-cloud.com/"
APP_SLUG = "d970e7bd-35f6-46ee-8943-c32c77bc67aa"
APP_PREFIX = "apps/topiot_ferroli_temperature_controller"

SCAN_INTERVAL_SECONDS = 60
# While the MQTT connection is up the boxes push changes, so poll much less often.
PUSH_SCAN_INTERVAL_SECONDS = 600

# Seconds between two MQTT commands; the WiFi box drops packets sent closer together.
MIN_SEND_INTERVAL = 5.0

# Thermostat work modes (message flag 0x100F)
MODE_AUTO = 0
MODE_MANUAL = 1
MODE_HOLIDAY = 2
MODE_PARTY = 3
MODE_OFF = 4

# Firmware versions (hex) >= this use "manual temp" instead of "comfort temp"
NEW_WIFI_VERSION = 42

# Renew the cloud token (valid 30 days) when less than this is left (seconds)
TOKEN_REFRESH_MARGIN = 7 * 24 * 3600
CONF_TOKEN = "token"

# Home/Away assist (options)
CONF_PRESENCE = "presence_entities"
CONF_NIGHT_TEMP = "night_temperature"
CONF_AWAY_DELAY = "away_delay"
DEFAULT_NIGHT_TEMP = 17.0
DEFAULT_AWAY_DELAY = 10  # minutes

# Schedule run by Home Assistant (options): a schedule helper and the outside temperature
CONF_SCHEDULE = "schedule_entity"
CONF_OUTSIDE = "outside_entity"
DEFAULT_COMFORT_TEMP = 20.5

# Sleep: a phone's sleep/focus/airplane mode lowers heating to the night temperature
CONF_SLEEP = "sleep_entities"
CONF_SLEEP_AFTER = "sleep_after"
DEFAULT_SLEEP_AFTER = "22:00:00"

# Alerts: notify services (phones) to send them to, besides Home Assistant's notifications
CONF_NOTIFY = "notify_services"

# Heating water from the outside temperature (weather compensation)
CONF_WATER_AUTO = "water_auto"
CONF_WATER_MIN = "water_min"
CONF_WATER_MAX = "water_max"
DEFAULT_WATER_MIN = 40
DEFAULT_WATER_MAX = 60
