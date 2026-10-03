import json
from pathlib import Path

from droplogic.hardware.modules.electrode_matrix.voltage_profiles import (
    resolve_initial_voltage_profile,
)


def test_active_matrix_startup_disables_v3_and_v4():
    config_path = Path(__file__).resolve().parents[1] / "config.json"
    matrix_config = json.loads(config_path.read_text(encoding="utf-8"))["electrode_matrix"]

    expected = [60, 55, 0, 0, 55, 55, 55, 55, 55]
    assert resolve_initial_voltage_profile({}) == expected
    assert resolve_initial_voltage_profile(matrix_config) == expected
