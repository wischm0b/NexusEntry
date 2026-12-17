import threading
import types
import unittest
from unittest.mock import Mock, patch

from FingerprintManager import FingerMatch, ScanResult
from fingerprint_health import FingerprintHealth


class FingerprintHealthTests(unittest.TestCase):
    def setUp(self):
        self.codes = {"OK": 0, "NOFINGER": 2}
        self.device = Mock()
        self.device.read_sysparam.return_value = 0
        self.device.get_image.return_value = 2
        self.sensor = types.SimpleNamespace(
            _sensor=self.device, _lock=threading.RLock(), connected=True,
            _code=lambda name: self.codes.get(name, -999),
            isRingTouched=Mock(return_value=True))
        self.operation = threading.Lock()
        self.testing = threading.Event()
        self.mqtt, self.status = Mock(), Mock()
        self.health = FingerprintHealth(self.sensor, self.operation, self.testing,
                                        self.mqtt, self.status)

    def tick(self, at):
        with patch("fingerprint_health.time.monotonic", return_value=at):
            self.health.tick()

    def kinds(self):
        return {fault["kind"] for fault in self.health.snapshot()["faults"]}

    def test_sustained_touch_without_image_alerts_once_and_clears_on_release(self):
        self.tick(0)
        self.tick(29)
        self.assertFalse(self.kinds())
        self.tick(30)
        before = self.health.snapshot()["faults"][0]["id"]
        self.tick(50)
        self.assertEqual(before, self.health.snapshot()["faults"][0]["id"])
        self.assertEqual(self.status.add.call_count, 1)
        self.sensor.isRingTouched.return_value = False
        self.tick(55)
        self.assertFalse(self.kinds())
        self.device.soft_reset.assert_not_called()
        self.device.set_led.assert_not_called()
        self.device.image_2_tz.assert_not_called()

    def test_real_finger_is_not_a_stuck_touch(self):
        self.device.get_image.return_value = 0
        for at in (0, 40, 80):
            self.tick(at)
        self.assertFalse(self.kinds())

    def test_three_communication_failures_and_successful_probe(self):
        self.device.read_sysparam.side_effect = TimeoutError("UART")
        self.tick(0)
        self.tick(5)
        self.assertFalse(self.kinds())
        self.tick(10)
        self.assertIn("communication", self.kinds())
        self.device.read_sysparam.side_effect = None
        self.tick(15)
        self.assertFalse(self.kinds())
        self.device.soft_reset.assert_not_called()

    def test_probe_is_skipped_while_scanning_or_testing(self):
        with self.operation:
            self.tick(0)
            self.tick(90)  # A normal enrollment may last more than 90 seconds.
            self.assertFalse(self.kinds())
            self.tick(180)
        self.assertIn("busy", self.kinds())
        self.device.read_sysparam.assert_not_called()
        self.testing.set()
        self.tick(185)
        self.device.read_sysparam.assert_not_called()

    def test_scan_errors_need_three_recent_errors_and_success_clears_fault(self):
        error = FingerMatch(ScanResult.error)
        for at in (0, 10, 75, 80):
            with patch("fingerprint_health.time.monotonic", return_value=at):
                self.health.observe_scan(error)
        self.assertFalse(self.kinds())
        with patch("fingerprint_health.time.monotonic", return_value=85):
            self.health.observe_scan(error)
        self.assertIn("scan-errors", self.kinds())
        self.health.observe_scan(FingerMatch(ScanResult.matchFound))
        self.assertFalse(self.kinds())

    def test_no_match_is_not_a_sensor_fault(self):
        for _ in range(4):
            self.health.observe_scan(FingerMatch(ScanResult.noMatchFound))
        self.assertFalse(self.kinds())
        self.assertFalse(self.health.snapshot()["automaticRecovery"])


if __name__ == "__main__":
    unittest.main()
