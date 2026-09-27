import json
from pathlib import Path


def test_default_cartridge_has_six_requested_injection_regions():
    path = Path(__file__).resolve().parents[1] / "droplogic/mcp/context/boxmini/cartridge.default.json"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    assert cartridge["matrix"] == {"rows": 128, "columns": 128}

    regions = {
        hole["id"]: (hole["side"], hole["electrode_region"]["columns"], hole["electrode_region"]["rows"])
        for hole in cartridge["input_holes"]
    }
    assert regions == {
        "left_upper": ("left", [0, 3], [40, 45]),
        "left_middle": ("left", [0, 3], [80, 85]),
        "left_lower": ("left", [0, 3], [122, 127]),
        "right_upper": ("right", [122, 127], [1, 6]),
        "right_middle": ("right", [122, 127], [40, 45]),
        "right_lower": ("right", [122, 127], [80, 85]),
    }
    assert all(hole["role"] == "manual_injection" for hole in cartridge["input_holes"])
