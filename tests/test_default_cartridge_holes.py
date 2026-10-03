import json
from pathlib import Path


def test_default_cartridge_has_four_right_edge_injection_regions():
    path = Path(__file__).resolve().parents[1] / "droplogic/mcp/context/boxmini/cartridge.default.json"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    assert cartridge["matrix"] == {"rows": 128, "columns": 128}

    regions = {
        hole["id"]: (hole["side"], hole["electrode_region"]["columns"], hole["electrode_region"]["rows"])
        for hole in cartridge["input_holes"]
    }
    assert regions == {
        "right_22_26": ("right", [127, 127], [22, 26]),
        "right_48_53": ("right", [127, 127], [48, 53]),
        "right_73_77": ("right", [127, 127], [73, 77]),
        "right_99_105": ("right", [127, 127], [99, 105]),
    }
    assert all(hole["role"] == "manual_injection" for hole in cartridge["input_holes"])
