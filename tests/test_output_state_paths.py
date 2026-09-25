import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from droplogic import configure_output_paths, output_paths
from droplogic.utils.advanced_drop.checkpoint import read_checkpoint, write_checkpoint
from droplogic.utils.advanced_drop.experiment_state import LatestExperiment


class OutputStatePathsTests(unittest.TestCase):
    def test_latest_experiment_and_export_use_configured_destinations(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(output_paths, "_overrides", {}), patch.object(output_paths, "_loaded_config", None), patch.dict(os.environ, {k: v for k, v in os.environ.items() if not k.startswith("DROPLOGIC_")}, clear=True):
            root = Path(temp).resolve()
            config = root / "calibration/config.json"
            self.assertEqual(LatestExperiment(config).path, str(config.with_name("config.experiment.json.gz")))
            configure_output_paths(root=root / "data")
            try:
                state = LatestExperiment(config)
                self.assertEqual(Path(state.path).parent, root / "data/runtime")
                payload = {"format": "droplogic-runtime", "version": 1, "created_at": "now", "system_name": "simulator", "executor": {"state": {"current_frame": 3}}, "droplets": [], "plan": {"frame_count": 4}}
                write_checkpoint(state.path, payload)
                reloaded = LatestExperiment(config)
                self.assertTrue(reloaded.restore_required)
                self.assertEqual(reloaded.status()["next_frame"], 3)
                self.assertFalse(LatestExperiment(root / "another/config.json").restore_required)
                path = write_checkpoint("export.json.gz", payload)
                self.assertEqual(Path(path), root / "data/captures/plans/export.json.gz")
                self.assertEqual(read_checkpoint("export.json.gz"), payload)
            finally:
                output_paths._overrides.clear()
                from droplogic.utils.logging_config import reconfigure_output_logging
                reconfigure_output_logging()
