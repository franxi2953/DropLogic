"""Agent-facing results; detailed measurement evidence stays in artifact files."""

import base64
import json
import mimetypes
from pathlib import Path


def image_result_for_mcp(payload: dict, paths=None):
    """Send images as MCP image blocks, never as JSON strings or pixel arrays."""
    from mcp import types

    summary = dict(payload)
    inline = summary.pop("base64", None)
    blocks = []
    warnings = []
    if inline:
        base64.b64decode(inline, validate=True)
        blocks.append(types.ImageContent(type="image", data=inline,
                                         mimeType=summary.get("mime_type") or "image/png"))
    else:
        image_paths = paths if paths is not None else [summary.get("path") or summary.get("save_image_path")]
        for raw_path in dict.fromkeys(path for path in image_paths if path):
            path = Path(raw_path)
            try:
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            except OSError as exc:
                warnings.append({"path": str(path), "error": str(exc)})
                continue
            blocks.append(types.ImageContent(type="image", data=encoded,
                                             mimeType=mimetypes.guess_type(str(path))[0] or "image/png"))
    if warnings:
        summary["image_delivery_errors"] = warnings
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(summary, ensure_ascii=True, separators=(",", ":"))), *blocks],
        structuredContent=summary,
        isError=bool(summary.get("isError") or summary.get("ok") is False),
    )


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
                {key: capture[key] for key in (
                    "channel", "path", "capture_id", "capture_sequence", "frame_id"
                ) if key in capture}
                for capture in droplet.get("captures", [])
            ],
        }
        for droplet in result.get("captures", [])
    ]
    return summary
