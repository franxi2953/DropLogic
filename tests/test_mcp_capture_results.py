import copy
import unittest

from droplogic.mcp.tool_results import capture_result_for_agent


class AgentCaptureResultTests(unittest.TestCase):
    def test_retains_all_image_identities_without_copying_audit_details(self):
        result = {
            "ok": True, "metadata_path": "experiment/metadata.json", "errors": [],
            "channels": [{"channel": "FAM", "gain": 12}],
            "metadata": {"large_user_audit_record": "x" * 10000},
            "captures": [
                {"droplet_id": i, "moved": True, "errors": [],
                 "stage_arrival": {"actual": {"X": i}, "settled_unix": 123},
                 "captures": [
                     {"channel": channel, "path": f"experiment/{i}-{channel}.png",
                      "acquisition": {"frame_number": i, "discarded_frames": 1},
                      "profile": {"exposure_time": 5000000},
                      "settings_snapshot": {"camera": {"gain": 12}}}
                     for channel in ("FAM", "Brightfield")]}
                for i in range(20)]}
        original = copy.deepcopy(result)
        summary = capture_result_for_agent(result)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["metadata_path"], result["metadata_path"])
        images = [(d["droplet_id"], c["channel"], c["path"])
                  for d in summary["captures"] for c in d["captures"]]
        self.assertEqual(len(images), 40)
        for droplet in summary["captures"]:
            self.assertNotIn("stage_arrival", droplet)
            for capture in droplet["captures"]:
                self.assertEqual(set(capture), {"channel", "path"})
        self.assertNotIn("metadata", summary)
        self.assertNotIn("channels", summary)
        self.assertEqual(result, original)

    def test_preserves_failure_reason_and_retry_instructions(self):
        error = {"droplet_id": 7, "channel": "FAM",
                 "error": "Position not reached; check the stage and retry capture_droplet_images for droplet 7."}
        result = {"ok": False, "metadata_path": "metadata.json", "errors": [error],
                  "captures": [{"droplet_id": 7, "moved": False,
                                "captures": [], "errors": [error]}]}
        summary = capture_result_for_agent(result)
        self.assertFalse(summary["ok"])
        self.assertEqual(summary["errors"], [error])
        self.assertEqual(summary["captures"][0]["errors"], [error])


if __name__ == "__main__":
    unittest.main()
