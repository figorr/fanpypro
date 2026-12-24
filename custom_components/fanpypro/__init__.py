import asyncio
import logging
import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MODE
from homeassistant.core import HomeAssistant

from .const import *

_LOGGER = logging.getLogger(__name__)

DOMAIN = "fanpypro"

PLATFORMS = ["select", "fan", "light", "button"]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {}

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    await _generate_scripts_yaml(hass)

    mode = entry.data.get(CONF_MODE, CONF_MODE_REMOTE)
    if mode == CONF_MODE_DIRECT:
        entity_fan = entry.data.get(CONF_ENTITY_FAN, "")
        prefix = entry.data.get(CONF_PREFIX, "ventilador")
        if entity_fan:

            async def _direct_timer_finished(event):
                entity_id = event.data.get("entity_id", "")
                if is_fan_timer(entity_id, prefix):
                    await hass.services.async_call(
                        "switch", "turn_off", {"entity_id": entity_fan}, blocking=True
                    )

            remove_listener = hass.bus.async_listen(
                "timer.finished", _direct_timer_finished
            )

            async def _direct_timer_stopped(event):
                if not is_timer_stop(event, prefix) or not hass.states.is_state(entity_fan, "on"):
                    return
                await asyncio.sleep(TIMER_SWITCH_GRACE)
                if not has_running_timer(hass, prefix):
                    await hass.services.async_call(
                        "switch", "turn_off", {"entity_id": entity_fan}, blocking=True
                    )

            async def _direct_fan_off(event):
                old, new = event.data.get("old_state"), event.data.get("new_state")
                if event.data.get("entity_id") != entity_fan or not old or not new:
                    return
                if old.state != "on" or new.state != "off":
                    return
                for state in hass.states.async_all():
                    if state.state in ("active", "paused") and is_fan_timer(state.entity_id, prefix):
                        await hass.services.async_call(
                            "timer", "cancel", {"entity_id": state.entity_id}, blocking=True
                        )

            entry.async_on_unload(
                hass.bus.async_listen("state_changed", _direct_timer_stopped)
            )
            entry.async_on_unload(
                hass.bus.async_listen("state_changed", _direct_fan_off)
            )
            hass.data[DOMAIN][entry.entry_id]["timer_listener"] = remove_listener

    if mode == CONF_MODE_REMOTE and not hass.data[DOMAIN].get("rf_listener_setup"):
        hass.data[DOMAIN]["rf_listener_setup"] = True

        async def _handle_rf_code(event) -> None:
            try:
                device = event.data.get("device", "")
                code = event.data.get("code", "")
                if not device or not code:
                    return

                zone = device.replace("gateway-", "", 1) if device.startswith("gateway-") else device
                cache = hass.data.get(DOMAIN, {}).get("codes_cache", {})
                zone_codes = cache.get(zone, {})

                for entry in hass.config_entries.async_entries(DOMAIN):
                    if entry.data.get(CONF_GATEWAY_ZONE) != zone:
                        continue
                    prefix = entry.data.get(CONF_PREFIX)
                    if not prefix:
                        continue
                    fan_codes = zone_codes.get(prefix, {})
                    matching_commands = _find_commands_by_code(fan_codes, code)
                    _LOGGER.info("RF event: code=%s zone=%s prefix=%s matches=%s", code, zone, prefix, matching_commands)
                    if not matching_commands:
                        continue

                    fan_entity = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("fan_entity")
                    if fan_entity:
                        await fan_entity.async_process_rf_command(matching_commands)

                    light_cmds = [c for c in matching_commands if c.startswith("luz_") or c.startswith("intensidad_")]
                    if light_cmds:
                        light_entity = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("light_entity")
                        if light_entity:
                            await light_entity.async_process_rf_command(light_cmds)
            except Exception as e:
                _LOGGER.warning("Error processing RF event: %s", e)

        hass.data[DOMAIN]["rf_listener"] = hass.bus.async_listen("esphome.fanpypro_rf_code", _handle_rf_code)
        await _load_and_cache_codes(hass)

    _LOGGER.info("Setup complete for entry %s", entry.entry_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    mode = entry.data.get(CONF_MODE, CONF_MODE_REMOTE)

    if mode == CONF_MODE_REMOTE:
        remaining_remote = [
            e for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id != entry.entry_id
            and e.data.get(CONF_MODE, CONF_MODE_REMOTE) == CONF_MODE_REMOTE
        ]
        if not remaining_remote:
            remove_listener_rf = hass.data[DOMAIN].pop("rf_listener", None)
            if remove_listener_rf:
                remove_listener_rf()
            hass.data[DOMAIN].pop("rf_listener_setup", None)

    remove_listener = hass.data[DOMAIN].get(entry.entry_id, {}).get("timer_listener")
    if remove_listener:
        remove_listener()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    prefix = entry.data.get(CONF_PREFIX, "ventilador")
    integration_dir = os.path.dirname(__file__)

    def _remove_file(filename):
        path = os.path.join(integration_dir, "generated", filename)
        if not os.path.exists(path):
            return
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        marker = f"# Prefix: {prefix}"
        if marker not in content:
            return
        lines = content.split("\n")
        result = []
        i = 0
        while i < len(lines):
            if lines[i].strip() == marker:
                i += 1
                while i < len(lines) and not lines[i].startswith("# Prefix:"):
                    i += 1
            else:
                result.append(lines[i])
                i += 1
        cleaned = "\n".join(result)
        if cleaned.strip():
            with open(path, "w", encoding="utf-8") as f:
                f.write(cleaned + "\n")
        else:
            os.remove(path)

    await hass.async_add_executor_job(_remove_file, "scripts.yaml")


def _load_codes(codes_dir: str, zone: str) -> dict | None:
    codes_path = os.path.join(codes_dir, f"gateway_{zone}_codes.yaml")
    if not os.path.exists(codes_path):
        return None
    import yaml
    with open(codes_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _get_raw_code(command_data):
    if isinstance(command_data, dict):
        return command_data.get("raw", command_data)
    return command_data


def _get_rc_code(command_data):
    if isinstance(command_data, dict):
        return command_data.get("code")
    return None


def _get_rc_protocol(command_data):
    if isinstance(command_data, dict):
        return command_data.get("protocol", 1)
    return 1


def _get_repeat(command_data, defaults):
    if isinstance(command_data, dict) and "repeat" in command_data:
        return command_data["repeat"]
    return defaults.get("repeat", DEFAULT_GATEWAY_REPEAT)


def _get_wait(command_data, defaults):
    if isinstance(command_data, dict) and "wait" in command_data:
        return command_data["wait"]
    return defaults.get("wait", DEFAULT_GATEWAY_WAIT_MS)


def _get_parity(command_data, defaults):
    if isinstance(command_data, dict) and "parity" in command_data:
        return command_data["parity"]
    return defaults.get("parity", PARITY_NONE)


def _get_parity_bits(command_data, defaults):
    if isinstance(command_data, dict) and "parity_bits" in command_data:
        return command_data["parity_bits"]
    return defaults.get("parity_bits")


def _append_parity(code: str, parity, parity_bits=None) -> str:
    """Rebuild the trailing parity bit that rc_switch receivers drop.

    Some remotes (e.g. Inspire 29-bit protocol-1 fans) send a 30-bit frame:
    20-bit address + 9-bit command + 1 parity bit. The receiver loses the
    parity pulse because it merges into the inter-frame gap, so captured
    codes are 29 bits long. The fan still expects that bit on replay.

    ``parity_bits`` limits the parity calculation to the last N bits of the
    code. For Inspire remotes use ``parity: odd`` with ``parity_bits: 9``:
    the 10-bit button field (9-bit command + parity bit) always has an odd
    number of ones. Without ``parity_bits`` the whole code is covered.
    """
    mode = str(parity or PARITY_NONE).lower()
    if mode == PARITY_NONE:
        return code
    if not code or mode not in (PARITY_EVEN, PARITY_ODD) or any(c not in "01" for c in code):
        _LOGGER.warning("Invalid parity setting '%s' for code '%s' - sending code unchanged", parity, code)
        return code

    covered = code
    if parity_bits is not None:
        try:
            bits = int(parity_bits)
        except (TypeError, ValueError):
            bits = 0
        if isinstance(parity_bits, bool) or bits < 1 or bits > len(code):
            _LOGGER.warning(
                "Invalid parity_bits '%s' for code '%s' - sending code unchanged",
                parity_bits, code,
            )
            return code
        covered = code[-bits:]

    odd_ones = covered.count("1") % 2 == 1
    if mode == PARITY_EVEN:
        bit = "1" if odd_ones else "0"
    else:
        bit = "0" if odd_ones else "1"
    return code + bit


def _build_frame(code: str, command_data, defaults, tx: dict) -> str:
    """Rebuild the frame to transmit from a captured code.

    ``prefix``/``suffix`` restore bits the receiver drops. Parity is computed
    on the captured code, before adding them.
    """
    parity = _get_parity(command_data, tx if "parity" in tx else defaults)
    parity_bits = _get_parity_bits(command_data, tx if "parity_bits" in tx else defaults)
    frame = _append_parity(code, parity, parity_bits)

    prefix = str(tx.get("prefix", ""))
    suffix = str(tx.get("suffix", ""))
    if any(c not in "01" for c in prefix + suffix):
        _LOGGER.warning("Invalid tx prefix/suffix '%s'/'%s' - ignoring them", prefix, suffix)
        return frame
    return prefix + frame + suffix


def _build_raw_pulses(frame: str, tx: dict) -> list[int] | None:
    """Convert a bit frame into raw timings (microseconds, negative = space).

    With ``stop`` the frame ends in an extra closing pulse followed by ``gap``;
    without it ``gap`` replaces the space of the last bit.
    """
    try:
        short = int(tx["short"])
        long = int(tx["long"])
        gap = int(tx["gap"])
        stop = int(tx.get("stop", 0))
    except (KeyError, TypeError, ValueError):
        return None
    if min(short, long, gap) <= 0 or stop < 0 or not frame or any(c not in "01" for c in frame):
        return None

    pulses = []
    for bit in frame:
        pulses += [long, -short] if bit == "1" else [short, -long]
    if stop:
        pulses += [stop, -gap]
    else:
        pulses[-1] = -gap
    return pulses


def _log_toggle_lights(zone: str, data: dict | None) -> None:
    """Log which fans use the same code for light on/off (toggle remotes)."""
    if not isinstance(data, dict):
        return
    for prefix, fan_codes in data.items():
        if not isinstance(fan_codes, dict):
            continue
        luz_on = fan_codes.get("luz_on")
        luz_off = fan_codes.get("luz_off")
        if not isinstance(luz_on, dict) or not isinstance(luz_off, dict):
            continue
        code_on = luz_on.get("code")
        if code_on and code_on == luz_off.get("code"):
            _LOGGER.info(
                "Light '%s' (%s) uses the same on/off code: toggle mode",
                prefix, zone,
            )


async def _load_and_cache_codes(hass: HomeAssistant) -> None:
    codes_dir = hass.config.path("custom_components", CODES_DIR)

    def _load():
        if not os.path.isdir(codes_dir):
            return None
        cache = {}
        for fname in os.listdir(codes_dir):
            if not fname.startswith("gateway_") or not fname.endswith("_codes.yaml"):
                continue
            zone = fname[len("gateway_"):-len("_codes.yaml")]
            path = os.path.join(codes_dir, fname)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    import yaml
                    data = yaml.safe_load(f)
                cache[zone] = data
                _log_toggle_lights(zone, data)
            except Exception as e:
                _LOGGER.warning("Failed to load codes for '%s': %s", zone, e)
        return cache

    cache = await hass.async_add_executor_job(_load)
    if cache is not None:
        hass.data.setdefault(DOMAIN, {})["codes_cache"] = cache


def _find_commands_by_code(fan_codes: dict, code: str) -> list[str]:
    matches = []
    # The event code from ESPHome arrives as decimal; also try binary conversion
    code_bin = None
    try:
        code_bin = bin(int(code))[2:]
    except (ValueError, TypeError):
        pass

    for cmd_key, cmd_data in fan_codes.items():
        if isinstance(cmd_key, bool):
            cmd_key = "on" if cmd_key else "off"
        cmd_key = str(cmd_key)
        if isinstance(cmd_data, dict):
            rc_code = cmd_data.get("code")
        else:
            continue
        if rc_code and (str(rc_code) == code or (code_bin and str(rc_code) == code_bin)):
            matches.append(cmd_key)
    return matches


async def _generate_scripts_yaml(hass: HomeAssistant) -> None:
    integration_dir = os.path.dirname(__file__)
    output_dir = os.path.join(integration_dir, "generated")
    os.makedirs(output_dir, exist_ok=True)
    scripts_path = os.path.join(output_dir, "scripts.yaml")

    entries = hass.config_entries.async_entries(DOMAIN)
    codes_dir = hass.config.path("custom_components", CODES_DIR)

    resolved_device_ids = {}
    for e in entries:
        d = e.data
        if d.get(CONF_MODE, CONF_MODE_REMOTE) == CONF_MODE_REMOTE and d.get(CONF_USE_BROADLINK, False):
            entity_id = d.get(CONF_BROADLINK_DEVICE_ID, "")
            if entity_id:
                ent_reg = hass.data['entity_registry']
                entry_er = ent_reg.async_get(entity_id)
                if entry_er and entry_er.device_id:
                    resolved_device_ids[e.entry_id] = entry_er.device_id

    def _write():
        blocks = []
        for e in entries:
            d = e.data
            mode = d.get(CONF_MODE, CONF_MODE_REMOTE)
            p = d.get(CONF_PREFIX, "ventilador")
            n = d.get(CONF_NAME, p)

            if mode == CONF_MODE_REMOTE:
                use_broadlink = d.get(CONF_USE_BROADLINK, False)
                if use_broadlink:
                    resolved_dev_id = resolved_device_ids.get(e.entry_id)
                    block = _build_broadlink_scripts_yaml(p, n, d, resolved_dev_id)
                else:
                    gateway_zone = d.get(CONF_GATEWAY_ZONE)
                    if gateway_zone:
                        block = _build_gateway_scripts_yaml(codes_dir, p, n, d)
                    else:
                        block = ""
            else:
                block = ""

            if block and block.strip():
                blocks.append(block)

        content = "\n\n".join(blocks)
        if content.strip():
            with open(scripts_path, "w", encoding="utf-8") as f:
                f.write(content + "\n")
        else:
            if os.path.exists(scripts_path):
                os.remove(scripts_path)

    await hass.async_add_executor_job(_write)

    _LOGGER.info("FanpyPro: regenerated scripts.yaml for all entries")


def _build_gateway_scripts_yaml(
    codes_dir: str, prefix: str, name: str, data: dict
) -> str:
    zone = data.get(CONF_GATEWAY_ZONE)
    if not zone:
        _LOGGER.warning("No gateway zone configured for '%s'", prefix)
        return ""

    codes = _load_codes(codes_dir, zone)
    if codes is None:
        _LOGGER.warning(
            "Codes file not found for gateway '%s'. Create gateway_%s_codes.yaml in fanpypro_codes/",
            zone, zone,
        )
        return ""

    device_name = codes.get("device")
    if not device_name:
        _LOGGER.warning(
            "Missing 'device' field in gateway_%s_codes.yaml", zone
        )
        return ""

    defaults = codes.get("defaults", {})
    fan_codes = codes.get(prefix)
    if fan_codes is None:
        _LOGGER.warning(
            "Prefix '%s' not found in gateway_%s_codes.yaml", prefix, zone
        )
        return ""

    lines = []
    lines.append(f"# Prefix: {prefix}")
    lines.append(f"# Name: {name}")
    lines.append(f"# Gateway: {zone} ({device_name})")
    lines.append("")

    ns = int(data.get(CONF_NUM_SPEEDS, 6))
    has_light = data.get(CONF_HAS_LIGHT, False)
    has_temp = data.get(CONF_HAS_LIGHT_TEMPERATURE, False)
    has_intensity = data.get(CONF_HAS_LIGHT_INTENSITY, False)

    commands = [
        ("power_on", f"{name} Power ON", "on"),
        ("power_off", f"{name} Power OFF", "off"),
    ]

    if has_light:
        commands.append(("luz_on", f"{name} Luz ON", "luz_on"))
        commands.append(("luz_off", f"{name} Luz OFF", "luz_off"))
        if has_temp:
            if data.get(CONF_HAS_LIGHT_TEMPERATURE_CALIDA, True):
                commands.append(("luz_calida", f"{name} Luz Cálida", "luz_calida"))
            if data.get(CONF_HAS_LIGHT_TEMPERATURE_NEUTRA, False):
                commands.append(("luz_neutra", f"{name} Luz Neutra", "luz_neutra"))
            if data.get(CONF_HAS_LIGHT_TEMPERATURE_FRIA, True):
                commands.append(("luz_fria", f"{name} Luz Fría", "luz_fria"))
        if has_intensity:
            commands.append(("intensidad_alta", f"{name} Intensidad Alta", "intensidad_alta"))
            commands.append(("intensidad_baja", f"{name} Intensidad Baja", "intensidad_baja"))

    if ns > 1:
        for i in range(1, ns + 1):
            cmd_alias = f"velocidad_{i}"
            cmd_name = f"velocidad{i}"
            commands.append((cmd_alias, f"{name} Velocidad {i}", cmd_name))

    device_service = device_name.replace("-", "_")

    for alias, display_name, cmd_key in commands:
        cmd_data = fan_codes.get(cmd_key)
        if cmd_data is None:
            _LOGGER.info(
                "Command '%s' not found for prefix '%s' in gateway '%s' — skipping",
                cmd_key, prefix, zone,
            )
            continue

        block = _generate_command_block(
            prefix, alias, display_name, cmd_key, cmd_data, defaults, device_service,
            fan_codes.get("tx"),
        )
        if block:
            lines.append(block)

    return "\n".join(lines)


def _generate_command_block(
    prefix: str, alias: str, display_name: str, cmd_key: str,
    cmd_data: dict, defaults: dict, device_service: str, tx: dict | None = None,
) -> str | None:
    tx = tx if isinstance(tx, dict) else {}
    repeat = _get_repeat(cmd_data, {**defaults, **tx})
    rc_code = _get_rc_code(cmd_data)
    raw = _get_raw_code(cmd_data)
    method = str(tx.get("method", "rc_switch")).lower()

    block = [f"{prefix}_{alias}:", "  sequence:"]

    if rc_code and method == "raw":
        pulses = _build_raw_pulses(_build_frame(str(rc_code), cmd_data, defaults, tx), tx)
        if pulses is None:
            _LOGGER.warning(
                "Invalid tx settings for '%s' (raw needs short, long and gap) — skipping '%s'",
                prefix, cmd_key,
            )
            return None
        block.append(f"  - action: esphome.{device_service}_transmit_raw")
        block.append("    data:")
        block.append(f"      raw_code: {pulses}")
        block.append(f"      repeat_times: {repeat}")
        # The inter-frame gap is already part of the pulses
        block.append("      wait_time_ms: 0")
    elif rc_code:
        if method != "rc_switch":
            _LOGGER.warning("Unknown tx method '%s' for '%s' — using rc_switch", method, prefix)
        protocol = _get_rc_protocol(cmd_data)
        tx_code = _build_frame(str(rc_code), cmd_data, defaults, tx)
        block.append(f"  - action: esphome.{device_service}_transmit_rc_switch")
        block.append("    data:")
        block.append(f"      code: '{tx_code}'")
        block.append(f"      repeat_times: {repeat}")
        block.append(f"      protocol: {protocol}")
    elif raw:
        wait = _get_wait(cmd_data, defaults)
        block.append(f"  - action: esphome.{device_service}_transmit_raw")
        block.append("    data:")
        block.append(f"      raw_code: {raw}")
        block.append(f"      repeat_times: {repeat}")
        block.append(f"      wait_time_ms: {wait}")
    else:
        _LOGGER.info("No code or raw for '%s' — skipping", cmd_key)
        return None

    block.append(f'  alias: "{display_name}"')
    block.append("  description: ''")
    block.append("")

    return "\n".join(block)


def _build_broadlink_scripts_yaml(
    prefix: str, name: str, data: dict, resolved_device_id: str | None = None,
) -> str:
    ns = int(data.get(CONF_NUM_SPEEDS, 6))
    has_light = data.get(CONF_HAS_LIGHT, False)
    has_temp = data.get(CONF_HAS_LIGHT_TEMPERATURE, False)
    has_intensity = data.get(CONF_HAS_LIGHT_INTENSITY, False)

    bd_id = data.get(CONF_BROADLINK_DEVICE_ID, "")
    rd = data.get(CONF_REMOTE_DEVICE, prefix)

    cmd_on = data.get(CONF_COMMAND_ON, DEFAULT_COMMAND_ON)
    cmd_off = data.get(CONF_COMMAND_OFF, DEFAULT_COMMAND_OFF)
    cmd_luz_on = data.get(CONF_COMMAND_LUZ_ON, DEFAULT_COMMAND_LUZ_ON)
    cmd_luz_off = data.get(CONF_COMMAND_LUZ_OFF, DEFAULT_COMMAND_LUZ_OFF)
    cmd_luz_calida = data.get(CONF_COMMAND_LUZ_CALIDA, DEFAULT_COMMAND_LUZ_CALIDA)
    cmd_luz_neutra = data.get(CONF_COMMAND_LUZ_NEUTRA, DEFAULT_COMMAND_LUZ_NEUTRA)
    cmd_luz_fria = data.get(CONF_COMMAND_LUZ_FRIA, DEFAULT_COMMAND_LUZ_FRIA)
    cmd_int_alta = data.get(CONF_COMMAND_INTENSIDAD_ALTA, DEFAULT_COMMAND_INTENSIDAD_ALTA)
    cmd_int_baja = data.get(CONF_COMMAND_INTENSIDAD_BAJA, DEFAULT_COMMAND_INTENSIDAD_BAJA)

    def _target_block():
        if resolved_device_id:
            return f"      device_id: {resolved_device_id}"
        if bd_id:
            return f"      entity_id: {bd_id}"
        return "      entity_id: YOUR_BROADLINK_ENTITY_ID"

    def _append_script(action_name, display_name, command):
        lines.append(f"{prefix}_{action_name}:")
        lines.append("  sequence:")
        lines.append("  - action: remote.send_command")
        lines.append("    metadata: {}")
        lines.append("    data:")
        lines.append("      num_repeats: 1")
        lines.append("      delay_secs: 0.4")
        lines.append("      hold_secs: 0")
        lines.append(f"      device: {rd}")
        lines.append(f"      command: '{command}'")
        lines.append("    target:")
        lines.append(_target_block())
        lines.append(f"  alias: \"{display_name}\"")
        lines.append("  description: ''")
        lines.append("")

    lines = []
    lines.append(f"# Prefix: {prefix}")
    lines.append(f"# Name: {name}")
    lines.append(f"# Device ID: {bd_id}")
    lines.append("")

    _append_script("power_on", f"{name} Power ON", cmd_on)
    _append_script("power_off", f"{name} Power OFF", cmd_off)

    if has_light:
        _append_script("luz_on", f"{name} Luz ON", cmd_luz_on)
        _append_script("luz_off", f"{name} Luz OFF", cmd_luz_off)

        if has_temp:
            if data.get(CONF_HAS_LIGHT_TEMPERATURE_CALIDA, True):
                _append_script("luz_calida", f"{name} Luz Cálida", cmd_luz_calida)
            if data.get(CONF_HAS_LIGHT_TEMPERATURE_NEUTRA, False):
                _append_script("luz_neutra", f"{name} Luz Neutra", cmd_luz_neutra)
            if data.get(CONF_HAS_LIGHT_TEMPERATURE_FRIA, True):
                _append_script("luz_fria", f"{name} Luz Fría", cmd_luz_fria)

        if has_intensity:
            _append_script("intensidad_alta", f"{name} Intensidad Alta", cmd_int_alta)
            _append_script("intensidad_baja", f"{name} Intensidad Baja", cmd_int_baja)

    if ns > 1:
        for i in range(1, ns + 1):
            key = f"{CONF_COMMAND_VELOCIDAD_PREFIX}_{i}"
            cmd = data.get(key, f"{DEFAULT_COMMAND_VELOCIDAD_PREFIX}{i}")
            _append_script(f"velocidad_{i}", f"{name} Velocidad {i}", cmd)

    return "\n".join(lines)
