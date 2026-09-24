from __future__ import annotations

import errno
import inspect
import threading
import time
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
