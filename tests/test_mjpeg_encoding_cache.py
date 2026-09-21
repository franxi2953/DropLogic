import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from droplogic.mcp.runtime import DropLogicMCPRuntime


class MjpegEncodingCacheTests(unittest.TestCase):
    def test_same_sequence_is_encoded_once_and_reused(self):
        runtime = object.__new__(DropLogicMCPRuntime)
        runtime._mjpeg_encoded_cache_lock = __import__("threading").RLock()
        runtime._mjpeg_encoded_cache = {}
        frame = np.zeros((4, 4, 3), dtype=np.uint8)
        encoded = SimpleNamespace(tobytes=lambda: b"jpeg")
        with patch("cv2.imencode", return_value=(True, encoded)) as encode:
            first = runtime._mjpeg_encoded_frame(frame, ("streamer", "processed", 78, None, None), 4, 78)
            second = runtime._mjpeg_encoded_frame(frame, ("streamer", "processed", 78, None, None), 4, 78)
        self.assertEqual(first, b"jpeg")
        self.assertIs(second, first)
        encode.assert_called_once()


if __name__ == "__main__":
    unittest.main()
