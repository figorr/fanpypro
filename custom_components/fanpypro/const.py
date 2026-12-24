import re

DOMAIN = "fanpypro"

CONF_MODE = "mode"
CONF_NAME = "name"
CONF_PREFIX = "prefix"
CONF_AREA = "area"

CONF_MODE_REMOTE = "remote"
CONF_MODE_DIRECT = "direct"
CONF_ENTITY_PREFIX = "fanpypro"

CONF_ENTITY_FAN = "entity_fan"
CONF_ENTITY_LIGHT = "entity_light"

CONF_HAS_LIGHT = "has_light"
CONF_HAS_LIGHT_TEMPERATURE = "has_light_temperature"
CONF_HAS_LIGHT_TEMPERATURE_CALIDA = "has_light_temperature_calida"
CONF_HAS_LIGHT_TEMPERATURE_NEUTRA = "has_light_temperature_neutra"
CONF_HAS_LIGHT_TEMPERATURE_FRIA = "has_light_temperature_fria"
CONF_HAS_LIGHT_INTENSITY = "has_light_intensity"
CONF_NUM_TIMERS = "num_timers"
CONF_NUM_SPEEDS = "num_speeds"

CONF_FAN_NUMBER = "fan_number"

CONF_GATEWAY_ZONE = "gateway_zone"

CONF_USE_BROADLINK = "use_broadlink"
CONF_BROADLINK_DEVICE_ID = "broadlink_device_id"
CONF_REMOTE_DEVICE = "remote_device"

CONF_COMMAND_ON = "command_on"
CONF_COMMAND_OFF = "command_off"
CONF_COMMAND_LUZ_ON = "command_luz_on"
CONF_COMMAND_LUZ_OFF = "command_luz_off"
CONF_COMMAND_LUZ_CALIDA = "command_luz_calida"
CONF_COMMAND_LUZ_NEUTRA = "command_luz_neutra"
CONF_COMMAND_LUZ_FRIA = "command_luz_fria"
CONF_COMMAND_INTENSIDAD_ALTA = "command_intensidad_alta"
CONF_COMMAND_INTENSIDAD_BAJA = "command_intensidad_baja"
CONF_COMMAND_VELOCIDAD_PREFIX = "command_velocidad"

DEFAULT_COMMAND_ON = "on"
DEFAULT_COMMAND_OFF = "off"
DEFAULT_COMMAND_LUZ_ON = "luz"
DEFAULT_COMMAND_LUZ_OFF = "luz"
DEFAULT_COMMAND_LUZ_CALIDA = "luz_calida"
DEFAULT_COMMAND_LUZ_NEUTRA = "luz_neutra"
DEFAULT_COMMAND_LUZ_FRIA = "luz_fria"
DEFAULT_COMMAND_INTENSIDAD_ALTA = "intensidad_alta"
DEFAULT_COMMAND_INTENSIDAD_BAJA = "intensidad_baja"
DEFAULT_COMMAND_VELOCIDAD_PREFIX = "velocidad"

MAX_SPEEDS = 10
MIN_SPEEDS = 1

# Directorio donde se guardan los archivos de códigos YAML
# Ruta: {config_dir}/custom_components/fanpypro_codes/
CODES_DIR = "fanpypro_codes"

# Valores por defecto para transmisión RF
DEFAULT_GATEWAY_REPEAT = 10
DEFAULT_GATEWAY_WAIT_MS = 4733

# Modos de paridad para códigos RC capturados sin el bit de paridad final.
# Algunos mandos (p. ej. Inspire) envían tramas de 30 bits: 20 de dirección,
# 9 de comando y 1 de paridad. El receptor rc_switch pierde el último bit
# al unirse su pulso con el hueco entre tramas, por lo que el código
# capturado tiene 29 bits y hay que reconstruir el bit de paridad al transmitir.
# En el protocolo Inspire los 10 bits de botón (9 de comando + paridad) tienen
# un número impar de unos.
PARITY_NONE = "none"
PARITY_EVEN = "even"
PARITY_ODD = "odd"

# Ventana de supresión de eco RF (segundos). Tras una transmisión de HA,
# se ignora cualquier código RF recibido dentro de esta ventana.
RF_ECHO_WINDOW = 2.0

# Tiempo de silencio RF (segundos) antes de aplicar un toggle de luz.
# Un mismo botón del mando puede generar varios eventos (repeticiones de trama);
# se espera a que el burst termine para conmutar una sola vez.
RF_TOGGLE_DEBOUNCE = 0.25
# Time to start another timer after cancelling one before the fan is switched off.
TIMER_SWITCH_GRACE = 1.0


def is_fan_timer(entity_id: str, prefix: str) -> bool:
    """Tell whether a timer belongs to this fan and not to a numbered sibling.

    "ventilador_salon" must not claim "timer.ventilador_salon_2_timer_1".
    """
    return (
        entity_id.startswith("timer.")
        and re.search(rf"{re.escape(prefix)}(?![a-z0-9])(?!_\d+_)", entity_id) is not None
    )


def is_timer_stop(event, prefix: str) -> bool:
    """Tell whether a state change is one of this fan's timers stopping."""
    old, new = event.data.get("old_state"), event.data.get("new_state")
    return (
        old is not None
        and new is not None
        and old.state in ("active", "paused")
        and new.state == "idle"
        and is_fan_timer(new.entity_id, prefix)
    )


def has_running_timer(hass, prefix: str) -> bool:
    return any(
        state.state in ("active", "paused") and is_fan_timer(state.entity_id, prefix)
        for state in hass.states.async_all()
    )
