import time


# The BoxMini controller exposes four usable voltage channels.  The native
# SDK accepts nine arguments for compatibility, but channels 5-9 are not
# present on this matrix and must remain zero or SetVolt/InquireVolt fails.
DEFAULT_INITIAL_VOLTAGE_PROFILE = (60, 55, 0, 0, 0, 0, 0, 0, 0)
VOLTAGE_TOLERANCE = 3
INQUIRE_VOLT_RETRIES = 3
INQUIRE_VOLT_RETRY_DELAY = 0.25
VOLTAGE_PRESET_ALIASES = {
    "SteelVoltage": "StillVoltage",
}


def canonical_voltage_preset_name(name):
    value = str(name or "").strip()
    return VOLTAGE_PRESET_ALIASES.get(value, value)


def with_v3_v4_off(voltage):
    """Keep the two unused matrix outputs off when applying a startup profile."""
    if isinstance(voltage, int):
        values = [voltage] * 9
    else:
        values = list(voltage)
        if len(values) == 4:
            values.extend([0] * 5)
        elif len(values) != 9:
            raise ValueError("Matrix voltage profile must have 4 or 9 channels")
    values[2:4] = [0, 0]
    values[4:] = [0] * 5
    return values


def default_initial_voltage_profile():
    return list(DEFAULT_INITIAL_VOLTAGE_PROFILE)


def resolve_initial_voltage_profile(config):
    config = config or {}
    initial_voltages = config.get("initial_voltages")
    if initial_voltages is not None:
        return with_v3_v4_off(initial_voltages)
    if "voltage" in config:
        value = int(config.get("voltage", DEFAULT_INITIAL_VOLTAGE_PROFILE[0]))
        return with_v3_v4_off(value)
    return default_initial_voltage_profile()


def preset_voltage_values(state, name):
    name = canonical_voltage_preset_name(name)
    presets = (state or {}).get("presets", {}).get("electrode_matrix", {})
    preset = presets.get(name)
    if not isinstance(preset, dict):
        run_values = resolve_initial_voltage_profile((state or {}).get("electrode_matrix", {}))
        defaults = {
            "RunVoltage": run_values,
            "StillVoltage": [40, 40] + run_values[2:],
            "VerifyVoltage": [20, 20] + run_values[2:],
        }
        if name in defaults:
            return defaults[name]
        raise ValueError(f"Missing voltage preset: presets.electrode_matrix.{name}")
    values = preset.get("values")
    if not isinstance(values, (list, tuple)) or len(values) != 9:
        raise ValueError(f"Voltage preset {name} must contain exactly nine values")
    if any(isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255 for value in values):
        raise ValueError(f"Voltage preset {name} values must be integers from 0 to 255")
    if name in {"RunVoltage", "StillVoltage", "VerifyVoltage"} and values[2:4] != [0, 0]:
        raise ValueError(f"Voltage preset {name} must keep V3 and V4 at 0 V")
    # Accept legacy nine-channel config files, but always emit the physical
    # four-channel BoxMini profile so unused SDK compatibility arguments stay 0.
    return with_v3_v4_off(values)


def enforce_voltage_profile(command, readback, values, *, name, attempts=3,
                            tolerance=VOLTAGE_TOLERANCE, settle_seconds=0.5,
                            poll_seconds=0.1, readback_timeout=2.0):
    """Send a full profile and confirm hardware readback before returning."""
    expected = list(values)
    last_observed = None
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            command(expected)
            time.sleep(settle_seconds)
            deadline = time.monotonic() + readback_timeout
            while True:
                try:
                    observed = list(readback())
                    if len(observed) != 9:
                        raise ValueError(f"Expected nine readback channels, got {len(observed)}")
                    last_observed = observed
                    if all(abs(int(actual) - target) <= tolerance
                           for actual, target in zip(observed, expected)):
                        return observed
                except Exception as exc:
                    last_error = exc
                if time.monotonic() >= deadline:
                    break
                time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))
        except Exception as exc:
            last_error = exc
    raise RuntimeError(
        f"Voltage alarm: {name} did not reach target after {attempts} attempts; "
        f"expected={expected}, observed={last_observed}, tolerance=+/-{tolerance} V, "
        f"last_error={last_error}"
    )


def query_voltage_with_retries(readback, *, attempts=INQUIRE_VOLT_RETRIES,
                               retry_delay=INQUIRE_VOLT_RETRY_DELAY):
    """Read the complete voltage profile, retrying transient SDK read failures.

    DMLite's ``InquireVolt`` occasionally returns a negative status while the
    controller is settling after a voltage command.  A retry is safe because
    this operation is read-only; a persistent failure is still raised so
    callers cannot continue with an assumed or stale profile.
    """
    attempts = max(1, int(attempts))
    last_error = None
    for attempt in range(attempts):
        try:
            observed = tuple(int(value) for value in readback())
            if len(observed) != 9:
                raise ValueError(
                    f"Expected nine readback channels, got {len(observed)}"
                )
            return observed
        except Exception as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(max(0.0, float(retry_delay)))
    raise last_error
