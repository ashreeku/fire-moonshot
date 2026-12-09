"""Results playback keeps decoders open for every visible camera."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np

from firetrack.clicks import FrameCache


class FrameCacheTests(unittest.TestCase):
    def test_four_camera_playback_reuses_video_captures(self) -> None:
        captures = []

        def open_capture(_path):
            class Capture:
                released = False

                def isOpened(self):
                    return True

                def set(self, *_args):
                    return True

                def read(self):
                    return True, np.zeros((2, 2, 3), dtype=np.uint8)

                def release(self):
                    self.released = True

            cap = Capture()
            captures.append(cap)
            return cap

        with patch("firetrack.clicks.cv2.VideoCapture", side_effect=open_capture) as opener:
            cache = FrameCache(max_videos=4)
            for frame in range(2):
                for camera in range(4):
                    self.assertTrue(cache.read(f"cam{camera}.mp4", frame))
            self.assertEqual(opener.call_count, 4)
            self.assertFalse(any(cap.released for cap in captures))
            self.assertTrue(cache.read("cam4.mp4", 0))
            self.assertEqual(opener.call_count, 5)
            self.assertTrue(captures[0].released)


if __name__ == "__main__":
    unittest.main()
