"""Exercise the dashboard's live-preset MCP route without opening hardware."""
import asyncio
import copy
import json
from threading import RLock
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest

from droplogic.base import DropSystem
from droplogic.mcp.runtime import DropLogicMCPRuntime
from droplogic.mcp.server import build_server


@pytest.fixture
def loaded(tmp_path):
    path = tmp_path / "config.json"
    system = SimpleNamespace(
        _state_file=str(path), _state_lock=RLock(),
        state={
            "presets": {"imaging": {"microscope_brightfield": {
                "channel": "Brightfield",
                "microscope_settings": {"exposure_time": 12000},
                "light_settings": {"coaxial_intensity": 30},
            }}},
            "light_settings": {"coaxial_intensity": 30},
            "electrode_matrix": {"matrix": [[1, 0], [0, 1]]},
        },
        advanced_drop=SimpleNamespace(plan=object(), droplets=object(), executor=object()),
        update_state=Mock(side_effect=AssertionError("must not command hardware")),
    )
    system._state = system.state
    system.refresh_presets = MethodType(DropSystem.refresh_presets, system)
    runtime = DropLogicMCPRuntime.__new__(DropLogicMCPRuntime)
    runtime.require_system = lambda: system
    runtime.on_tool_start = Mock()
    runtime.on_tool_success = Mock()
    saved = copy.deepcopy(system.state)
    preset = saved["presets"]["imaging"]["microscope_brightfield"]
    preset["light_settings"]["coaxial_intensity"] = 6
    preset["microscope_settings"]["exposure_time"] = 100000
    path.write_text(json.dumps(saved))
    return runtime, system, path


def test_dashboard_reload_route_updates_next_capture_profile_only(loaded):
    runtime, system, _ = loaded
    before = copy.deepcopy(system.state)
    advanced = system.advanced_drop
    assert runtime._resolve_microscope_imaging_profile("Brightfield")["coaxial_intensity"] == 30

    server = build_server(runtime)
    result = asyncio.run(server.call_tool("reload_presets", {}))
    # Test the actual MCP response consumed by the dashboard, not only the method.
    content = result.content if hasattr(result, "content") else result[0] if isinstance(result, tuple) else result
    assert json.loads(content[0].text)["ok"] is True
    profile = runtime._resolve_microscope_imaging_profile("Brightfield")
    assert profile["coaxial_intensity"] == 6
    assert profile["exposure_time"] == 100000
    assert system.state["light_settings"] == before["light_settings"]
    assert system.state["electrode_matrix"] == before["electrode_matrix"]
    assert system.advanced_drop is advanced
    system.update_state.assert_not_called()
    # Explicit overrides retain their documented precedence.
    assert runtime._resolve_microscope_imaging_profile(
        "Brightfield", overrides={"coaxial_intensity": 10}
    )["coaxial_intensity"] == 10


@pytest.mark.parametrize("bad_file", ["{invalid json", '{"presets": []}'])
def test_bad_preset_file_does_not_replace_live_state(loaded, bad_file):
    runtime, system, path = loaded
    before = copy.deepcopy(system.state)
    path.write_text(bad_file)
    with pytest.raises(ValueError):
        runtime.reload_presets()
    assert system.state == before
    system.update_state.assert_not_called()
