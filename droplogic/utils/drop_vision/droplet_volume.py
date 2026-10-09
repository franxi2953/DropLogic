"""Calibrated visible-droplet volume estimates; no hardware or model loading."""
import math

import cv2
import numpy as np

from droplogic.utils.hardware_utils.utils import pixels_to_volume_nl


def positive_number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite positive number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a finite positive number") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return number


def measure_visible_droplets(frame, detections, microns_per_pixel, gap_height_microns,
                             confidence_threshold=0.5):
    """Return candidates by center distance, preserving detection/measurement limits.

    Plate-confined volume = liquid area * gap. Detection-only models provide
    an ellipse estimate, never a measured liquid mask. Segmentation models can
    provide polygons in full-resolution image coordinates. No detection is
    automatically identified as a registered droplet.
    """
    scale = positive_number(microns_per_pixel, "microns_per_pixel")
    gap = positive_number(gap_height_microns, "gap_height_microns")
    threshold = positive_number(confidence_threshold, "confidence_threshold")
    if threshold > 1:
        raise ValueError("confidence_threshold must be at most 1")
    if not isinstance(frame, np.ndarray) or frame.ndim not in (2, 3) or not frame.size:
        raise ValueError("A non-empty microscope image is required")
    height, width = frame.shape[:2]
    polygons = getattr(detections, "segmentation_polygons", None)
    annotated = frame.copy()
    if annotated.ndim == 2:
        annotated = cv2.cvtColor(annotated, cv2.COLOR_GRAY2BGR)
    records = []
    for ordinal, raw_box in enumerate(detections.bounding_boxes):
        box = np.asarray(raw_box, dtype=float)
        if box.shape != (4,) or not np.isfinite(box).all() or box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("Detector returned an invalid bounding box")
        confidence = float(detections.confidences[ordinal])
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("Detector returned invalid confidence")
        x1, y1, x2, y2 = box.tolist()
        center = [(x1 + x2) / 2, (y1 + y2) / 2]
        distance = math.hypot((center[0] - width / 2) / width, (center[1] - height / 2) / height)
        warnings = []
        clipped = x1 <= 1 or y1 <= 1 or x2 >= width - 1 or y2 >= height - 1
        if clipped:
            warnings.append("droplet_cut_off_by_image_edge")
        polygon = polygons[ordinal] if polygons is not None and ordinal < len(polygons) else None
        if polygon is not None:
            polygon = np.asarray(polygon, dtype=np.float32)
            if polygon.ndim != 2 or polygon.shape[1] != 2 or len(polygon) < 3 or not np.isfinite(polygon).all():
                raise ValueError("Detector returned an invalid segmentation polygon")
            clipped = clipped or bool(np.any(polygon[:, 0] <= 1) or np.any(polygon[:, 1] <= 1)
                                      or np.any(polygon[:, 0] >= width - 1) or np.any(polygon[:, 1] >= height - 1))
            if clipped and "droplet_cut_off_by_image_edge" not in warnings:
                warnings.append("droplet_cut_off_by_image_edge")
            area_pixels = float(cv2.contourArea(polygon))
            method = "segmented_area_times_gap"
            cv2.polylines(annotated, [polygon.astype(np.int32)], True, (0, 200, 0), 2)
        else:
            area_pixels = math.pi * (x2 - x1) * (y2 - y1) / 4
            method = "bbox_ellipse_times_gap"
            warnings.append("ellipse_estimate_without_liquid_segmentation")
        if area_pixels <= 0:
            warnings.append("empty_liquid_area")
        if confidence < threshold:
            warnings.append("low_detection_confidence")
        area_um2 = area_pixels * scale ** 2
        usable = not clipped and area_pixels > 0 and confidence >= threshold
        records.append({
            "bbox_px": [round(v, 2) for v in box],
            "center_px": [round(v, 2) for v in center],
            "center_distance_fraction": round(distance, 5),
            "confidence": round(confidence, 4),
            "area_um2": round(area_um2, 4),
            "volume_nl": round(pixels_to_volume_nl(area_pixels, height_microns=gap,
                                                  microns_per_pixel=scale), 6) if usable else None,
            "method": method, "usable": usable, "warnings": warnings,
        })
    records.sort(key=lambda item: item["center_distance_fraction"])
    for index, record in enumerate(records):
        record["detection_id"] = index + 1
        x1, y1, x2, y2 = map(int, record["bbox_px"])
        color = (0, 200, 0) if record["usable"] else (0, 140, 255)
        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
        label = f"#{index + 1}: {record['volume_nl']} nL" if record["usable"] else f"#{index + 1}: inconclusive"
        cv2.putText(annotated, label, (max(0, x1), max(15, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)
    recommended = None
    selection_reason = "no_droplets_detected"
    if records:
        nearest = records[0]
        selection_reason = "nearest_candidate_inconclusive_or_off_center"
        if nearest["usable"] and nearest["center_distance_fraction"] <= 0.2:
            recommended = nearest["detection_id"]
            selection_reason = "nearest_center_candidate_check_annotated_image"
            if len(records) > 1 and records[1]["center_distance_fraction"] - nearest["center_distance_fraction"] < 0.05:
                recommended = None
                selection_reason = "multiple_candidates_near_center"
    return {
        "droplets": records, "detection_count": len(records),
        "usable_count": sum(record["usable"] for record in records),
        "recommended_detection_id": recommended, "selection_reason": selection_reason,
        "volume_semantics": "calibrated_plate_gap_estimate_not_direct_volumetry",
    }, annotated
