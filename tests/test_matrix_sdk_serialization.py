import importlib.util
from pathlib import Path
import threading
from unittest.mock import Mock, patch

import pytest


@pytest.mark.parametrize("writer", ["voltage", "electrodes"])
def test_voltage_telemetry_waits_for_sdk_write(writer):
    # Bind only an SDK double; no native library or board is opened.
    source = Path(__file__).parents[1] / "droplogic/hardware/modules/electrode_matrix/versions/DMLite.py"
    name = "droplogic.hardware.modules.electrode_matrix.versions._sdk_serialization_test"
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    sdk = Mock()
    with patch("droplogic.utils.native_runtime.resolve_dll", return_value=str(source)), patch("ctypes.CDLL", return_value=sdk):
        spec.loader.exec_module(module)
    board = module.DMLite.__new__(module.DMLite)
    board.rows = board.columns = 8
    board.debug = False
    writing = threading.Event()
    release = threading.Event()
    reading = threading.Event()
    attempting_read = threading.Event()
    failures = []

    def write(*args):
        writing.set()
        assert release.wait(2)
        return 0

    def read(*args):
        reading.set()
        return 0

    sdk.SetVolt.side_effect = write
    sdk.ActivateElec.side_effect = write
    sdk.InquireVolt.side_effect = read

    def invoke(function):
        try:
            function()
        except Exception as exc:
            failures.append(exc)

    write_call = (lambda: board.set_voltage([60] * 9)) if writer == "voltage" else (lambda: board._activate_drops([]))
    write_thread = threading.Thread(target=invoke, args=(write_call,))

    def read_call():
        attempting_read.set()
        board._query_voltage_once()

    read_thread = threading.Thread(target=invoke, args=(read_call,))
    write_thread.start()
    try:
        assert writing.wait(1)
        read_thread.start()
        assert attempting_read.wait(1)
        assert not reading.wait(0.05)
    finally:
        release.set()
        write_thread.join(2)
        if read_thread.ident is not None:
            read_thread.join(2)
    assert reading.is_set()
    assert not write_thread.is_alive() and not read_thread.is_alive()
    assert not failures
