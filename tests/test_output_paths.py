import logging
import os
from pathlib import Path
import tempfile
import unittest
import sys
from unittest.mock import patch

from droplogic import configure_output_paths, get_output_paths
from droplogic import output_paths
from droplogic.output_paths import output_path, runtime_state_path


class OutputPathsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from droplogic.utils.logging_config import reconfigure_output_logging
        self.addCleanup(reconfigure_output_logging)
        self.root = Path(self.temp.name).resolve()
        for patcher in (patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("DROPLOGIC_")}, clear=True),
                        patch.object(output_paths, "_overrides", {}),
                        patch.object(output_paths, "_loaded_config", None),
                        patch.object(output_paths, "_default_run_id", None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_default_run_groups_captures_and_logs_without_creating_directories(self):
        documents = self.root / "Documentos"
        with patch.object(output_paths, "user_documents_path", return_value=documents), \
                patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "appdata")}):
            paths = get_output_paths()
            self.assertEqual(paths, get_output_paths())
            self.assertEqual(paths["root"].parent, documents / "DropLogic/Runs")
            self.assertRegex(paths["root"].name, r"^\d{8}T\d{6}Z_[0-9a-f]{8}$")
            self.assertEqual(paths["captures"], paths["root"] / "captures")
            self.assertEqual(paths["logs"], paths["root"] / "logs")
            self.assertEqual(output_paths.default_log_file(), paths["logs"] / "droplogic_debug.log")
            self.assertFalse(documents.exists())

    def test_new_run_identity_uses_a_separate_directory(self):
        with patch.object(output_paths, "user_documents_path", return_value=self.root):
            first = get_output_paths()["root"]
            output_paths._default_run_id = None
            second = get_output_paths()["root"]
        self.assertNotEqual(first, second)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux XDG documents configuration")
    def test_default_run_respects_linux_documents_location(self):
        documents = self.root / "Mis documentos"
        (self.root / "user-dirs.dirs").write_text(f'XDG_DOCUMENTS_DIR="{documents}"\n')
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root)}):
            # A desktop may also expose an explicit override in the environment.
            os.environ.pop("XDG_DOCUMENTS_DIR", None)
            paths = get_output_paths()
        self.assertEqual(paths["root"].parent, documents / "DropLogic/Runs")

    def test_explicit_destinations_take_priority_over_default_runs(self):
        with patch.object(output_paths, "user_documents_path", return_value=self.root / "Documents"), \
                patch.dict(os.environ, {"DROPLOGIC_LOG_DIR": str(self.root / "custom-logs")}):
            paths = get_output_paths()
            self.assertEqual(paths["logs"], self.root / "custom-logs")
            self.assertEqual(paths["captures"], paths["root"] / "captures")
            configured = configure_output_paths(root=self.root / "chosen-run")
            self.assertEqual(configured["root"], self.root / "chosen-run")
            self.assertEqual(configured["logs"], self.root / "chosen-run/logs")
            self.assertEqual(configured["captures"], self.root / "chosen-run/captures")

    def test_toml_and_python_override_resolve_without_chdir(self):
        config = self.root / "config.toml"
        config.write_text('[paths.droplogic]\nroot="data"\ncaptures="images"\n')
        paths = configure_output_paths(config_file=config, logs=self.root / "custom-logs")
        self.assertEqual(paths["captures"], self.root / "images")
        self.assertEqual(paths["runtime"], self.root / "data/runtime")
        self.assertEqual(paths["logs"], self.root / "custom-logs")
        self.assertEqual(output_path("recordings", "movie.mp4"), self.root / "images/recordings/movie.mp4")
        self.assertEqual(output_path("captures", self.root / "chosen.png"), self.root / "chosen.png")
        with self.assertRaisesRegex(ValueError, "remain inside"):
            output_path("captures", "../escape.png")

    def test_env_config_for_child_process_and_unknown_key(self):
        config = self.root / "config.toml"
        config.write_text('[paths.droplogic]\nroot="data"\n')
        with patch.dict(os.environ, {"DROPLOGIC_OUTPUT_CONFIG": str(config)}):
            self.assertEqual(get_output_paths()["captures"], self.root / "data/captures")
        config.write_text('[paths.droplogic]\ncaputres="typo"\n')
        with self.assertRaisesRegex(ValueError, "caputres"):
            configure_output_paths(config_file=config)

    def test_runtime_state_legacy_and_new_configs_do_not_collide(self):
        config = self.root / "a/config.json"
        self.assertEqual(runtime_state_path(config), str(self.root / "a/config.runtime-state.json"))
        configure_output_paths(root=self.root / "data")
        first = Path(runtime_state_path(config))
        second = Path(runtime_state_path(self.root / "b/config.json"))
        self.assertEqual(first.parent, self.root / "data/runtime")
        self.assertNotEqual(first, second)

    def test_managed_logger_reopens_in_new_folder(self):
        from droplogic.utils.logging_config import setup_droplogic_logger
        configure_output_paths(root=self.root / "first")
        logger = setup_droplogic_logger("droplogic.output_path_test", console_output=False)
        try:
            logger.info("before")
            configure_output_paths(root=self.root / "second")
            logger.info("after")
            self.assertIn("before", (self.root / "first/logs/droplogic_debug.log").read_text())
            self.assertNotIn("after", (self.root / "first/logs/droplogic_debug.log").read_text())
            self.assertIn("after", (self.root / "second/logs/droplogic_debug.log").read_text())
        finally:
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()

    def test_library_and_mcp_outputs_use_configured_roots_without_hardware(self):
        configure_output_paths(root=self.root / "data")
        from droplogic.mcp.runtime import DropLogicMCPRuntime
        from droplogic.utils.recording import SegmentedVideoWriter
        from droplogic.utils.advanced_drop.plan_executor import PlanExecutor
        from droplogic.utils.visualizer.visualizer import MatrixVisualizer
        import numpy as np
        with patch.object(DropLogicMCPRuntime, "_build_front_panel_service", return_value=None):
            runtime = DropLogicMCPRuntime()
        folder = Path(runtime._new_capture_directory("melting_curves"))
        self.assertEqual(folder.parent, self.root / "data/captures/melting_curves")
        self.assertEqual(Path(runtime.snapshots_dir), self.root / "data/captures/visualizer_snapshots")
        writer = SegmentedVideoWriter("test")
        writer.configure("movie.mp4", 2)
        self.assertEqual(Path(writer.filename), self.root / "data/captures/recordings/movie.mp4")
        executor = object.__new__(PlanExecutor)
        executor.stop = lambda: None
        self.assertEqual(executor._normalize_save_paths("plan.pkl"), [str(self.root / "data/captures/plans/plan.pkl")])
        visualizer = object.__new__(MatrixVisualizer)
        visualizer.get_snapshot_frame = lambda: np.zeros((4, 4, 3), dtype=np.uint8)
        self.assertTrue(visualizer.save_snapshot("matrix.png"))
        self.assertTrue((self.root / "data/captures/snapshots/matrix.png").is_file())

    def test_mcp_can_switch_run_outputs_without_reloading_hardware(self):
        from droplogic.mcp.runtime import DropLogicMCPRuntime
        with patch.object(DropLogicMCPRuntime, "_build_front_panel_service", return_value=None):
            runtime = DropLogicMCPRuntime()
        sentinel = object()
        runtime.system = sentinel
        result = runtime.configure_run_output(str(self.root / "run-a/captures"), str(self.root / "run-a/logs"))
        self.assertTrue(result["ok"])
        self.assertIs(runtime.system, sentinel)
        self.assertEqual(Path(runtime.capture_root), self.root / "run-a/captures")
        self.assertEqual(Path(runtime.snapshots_dir), self.root / "run-a/captures/visualizer_snapshots")
        runtime.configure_run_output(str(self.root / "run-b/captures"), str(self.root / "run-b/logs"))
        self.assertEqual(Path(runtime._new_capture_directory("melting_curves")).parent,
                         self.root / "run-b/captures/melting_curves")

    def test_run_switch_preserves_hardware_recovery_store(self):
        from droplogic.mcp.runtime import DropLogicMCPRuntime
        configure_output_paths(root=self.root / "run-a", runtime=self.root / "shared-runtime")
        recovery_path = runtime_state_path(self.root / "config.json")
        with patch.object(DropLogicMCPRuntime, "_build_front_panel_service", return_value=None):
            runtime = DropLogicMCPRuntime()
        runtime.configure_run_output(str(self.root / "run-b/captures"), str(self.root / "run-b/logs"))
        self.assertEqual(get_output_paths()["root"], self.root / "run-b")
        self.assertEqual(runtime_state_path(self.root / "config.json"), recovery_path)


if __name__ == "__main__":
    unittest.main()
