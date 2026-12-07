import time


# The BoxMini controller exposes four usable voltage channels.  The native
# SDK accepts nine arguments for compatibility, but channels 5-9 are not
# present on this matrix and must remain zero or SetVolt/InquireVolt fails.
DEFAULT_INITIAL_VOLTAGE_PROFILE = (60, 55, 0, 0, 0, 0, 0, 0, 0)
VOLTAGE_TOLERANCE = 3
# Movement must start only after RunVoltage is confirmed within this tighter window.
EXECUTION_VOLTAGE_TOLERANCE = 2
# The controller can need several seconds to settle after a SetVolt command.
# A profile is written once per 15-second confirmation window for at most 60 s.
VOLTAGE_RETRY_DELAYS = (1.0, 5.0, 10.0)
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


def enforce_voltage_profile(command, readback, values, *, name, attempts=None,
                            tolerance=VOLTAGE_TOLERANCE, settle_seconds=0.5,
                            retry_delays=VOLTAGE_RETRY_DELAYS,
                            attempt_window_seconds=15.0,
                            total_timeout_seconds=60.0,
                            poll_seconds=0.25):
    """Send a full profile and confirm hardware readback before returning.

    Each SetVolt command gets a 15-second window of repeated readback checks.
    If the target is not reached, the profile is written again and another
    window starts, up to a 60-second total timeout. Supply a single-attempt
    readback so SDK retries do not nest inside this schedule. ``attempts`` and
    ``retry_delays`` remain accepted for compatibility; the time windows are
    authoritative.
    """
    del retry_delays
    attempt_window_seconds = max(0.1, float(attempt_window_seconds))
    total_timeout_seconds = max(attempt_window_seconds, float(total_timeout_seconds))
    poll_seconds = max(0.05, float(poll_seconds))
    expected = list(values)
    last_observed = None
    last_error = None
    started_at = time.monotonic()
    attempt = 0
    while time.monotonic() - started_at < total_timeout_seconds:
        attempt += 1
        try:
            command(expected)
            time.sleep(settle_seconds)
            window_end = min(
                started_at + total_timeout_seconds,
                time.monotonic() + attempt_window_seconds,
            )
            while time.monotonic() < window_end:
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
                remaining = window_end - time.monotonic()
                if remaining > 0:
                    time.sleep(min(poll_seconds, remaining))
        except Exception as exc:
            last_error = exc
    raise RuntimeError(
        f"Voltage alarm: {name} did not reach target within {total_timeout_seconds:g} seconds "
        f"after {attempt} writes; "
        f"expected={expected}, observed={last_observed}, tolerance=+/-{tolerance} V, "
        f"last_error={last_error}"
    )


def query_voltage_with_retries(readback, *, attempts=None,
                               retry_delays=VOLTAGE_RETRY_DELAYS):
    """Read the complete voltage profile, retrying transient SDK read failures.

    DMLite's ``InquireVolt`` can return a transient negative status. A retry
    is safe because this operation is read-only; a persistent failure is raised so
    callers cannot continue with an assumed or stale profile.
    """
    retry_delays = tuple(max(0.0, float(delay)) for delay in retry_delays)
    if attempts is None:
        attempts = len(retry_delays) + 1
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
            if attempt + 1 < attempts and retry_delays:
                delay_index = min(attempt, len(retry_delays) - 1)
                time.sleep(retry_delays[delay_index])
    raise last_error
