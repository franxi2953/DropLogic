from __future__ import annotations

import unittest
from pathlib import Path

from droplogic.mcp.context_store import DropLogicMCPContextStore


class GuideContextSelectionTests(unittest.TestCase):
    def test_selection_returns_portable_next_turn_context_update(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        result = store.select_guide_context(
            [
                "agent-guide/10-imaging-light-vision.md",
                "agent-guide/11-temperature.md",
            ],
            "Prepare the next reasoning turn for melting capture.",
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["revision"], 1)
        self.assertEqual(result["selected_paths"], result["context_update"]["paths"])
        self.assertTrue(result["context_update"]["apply_before_next_model_turn"])
        self.assertEqual(
            [file["path"] for file in result["context_update"]["files"]],
            result["selected_paths"],
        )
        self.assertIn("Temperature", result["context_update"]["files"][1]["content"])
        self.assertEqual(store.status()["guide_context"]["selected_paths"], result["selected_paths"])

    def test_selection_rejects_non_guide_context_file(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        with self.assertRaisesRegex(ValueError, "Unknown detailed guide file"):
            store.select_guide_context(["cartridge.default.json"], "Not a guide shard.")

    def test_pinned_entrypoint_is_rejected_without_replacing_prior_selection(self) -> None:
        store = DropLogicMCPContextStore("boxmini")
        original = store.select_guide_context(
            ["agent-guide/11-temperature.md"],
            "Prepare a thermal reasoning turn.",
        )

        with self.assertRaisesRegex(
            ValueError,
            "pinned operating-guide entrypoint.*loaded automatically.*agent-guide/11-temperature.md",
        ):
            store.select_guide_context(
                ["agent-guide.md", "agent-guide/11-temperature.md"],
                "Incorrectly treating the pinned entrypoint as a detailed shard.",
            )

        status = store.status()["guide_context"]
        self.assertEqual(status["selected_paths"], original["selected_paths"])
        self.assertEqual(status["revision"], original["revision"])

    def test_valid_replacement_is_atomic_and_contains_only_detailed_shards(self) -> None:
        store = DropLogicMCPContextStore("boxmini")
        store.select_guide_context(["agent-guide/11-temperature.md"], "Initial turn.")

        replacement = store.select_guide_context(
            [
                "agent-guide/10-imaging-light-vision.md",
                "agent-guide/11-temperature.md",
            ],
            "Prepare a melting-capture turn.",
        )

        self.assertEqual(replacement["revision"], 2)
        self.assertEqual(
            replacement["previous_paths"],
            ["agent-guide/11-temperature.md"],
        )
        self.assertTrue(
            all(path.startswith("agent-guide/") for path in replacement["selected_paths"])
        )
        self.assertEqual(
            store.status()["guide_context"]["selected_paths"],
            replacement["selected_paths"],
        )

    def test_temperature_guide_requires_real_melting_capture_for_per_step_images(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        temperature_guide = store.read_text("agent-guide/11-temperature.md")["content"]

        self.assertIn("Use `start_melting_curve_capture` instead.", temperature_guide)
        self.assertNotIn("dry", temperature_guide.lower())
        self.assertNotIn("simulat", temperature_guide.lower())

    def test_imaging_guide_promises_verified_fresh_capture_without_sdk_details(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        imaging_guide = store.read_text(
            "agent-guide/10-imaging-light-vision.md"
        )["content"]

        self.assertIn("confirms stage arrival", imaging_guide)
        self.assertIn("fresh exposure", imaging_guide)
        self.assertIn("artifact metadata", imaging_guide)
        self.assertNotIn("buffer", imaging_guide.lower())

    def test_persistence_guidance_matches_unified_runtime_envelope(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        pinned = store.read_text("agent-guide.md")["content"]
        startup = store.read_text("agent-guide/03-startup-state-large-values.md")["content"]

        self.assertIn("stable configuration, calibration, defaults, and presets", pinned)
        self.assertIn("atomic `droplogic-runtime-state` envelope", pinned)
        self.assertIn("physical.electrode_matrix", startup)
        self.assertIn("application.experiment", startup)
        self.assertIn("`gzip+base64`", startup)
        self.assertIn("Legacy `config.experiment.json.gz` checkpoints", startup)

    def test_vision_limit_allows_nine_electrodes_and_skips_larger_droplets(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        imaging = store.read_text("agent-guide/10-imaging-light-vision.md")["content"]
        diagnostics = store.read_text("agent-guide/09-execution-view-modes-diagnostics.md")["content"]

        self.assertIn("at most `9` electrodes in total", imaging)
        self.assertIn("a `3 x 3` footprint", imaging)
        self.assertIn("more than `9` electrodes", imaging)
        self.assertIn("explicitly requests a delicate human approval", imaging)
        self.assertIn("supported vision rules in shard 10", diagnostics)

    def test_reservoir_guides_require_full_campaign_budget_before_creation(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        injection_guide = store.read_text("agent-guide/07-droplets-reservoirs-injection.md")["content"]
        extraction_guide = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]

        self.assertIn("max(2 * product_area, product_area + 20)", injection_guide)
        self.assertIn("20 products of `2 x 2`", injection_guide)
        self.assertIn("before activation or extraction", injection_guide)
        self.assertIn("embedded plan summary", extraction_guide)

    def test_guides_preserve_virtual_twin_lineage_for_new_droplets(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        pinned = store.read_text("agent-guide.md")["content"]
        injection = store.read_text(
            "agent-guide/07-droplets-reservoirs-injection.md"
        )["content"]
        extraction = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]
        rhythm = store.read_text(
            "agent-guide/06-planning-execution-rhythm.md"
        )["content"]

        self.assertIn("physical and experiment state", pinned)
        self.assertIn("use the state and experiment tools", pinned)
        self.assertIn("do not create liquid", injection)
        self.assertIn("derive from an active source", injection)
        self.assertIn("normal source of new liquid-bearing droplets", extraction)
        self.assertIn("compare the saved checkpoint with current evidence", rhythm)

    def test_guides_pool_simple_work_and_gate_visual_validation(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        rhythm = store.read_text("agent-guide/06-planning-execution-rhythm.md")["content"]
        extraction = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]

        self.assertIn("Pool compatible low-risk operations", rhythm)
        self.assertIn("Execute one bounded segment", rhythm)
        self.assertIn("preserve the liquid and logical identity", rhythm)
        self.assertIn("call `plan_summary()` only when evidence is missing", rhythm)
        self.assertIn("embedded plan summary", extraction)
        self.assertIn("retain the reservoir and products", extraction)

    def test_geometry_and_routing_guides_preserve_specialized_rules(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        geometry = store.read_text("agent-guide/13-split-mix-merge-geometry.md")["content"]
        routing = store.read_text("agent-guide/14-routing-collisions-recovery.md")["content"]

        self.assertIn("force_isometric_shape=true", geometry)
        self.assertIn("Move blockers to open parking positions", geometry)
        self.assertIn("active=false", geometry)
        self.assertIn("targets_reached", routing)
        self.assertIn("wider-than-tall footprint vertically", routing)
        self.assertIn("do not delete them", routing)

    def test_execution_guide_does_not_duplicate_geometry_or_routing_details(self) -> None:
        store = DropLogicMCPContextStore("boxmini")
        execution = store.read_text("agent-guide/06-planning-execution-rhythm.md")["content"]

        self.assertLess(len(execution), 12_000)
        self.assertNotIn("force_isometric_shape=true", execution)
        self.assertNotIn("blocker_parking_suggestions", execution)
        self.assertNotIn("SIPP reserves every active", execution)
        self.assertIn("shard 13 for split/mix/merge", execution)
        self.assertIn("shard 14 for routing/collisions", execution)

    def test_pinned_guide_has_bounded_universal_summary_and_routes_new_shards(self) -> None:
        store = DropLogicMCPContextStore("boxmini")
        guide = store.read_text("agent-guide.md")["content"]
        start = guide.index("## Always-Pinned Summary")
        end = guide.index("\n## Guide Expansion Protocol", start)
        summary = guide[start:end]

        self.assertLess(len(summary), 4_000)
        self.assertIn("active goal and fresh MCP state", summary)
        self.assertIn("one segment at a time", summary)
        self.assertIn("whole_chip_camera", summary)
        self.assertIn("event wakeup", summary)
        self.assertIn("`13-split-mix-merge-geometry.md`", guide)
        self.assertIn("`14-routing-collisions-recovery.md`", guide)

    def test_guide_index_does_not_publish_stale_character_counts(self) -> None:
        index_path = (
            Path(__file__).resolve().parents[1]
            / "droplogic"
            / "mcp"
            / "context"
            / "boxmini"
            / "agent-guide"
            / "index.md"
        )
        index = index_path.read_text(encoding="utf-8")

        self.assertNotIn(" chars)", index)
        self.assertIn("agent-guide/13-split-mix-merge-geometry.md", index)
        self.assertIn("agent-guide/14-routing-collisions-recovery.md", index)

    def test_guides_minimize_redundant_checks_and_choose_extraction_mode_by_batch(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        startup = store.read_text("agent-guide/03-startup-state-large-values.md")["content"]
        extraction = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]

        self.assertIn("Use targeted reads only for missing details", startup)
        self.assertIn("`split_mode=\"linear\"`: first choice for at least three same-size products", extraction)
        self.assertIn("`split_mode=\"1to2\"`: preferred for different sizes", extraction)
        self.assertIn("omit `split_anchor` and `split_offset`", extraction)
        self.assertIn("Start `1to2` with `halo_size=2`", extraction)

        routing = store.read_text(
            "agent-guide/07-droplets-reservoirs-injection.md"
        )["content"]
        split_geometry = store.read_text(
            "agent-guide/13-split-mix-merge-geometry.md"
        )["content"]
        self.assertIn("`5-10` electrodes inward", routing)
        self.assertIn("appropriate for deliberate symmetric division", split_geometry)
        self.assertIn("Do not use it while the source is near", split_geometry)
        self.assertIn("inherits the largest `vital_space`", split_geometry)


if __name__ == "__main__":
    unittest.main()
