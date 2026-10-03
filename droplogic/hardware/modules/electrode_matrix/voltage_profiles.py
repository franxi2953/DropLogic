DEFAULT_INITIAL_VOLTAGE_PROFILE = (60, 55, 0, 0, 55, 55, 55, 55, 55)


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
