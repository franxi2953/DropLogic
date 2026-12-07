"""Monochrome camera compatibility at the model boundary; no hardware."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from droplogic.utils.drop_vision.condensate_detector import CondensateDetector
from droplogic.utils.drop_vision.droplet_detector import DropletDetector
from droplogic.utils.drop_vision.droplet_volume import measure_visible_droplets


def fake_box(coords):
    def tensor(values):
        return SimpleNamespace(cpu=lambda: SimpleNamespace(numpy=lambda: np.asarray(values)))
    return SimpleNamespace(xyxy=[tensor(coords)], conf=[tensor(.9)], cls=[tensor(0)])


def fake_model(boxes):
    return Mock(names={0: "droplet"}, predict=Mock(return_value=[SimpleNamespace(boxes=boxes, masks=None)]))


@pytest.mark.parametrize("singleton_channel", [False, True])
def test_monochrome_droplet_inference_preserves_pixels_geometry_and_volume(singleton_channel):
    gray = np.arange(48 * 64, dtype=np.uint8).reshape(48, 64)
    frame = gray[:, :, None] if singleton_channel else gray
    original = frame.copy()
    detector = object.__new__(DropletDetector)
    detector._model_loaded = True
    detector.confidence_threshold = .5
    detector.image_size = 640
    detector.model = fake_model([fake_box((20, 15, 40, 35))])

    result = detector.detect(frame, strict=True)

    supplied = detector.model.predict.call_args.kwargs["source"]
    assert supplied.shape == (48, 64, 3)
    for channel in range(3):
        np.testing.assert_array_equal(supplied[:, :, channel], gray)
    np.testing.assert_array_equal(frame, original)
    assert result.bounding_boxes == [(20, 15, 40, 35)]
    assert result.annotated_frame.shape == (48, 64, 3)
    mono_volume, annotated = measure_visible_droplets(frame, result, .51413882, 50)
    color_volume, _ = measure_visible_droplets(supplied, result, .51413882, 50)
    assert mono_volume == color_volume
    assert mono_volume["usable_count"] == 1
    assert annotated.shape == (48, 64, 3)


def test_color_droplet_input_keeps_channel_order():
    frame = np.zeros((40, 40, 3), dtype=np.uint8)
    frame[:, :, :] = (11, 23, 41)
    detector = object.__new__(DropletDetector)
    detector._model_loaded = True
    detector.confidence_threshold = .5
    detector.image_size = 640
    detector.model = fake_model([])
    detector.detect(frame, strict=True, return_annotated=False)
    assert detector.model.predict.call_args.kwargs["source"] is frame
    np.testing.assert_array_equal(frame[0, 0], (11, 23, 41))


@pytest.mark.parametrize("crop_droplet", [False, True])
def test_monochrome_condensate_direct_and_cropped_inference(crop_droplet):
    gray = np.arange(100 * 120, dtype=np.uint8).reshape(100, 120)
    brightfield = (255 - gray)[:, :, None]
    detector = object.__new__(CondensateDetector)
    detector._models_loaded = True
    detector.confidence_threshold = .25
    detector.image_size = 1024
    detector.droplet_model = fake_model([fake_box((20, 30, 80, 90))])
    detector.condensate_model = fake_model([fake_box((10, 10, 20, 20))])

    result = detector.detect(gray, droplet_image=brightfield, crop_droplet=crop_droplet,
                             crop_padding=0, nms_threshold=1)

    assert len(result.bounding_boxes) == 1
    supplied = detector.condensate_model.predict.call_args.kwargs["source"]
    assert supplied.shape == ((60, 60, 3) if crop_droplet else (100, 120, 3))
    np.testing.assert_array_equal(supplied[:, :, 0], gray[30:90, 20:80] if crop_droplet else gray)
    np.testing.assert_array_equal(supplied[:, :, 0], supplied[:, :, 1])
    np.testing.assert_array_equal(supplied[:, :, 1], supplied[:, :, 2])
    assert result.annotated_frame.shape == (100, 120, 3)
    if crop_droplet:
        supplied_bf = detector.droplet_model.predict.call_args.kwargs["source"]
        assert supplied_bf.shape == (100, 120, 3)
        np.testing.assert_array_equal(supplied_bf[:, :, 0], brightfield[:, :, 0])
        assert result.bounding_boxes == [(30, 40, 40, 50)]
