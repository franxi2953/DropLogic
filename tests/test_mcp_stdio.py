from __future__ import annotations

import errno
import ast
import inspect
import json
import threading
import time
import textwrap
from pathlib import Path
from unittest import mock

from droplogic.mcp import server
from droplogic.mcp.runtime import DropLogicMCPRuntime


def test_native_stdout_redirect_allows_tool_when_stderr_handle_is_invalid() -> None:
    entered = False

    with (
        mock.patch.object(server.os, "dup", return_value=91),
        mock.patch.object(server.os, "dup2", side_effect=OSError(errno.EINVAL, "Invalid argument")),
        mock.patch.object(server.os, "close") as close,
        server._redirect_native_stdout_to_stderr(),
    ):
        entered = True

    assert entered is True
    close.assert_called_once_with(91)


def test_isometric_split_mcp_contract_exposes_forced_reshape() -> None:
    runtime_signature = inspect.signature(DropLogicMCPRuntime.plan_isometric_split)
    assert "force_isometric_shape" in runtime_signature.parameters
    assert runtime_signature.parameters["force_isometric_shape"].default is False

    server_source = inspect.getsource(server.build_server)
    assert "def plan_isometric_split(" in server_source
    assert "force_isometric_shape: bool = False" in server_source
    assert "steps item is one non-zero axis-aligned [row_delta, col_delta]" in server_source
    assert "not a pair of opposing child vectors" in server_source


def test_condensate_tool_and_guide_describe_fam_yolo_counting() -> None:
    source = ast.parse(textwrap.dedent(inspect.getsource(server.build_server)))
    tool = next(node for node in ast.walk(source)
                if isinstance(node, ast.FunctionDef) and node.name == "detect_condensates")
    description = ast.get_docstring(tool)
    assert all(term in description for term in ("YOLO", "FAM", "Brightfield", "RNA", "DNA", "count", "mock"))

    context_root = Path(server.__file__).parent / "context" / "boxmini"
    guide = (context_root / "agent-guide" / "10-imaging-light-vision.md").read_text(encoding="utf-8")
    assert all(term in guide for term in ("YOLO", "FAM", "Brightfield", "RNA", "DNA", "dark/black"))
    profile = json.loads((context_root / "protocols" / "capillary_velocity_ivt.json").read_text(encoding="utf-8"))
    assert profile["detect_condensates"]["requires_fam_imaging"] is True


def test_runtime_calls_are_serialized_across_threads() -> None:
    state_lock = threading.Lock()
    state = {"active": 0, "max_active": 0}
    barrier = threading.Barrier(3)

    def tool() -> None:
        with state_lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        time.sleep(0.03)
        with state_lock:
            state["active"] -= 1

    def worker() -> None:
        barrier.wait()
        server._runtime_call(tool)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=1.0)

    assert all(not thread.is_alive() for thread in threads)
    assert state["max_active"] == 1


def test_queued_stage_move_skips_front_panel_lifecycle() -> None:
    class Runtime:
        def __init__(self):
            self.hooks = []

        def on_tool_start(self, name):
            self.hooks.append(("start", name))

        def on_tool_success(self, name):
            self.hooks.append(("success", name))

        def move_stage(self, **kwargs):
            return kwargs

    runtime = Runtime()
    result = server._runtime_call(
        runtime.move_stage,
        wait_for_queue=False,
        wait_for_completion=False,
        _skip_lifecycle_hooks=True,
    )
    assert result["wait_for_queue"] is False
    assert result["wait_for_completion"] is False
    assert result["runtime_timing"]["lock_wait_ms"] >= 0
    assert result["runtime_timing"]["call_ms"] >= 0
    assert runtime.hooks == []
