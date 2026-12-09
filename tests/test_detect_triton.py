"""SAM3 connected-components launch configurations stay within CUDA limits."""
from types import SimpleNamespace
import unittest

from firetrack.detect import cuda_safe_cc_configs


class ConnectedComponentsGridTests(unittest.TestCase):
    def setUp(self) -> None:
        self.small_tile = SimpleNamespace(kwargs={"BLOCK_SIZE_H": 4, "BLOCK_SIZE_W": 16})
        self.large_tile = SimpleNamespace(kwargs={"BLOCK_SIZE_H": 4, "BLOCK_SIZE_W": 32})

    def test_full_resolution_portrait_keeps_only_safe_tile(self) -> None:
        self.assertEqual(
            cuda_safe_cc_configs([self.small_tile, self.large_tile], 2160, 3840),
            [self.large_tile],
        )

    def test_both_tiles_work_at_1080p(self) -> None:
        self.assertEqual(
            cuda_safe_cc_configs([self.small_tile, self.large_tile], 1080, 1920),
            [self.small_tile, self.large_tile],
        )


if __name__ == "__main__":
    unittest.main()
