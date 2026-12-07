"""Adapt microscope images for the three-channel vision models."""

import cv2
import numpy as np


def detector_bgr_frame(frame: np.ndarray) -> np.ndarray:
    """Repeat monochrome intensity across BGR without changing pixels or size."""
    if frame.ndim == 2:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    if frame.ndim == 3 and frame.shape[2] == 1:
        return cv2.cvtColor(frame[:, :, 0], cv2.COLOR_GRAY2BGR)
    if frame.ndim == 3 and frame.shape[2] == 3:
        return frame
    raise ValueError("Detector images must be monochrome or three-channel BGR")
