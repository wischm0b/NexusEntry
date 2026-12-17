import subprocess
import unittest
from unittest.mock import patch

from camera_diagnostics import probe_camera, snapshot_error


class CameraDiagnosticsTests(unittest.TestCase):
    @patch("camera_diagnostics.shutil.which", return_value="/usr/bin/rpicam-hello")
    @patch("camera_diagnostics.subprocess.run")
    def test_probe_reports_missing_sensor_granularly(self, run, _which):
        run.return_value = subprocess.CompletedProcess(
            [],
            0,
            stdout="Available cameras\n-----------------\n",
            stderr="ERROR: *** no cameras available ***\n",
        )

        status = probe_camera()

        self.assertFalse(status["available"])
        self.assertFalse(status["testable"])
        self.assertEqual(status["code"], "not_detected")
        self.assertIn("Kein Kamerasensor", status["message"])
        self.assertIn("CSI-Flachbandkabel", status["message"])

    @patch("camera_diagnostics.shutil.which", return_value="/usr/bin/rpicam-hello")
    @patch("camera_diagnostics.subprocess.run")
    def test_probe_reports_detected_sensor_name(self, run, _which):
        run.return_value = subprocess.CompletedProcess(
            [],
            0,
            stdout="Available cameras\n-----------------\n0 : ov5647 [2592x1944 10-bit]\n",
            stderr="",
        )

        status = probe_camera()

        self.assertTrue(status["available"])
        self.assertTrue(status["testable"])
        self.assertEqual(status["code"], "detected")
        self.assertIn("ov5647", status["message"])

    def test_snapshot_error_distinguishes_empty_invalid_and_truncated_data(self):
        detected = {"available": True, "message": "Kamerasensor erkannt."}
        missing = {
            "available": False,
            "message": "Kein Kamerasensor vom Betriebssystem erkannt.",
        }

        self.assertIsNone(snapshot_error(b"\xff\xd8ok\xff\xd9", camera_status=detected))
        self.assertEqual(
            snapshot_error(b"", camera_status=missing),
            "Kein Kamerasensor vom Betriebssystem erkannt.",
        )
        self.assertIn(
            "keine Bilddaten",
            snapshot_error(b"", camera_status=detected),
        )
        self.assertIn(
            "abgeschnitten",
            snapshot_error(b"\xff\xd8partial", camera_status=detected),
        )
        self.assertIn(
            "text/plain",
            snapshot_error(b"error", "text/plain; charset=utf-8", detected),
        )


if __name__ == "__main__":
    unittest.main()
