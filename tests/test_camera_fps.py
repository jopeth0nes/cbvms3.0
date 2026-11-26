"""Capture telemetry tests use disposable fake backends, never physical cameras."""

import unittest
from unittest.mock import MagicMock

import cv2
import numpy as np

from core.camera import CameraCapture


class CameraCaptureMetricsTests(unittest.TestCase):
    def setUp(self):
        self.camera = CameraCapture(fps_cap=30)

    def frame(self):
        return np.zeros((4, 6, 3), dtype=np.uint8)

    def test_distinguishes_requested_negotiated_and_delivered_rate(self):
        cap = MagicMock()
        cap.getBackendName.return_value = "TEST"
        cap.get.side_effect = {
            cv2.CAP_PROP_FRAME_WIDTH: 640,
            cv2.CAP_PROP_FRAME_HEIGHT: 480,
            cv2.CAP_PROP_FPS: 24,
        }.get
        self.camera._cap = cap
        self.camera.is_open = True
        self.camera._cache_capture_settings()

        for at in (10.0, 10.1, 10.2, 10.3):
            with unittest.mock.patch("core.camera.time.monotonic", return_value=at):
                self.camera._remember(self.frame())

        metrics = self.camera.get_capture_metrics(now=10.4)
        self.assertEqual(metrics["requested_fps"], 30)
        self.assertEqual(metrics["negotiated_fps"], 24)
        self.assertAlmostEqual(metrics["capture_fps"], 10)
        self.assertEqual((metrics["width"], metrics["height"]), (640, 480))
        self.assertTrue(metrics["fresh"])

    def test_metric_getter_never_calls_backend_and_retains_bounded_samples(self):
        cap = MagicMock()
        self.camera._cap = cap
        self.camera.is_open = True
        self.camera._capture_settings = {"fps": 20, "width": 320, "height": 240}
        for i in range(100):
            with unittest.mock.patch("core.camera.time.monotonic", return_value=5 + i / 10):
                self.camera._remember(self.frame())
        cap.reset_mock()

        metrics = self.camera.get_capture_metrics(now=14.91)
        self.assertEqual(metrics["requested_fps"], 30)
        self.assertEqual(metrics["negotiated_fps"], 20)
        self.assertAlmostEqual(metrics["capture_fps"], 10)
        self.assertEqual(len(self.camera._capture_times), 30)
        cap.get.assert_not_called()
        cap.get_settings.assert_not_called()
        cap.getBackendName.assert_not_called()

    def test_insufficient_and_stale_samples_have_no_capture_rate(self):
        with unittest.mock.patch("core.camera.time.monotonic", return_value=1):
            self.camera._remember(self.frame())
        self.assertIsNone(self.camera.get_capture_metrics(now=1.1)["capture_fps"])
        self.assertFalse(self.camera.get_capture_metrics(now=4)["fresh"])
        self.assertIsNone(self.camera.get_capture_metrics(now=4)["capture_fps"])

    def test_release_and_reopen_reset_rate_and_settings(self):
        self.camera._capture_settings = {"fps": 25, "width": 640, "height": 480}
        with unittest.mock.patch("core.camera.time.monotonic", return_value=1):
            self.camera._remember(self.frame())
        with unittest.mock.patch("core.camera.time.monotonic", return_value=1.1):
            self.camera._remember(self.frame())
        self.assertIsNotNone(self.camera.get_capture_metrics(now=1.2)["capture_fps"])

        self.camera.release()
        metrics = self.camera.get_capture_metrics(now=2)
        self.assertIsNone(metrics["capture_fps"])
        self.assertIsNone(metrics["negotiated_fps"])
        self.assertFalse(metrics["fresh"])

        self.camera._capture_settings = {"fps": 0, "width": "bad", "height": None}
        self.assertIsNone(self.camera.get_capture_metrics(now=2)["negotiated_fps"])
        self.assertIsNone(self.camera.get_capture_metrics(now=2)["width"])
        self.assertIsNone(self.camera.get_capture_metrics(now=2)["height"])


if __name__ == "__main__":
    unittest.main()
