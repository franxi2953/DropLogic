"""Agent-facing results; detailed measurement evidence stays in artifact files."""


def capture_result_for_agent(result: dict) -> dict:
    """Preserve outcomes, image identity and retry errors without camera internals.

    The runtime has already saved the complete metadata. Do not mutate its result:
    internal callers and audit consumers may still need the acquisition evidence.
    """
    summary = {key: result[key] for key in (
        "ok", "output_dir", "metadata_path", "started_at", "finished_at",
        "temperature_label", "errors",
    ) if key in result}
    summary["captures"] = [
        {
            **{key: droplet[key] for key in ("droplet_id", "moved", "errors") if key in droplet},
            "captures": [
                {key: capture[key] for key in ("channel", "path") if key in capture}
                for capture in droplet.get("captures", [])
            ],
        }
        for droplet in result.get("captures", [])
    ]
    return summary
