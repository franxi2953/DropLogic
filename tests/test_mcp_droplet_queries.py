import json
import threading
import unittest
from types import SimpleNamespace

from droplogic.mcp.runtime import DropLogicMCPError, DropLogicMCPRuntime


class MCPDropletQueryTests(unittest.TestCase):
    def setUp(self):
        self.runtime = object.__new__(DropLogicMCPRuntime)
        self.runtime._lock = threading.RLock()
        def jsonable(value):
            if isinstance(value, dict):
                return {key: jsonable(item) for key, item in value.items()}
            if isinstance(value, (list, tuple, set)):
                return [jsonable(item) for item in value]
            return value
        self.runtime.to_jsonable = jsonable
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

    def test_unfiltered_summary_is_compact_and_points_to_selected_details(self):
        result = self.runtime.droplets_summary()
        self.assertEqual(result["total_droplets"], 3)
        self.assertEqual(result["droplet_ids"], [1, 2, 3])
        self.assertEqual(result["active_droplet_ids"], [2, 3])
        self.assertEqual(result["returned_count"], 3)
        self.assertNotIn("droplets", result)
        self.assertEqual(list(result)[-1], "agent_hint")
        self.assertIn("droplets_summary(droplet_ids=[...])", result["agent_hint"])

    def test_selected_records_include_planning_geometry(self):
        self.runtime.require_advanced_drop = lambda: SimpleNamespace(
            droplets=SimpleNamespace(
                get_droplets_summary=lambda: self.summary,
                get_droplet_info=lambda droplet_id: {
                    "current_position": (4, 7),
                    "shape": {(0, 0), (0, 1), (1, 0)},
                },
            )
        )
        result = self.runtime.droplets_summary(droplet_ids=[2])
        self.assertEqual(result["droplets"][0]["top_left_corner"], [4, 7])
        self.assertEqual(result["droplets"][0]["shape"], [[0, 0], [0, 1], [1, 0]])

    def test_explicit_full_summary_includes_records(self):
        result = self.runtime.droplets_summary(detail="full")
        self.assertEqual(result["droplets"], self.summary["droplets"])

    def test_one_hundred_droplets_fit_the_dashboard_tool_limit(self):
        self.summary["total_droplets"] = 100
        self.summary["active_droplet_ids"] = list(range(2, 101, 2))
        self.summary["droplets"] = [
            {
                "id": droplet_id,
                "active": droplet_id % 2 == 0,
                "name": "DNA",
                "description": "A representative sentence about the droplet.",
                "parent_ids": [1],
            }
            for droplet_id in range(1, 101)
        ]
        result = self.runtime.droplets_summary()
        self.assertEqual(len(result["droplet_ids"]), 100)
        self.assertEqual(len(result["active_droplet_ids"]), 50)
        self.assertLess(len(json.dumps(result)), 2500)

    def test_filter_by_id_and_active_status(self):
        result = self.runtime.droplets_summary(droplet_ids=[1, 2, 99], active_only=True)
        self.assertEqual([entry["id"] for entry in result["droplets"]], [2])
        self.assertEqual(result["returned_count"], 1)
        self.assertEqual(result["missing_droplet_ids"], [99])
        self.assertEqual(result["total_droplets"], 3)
        self.assertIn("droplets_summary(droplet_ids=[...])", result["agent_hint"])

    def test_single_record_includes_historical_metadata(self):
        self.assertEqual(self.runtime.droplet_info(1), self.summary["droplets"][0])
        with self.assertRaisesRegex(DropLogicMCPError, "Droplet 99 not found"):
            self.runtime.droplet_info(99)

    def test_ids_detail_keeps_complete_active_list_without_records(self):
        result = self.runtime.droplets_summary(active_only=True, detail="ids")
        self.assertEqual(result["droplet_ids"], [2, 3])
        self.assertEqual(result["active_droplet_ids"], [2, 3])
        self.assertNotIn("droplets", result)
        self.assertEqual(list(result)[-1], "agent_hint")

    def test_rejects_invalid_ids(self):
        with self.assertRaisesRegex(DropLogicMCPError, "integer IDs"):
            self.runtime.droplets_summary(droplet_ids=[True])
        with self.assertRaisesRegex(DropLogicMCPError, "integer"):
            self.runtime.droplet_info(True)
        with self.assertRaisesRegex(DropLogicMCPError, "detail must"):
            self.runtime.droplets_summary(detail="unknown")


if __name__ == "__main__":
    unittest.main()
