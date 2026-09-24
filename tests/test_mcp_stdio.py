from __future__ import annotations

import errno
import inspect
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
