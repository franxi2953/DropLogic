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

        self.assertIn("Use `start_melting_curve_capture` for a temperature sweep", temperature_guide)
        self.assertIn("`start_time_series_capture` for periodic incubation images", temperature_guide)
        self.assertNotIn("dry", temperature_guide.lower())
        self.assertNotIn("simulat", temperature_guide.lower())

    def test_imaging_guide_promises_verified_fresh_capture_without_sdk_details(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        imaging_guide = store.read_text(
            "agent-guide/10-imaging-light-vision.md"
        )["content"]

        self.assertIn("stage has reached and settled", imaging_guide)
        self.assertIn("new complete exposure", imaging_guide)
        self.assertIn("saves no substitute preview frame", imaging_guide)
        self.assertNotIn("buffer", imaging_guide.lower())

    def test_large_droplets_skip_automated_vision_unless_human_approval_was_requested(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        pinned = store.read_text("agent-guide.md")["content"]
        imaging = store.read_text("agent-guide/10-imaging-light-vision.md")["content"]
        diagnostics = store.read_text("agent-guide/09-execution-view-modes-diagnostics.md")["content"]

        self.assertIn("10-imaging-light-vision.md", pinned)
        for guide in (imaging, diagnostics):
            self.assertIn("exceeds `3", guide)
            self.assertIn("explicitly requested human approval", guide)
        self.assertIn("do not use `verify_droplets`", imaging)
        self.assertIn("Otherwise skip automated verification", imaging)
        self.assertIn("treat its result as inconclusive", imaging)

    def test_reservoir_guides_require_full_campaign_budget_before_creation(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        injection_guide = store.read_text("agent-guide/07-droplets-reservoirs-injection.md")["content"]
        extraction_guide = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]

        self.assertIn("max(2 * product_area, product_area + 20)", injection_guide)
        self.assertIn("20 products of `2 x 2`", injection_guide)
        self.assertIn("before `create_droplet`", injection_guide)
        self.assertIn("This is a preflight decision", extraction_guide)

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

        self.assertIn("Treat liquid-bearing droplets as physical material", pinned)
        self.assertIn("Do not use them to invent products", injection)
        self.assertIn("narrowly controlled state-recovery operation", injection)
        self.assertIn("warn that the virtual twin may diverge", injection)
        self.assertIn("do not create liquid", injection)
        self.assertIn("saved checkpoint", injection)
        self.assertIn("virtual twin may diverge", injection)
        self.assertIn("derived from an active source", injection)
        self.assertIn("normal way to bring a new liquid-bearing droplet", extraction)
        self.assertIn("only for entries supported by that comparison", rhythm)
        self.assertIn("warn before using an uncertain reconstruction", rhythm)

    def test_guides_pool_simple_work_and_gate_visual_validation(self) -> None:
        store = DropLogicMCPContextStore("boxmini")

        pinned = store.read_text("agent-guide.md")["content"]
        rhythm = store.read_text("agent-guide/06-planning-execution-rhythm.md")["content"]
        extraction = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]

        self.assertIn("Pool compatible low-risk operations", rhythm)
        self.assertIn("plan -> execute -> wait -> verify", rhythm)
        self.assertIn("simple square path may be planned as one bounded segment", rhythm)
        self.assertIn("preserve the liquid and logical identity", rhythm)
        self.assertIn("Do not call `plan_summary()` again", rhythm)
        self.assertIn("embedded plan summary", extraction)
        self.assertIn("keep the logical droplet because the liquid may still be present", extraction)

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
        self.assertIn("agent-guide/13-split-mix-merge-geometry.md", execution)
        self.assertIn("agent-guide/14-routing-collisions-recovery.md", execution)

    def test_pinned_guide_has_bounded_universal_summary_and_routes_new_shards(self) -> None:
        store = DropLogicMCPContextStore("boxmini")
        guide = store.read_text("agent-guide.md")["content"]
        start = guide.index("## Always-Pinned Summary")
        end = guide.index("\n## Guide Expansion Protocol", start)
        summary = guide[start:end]

        self.assertLess(len(summary), 4_000)
        self.assertIn("active goal and fresh MCP state", summary)
        self.assertIn("one physical segment at a time", summary)
        self.assertIn("whole_chip_camera", summary)
        self.assertIn("event wakeup", summary)
        self.assertIn("agent-guide/13-split-mix-merge-geometry.md", guide)
        self.assertIn("agent-guide/14-routing-collisions-recovery.md", guide)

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

        pinned = store.read_text("agent-guide.md")["content"]
        extraction = store.read_text("agent-guide/08-reservoir-extraction.md")["content"]

        startup = store.read_text("agent-guide/03-startup-state-large-values.md")["content"]
        self.assertIn("Do not refresh status after every tool call", startup)
        self.assertIn("Use targeted status reads", startup)
        self.assertIn("preferred for one or a few products", extraction)
        self.assertIn("preferred fast extraction for larger batches", extraction)
        self.assertIn("geometric centre of the extraction edge", extraction)
        self.assertIn("omit `split_anchor` and `split_offset`", extraction)
        self.assertIn("`split_anchor=\"exact\"` only", extraction)
        self.assertIn("remains valid when the protocol deliberately requires symmetric division", extraction)
        self.assertIn("Never split isometrically from an edge-near source", extraction)

        routing = store.read_text(
            "agent-guide/07-droplets-reservoirs-injection.md"
        )["content"]
        split_geometry = store.read_text(
            "agent-guide/13-split-mix-merge-geometry.md"
        )["content"]
        self.assertIn("keep droplets and their routes away from cartridge borders", routing)
        self.assertIn("retain at least about `5` electrodes", routing)
        self.assertIn("appropriate for deliberate symmetric division", split_geometry)
        self.assertIn("Do not use it while the source is near", split_geometry)
        self.assertIn("inherits the largest `vital_space`", split_geometry)


if __name__ == "__main__":
    unittest.main()
