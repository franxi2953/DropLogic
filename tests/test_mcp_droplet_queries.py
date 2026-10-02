import threading
import unittest
from types import SimpleNamespace

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime


class MCPDropletQueryTests(unittest.TestCase):
    def setUp(self):
        self.runtime = object.__new__(DropLogicMCPRuntime)
        self.runtime._lock = threading.RLock()
        self.runtime.to_jsonable = lambda value: value
        self.summary = {
            "total_droplets": 3,
            "active_droplet_ids": [2, 3],
            "has_plan": True,
            "droplets": [
                {"id": 1, "active": False, "name": "Input", "description": "DNA in TE.", "parent_ids": []},
                {"id": 2, "active": True, "name": "", "description": "", "parent_ids": [1]},
                {"id": 3, "active": True, "name": "Salt", "description": "NaCl source.", "parent_ids": []},
            ],
        }
        droplets = SimpleNamespace(get_droplets_summary=lambda: self.summary)
        self.runtime.require_advanced_drop = lambda: SimpleNamespace(droplets=droplets)

    def test_unfiltered_summary_remains_compatible(self):
        self.assertEqual(self.runtime.droplets_summary(), self.summary)

    def test_filter_by_id_and_active_status(self):
        result = self.runtime.droplets_summary(droplet_ids=[1, 2, 99], active_only=True)
        self.assertEqual([entry["id"] for entry in result["droplets"]], [2])
        self.assertEqual(result["returned_count"], 1)
        self.assertEqual(result["missing_droplet_ids"], [99])
        self.assertEqual(result["total_droplets"], 3)

    def test_single_record_includes_historical_metadata(self):
        self.assertEqual(self.runtime.droplet_info(1), self.summary["droplets"][0])
        with self.assertRaisesRegex(DropLogicMCPError, "Droplet 99 not found"):
            self.runtime.droplet_info(99)

    def test_ids_detail_keeps_complete_active_list_without_records(self):
        result = self.runtime.droplets_summary(active_only=True, detail="ids")
        self.assertEqual(result["droplet_ids"], [2, 3])
        self.assertEqual(result["active_droplet_ids"], [2, 3])
        self.assertNotIn("droplets", result)

    def test_rejects_invalid_ids(self):
        with self.assertRaisesRegex(DropLogicMCPError, "integer IDs"):
            self.runtime.droplets_summary(droplet_ids=[True])
        with self.assertRaisesRegex(DropLogicMCPError, "integer"):
            self.runtime.droplet_info(True)
        with self.assertRaisesRegex(DropLogicMCPError, "detail must"):
            self.runtime.droplets_summary(detail="unknown")


if __name__ == "__main__":
    unittest.main()
