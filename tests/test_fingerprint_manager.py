import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from FingerprintManager import (
    FingerprintManager,
    FingerprintStore,
    ScanResult,
)
from SettingsManager import AppSettings, SettingsManager


class FakeCodes:
    OK = 0
    PACKETRECIEVEERR = 1
    NOFINGER = 2
    IMAGEFAIL = 3
    IMAGEMESS = 6
    FEATUREFAIL = 7
    INVALIDIMAGE = 21
    NOTFOUND = 9
    ENROLLMISMATCH = 10


class FakeGPIO:
    BCM = 11
    IN = 1
    PUD_UP = 22
    LOW = 0

    def setmode(self, _mode):
        pass

    def setup(self, *_args, **_kwargs):
        pass

    def input(self, _pin):
        return self.LOW


class FakeSensor:
    def __init__(self):
        self.templates = []
        self.images = []
        self.finger_id = 0
        self.confidence = 0
        self.search_result = FakeCodes.NOTFOUND
        self.led_calls = []

    def set_led(self, *args):
        self.led_calls.append(args)

    def read_sysparam(self):
        return FakeCodes.OK

    def read_templates(self):
        return FakeCodes.OK

    def get_image(self):
        return self.images.pop(0) if self.images else FakeCodes.NOFINGER

    def image_2_tz(self, _buffer=1):
        return FakeCodes.OK

    def create_model(self):
        return FakeCodes.OK

    def store_model(self, slot):
        if slot not in self.templates:
            self.templates.append(slot)
        return FakeCodes.OK

    def delete_model(self, slot):
        if slot in self.templates:
            self.templates.remove(slot)
        return FakeCodes.OK

    def empty_library(self):
        self.templates.clear()
        return FakeCodes.OK

    def finger_search(self):
        return self.search_result


class FingerprintManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store_path = Path(self.temp.name) / "fingerList.json"
        self.sensor = FakeSensor()
        FingerprintManager._store = FingerprintStore(str(self.store_path))
        FingerprintManager.configure(
            touch_pin=24,
            sensor=self.sensor,
            gpio=FakeGPIO(),
            adafruit_module=FakeCodes,
        )
        FingerprintManager.connected = True
        FingerprintManager.ignoreTouchRing = False
        FingerprintManager.lastTouchState = False
        FingerprintManager.lastIgnoreTouchRing = False
        FingerprintManager.fingerList = []
        FingerprintManager.last_error = ""

    def tearDown(self):
        self.temp.cleanup()

    def test_enrollment_verifies_sensor_and_upserts_metadata(self):
        self.sensor.images = [FakeCodes.OK, FakeCodes.NOFINGER, FakeCodes.OK]
        self.assertTrue(FingerprintManager.enrollFinger(42, "Alex"))
        self.assertEqual(self.sensor.templates, [42])

        saved = json.loads(self.store_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["Fingerprints"][0]["ID"], 42)
        self.assertEqual(saved["Fingerprints"][0]["Name"], "Alex")

        self.sensor.images = [FakeCodes.OK, FakeCodes.NOFINGER, FakeCodes.OK]
        self.assertTrue(FingerprintManager.enrollFinger(42, "Alex neu"))
        self.assertEqual(len(FingerprintManager.fingerList), 1)
        self.assertEqual(FingerprintManager.fingerList[0]["Name"], "Alex neu")

    def test_enrollment_automatically_uses_first_free_sensor_slot(self):
        self.sensor.templates = [1, 3]
        self.sensor.images = [FakeCodes.OK, FakeCodes.NOFINGER, FakeCodes.OK]

        self.assertTrue(FingerprintManager.enrollFinger(None, "Automatisch"))

        self.assertEqual(self.sensor.templates, [1, 3, 2])
        entry = next(item for item in FingerprintManager.fingerList if item["Name"] == "Automatisch")
        self.assertEqual(entry["ID"], 2)

    def test_sparse_sensor_slot_uses_id_instead_of_list_position(self):
        self.sensor.templates = [42]
        self.sensor.images = [FakeCodes.OK]
        self.sensor.search_result = FakeCodes.OK
        self.sensor.finger_id = 42
        self.sensor.confidence = 87
        FingerprintManager.fingerList = [
            {"ID": 42, "Name": "Sparse Slot", "Saved": 1, "LastUsed": 0}
        ]

        match = FingerprintManager.scanFingerprint()

        self.assertEqual(match.scanResult, ScanResult.matchFound)
        self.assertEqual(match.matchId, 42)
        self.assertEqual(match.matchName, "Sparse Slot")
        self.assertEqual(match.matchConfidence, 87)

    def test_option_values_are_real_sensor_slots_and_names_are_escaped(self):
        FingerprintManager.fingerList = [
            {"ID": 42, "Name": '<Admin & "Owner">', "Saved": 1, "LastUsed": 0}
        ]
        html = FingerprintManager.getFingerListAsHtmlOptionList()
        self.assertIn('value="42"', html)
        self.assertIn("&lt;Admin &amp; &quot;Owner&quot;&gt;", html)
        self.assertNotIn(">42 –", html)
        self.assertNotIn('value="1"', html)

    def test_soft_reset_checks_connection_without_changing_templates(self):
        self.sensor.templates = [42]
        self.sensor.soft_reset = Mock()
        self.sensor.verify_password = Mock(return_value=True)
        FingerprintManager._serial = None
        with patch("FingerprintManager.time.sleep"):
            self.assertTrue(FingerprintManager.softReset())
        self.sensor.soft_reset.assert_called_once_with()
        self.assertEqual(self.sensor.templates, [42])
        self.assertTrue(FingerprintManager.connected)
        self.assertFalse(FingerprintManager.lastTouchState)
        self.assertFalse(self.store_path.exists())

    def test_soft_reset_requires_post_reset_handshake(self):
        self.sensor.soft_reset = Mock()
        self.sensor.verify_password = Mock(return_value=False)
        FingerprintManager._serial = None
        with patch("FingerprintManager.time.sleep"):
            self.assertFalse(FingerprintManager.softReset())
        self.assertFalse(FingerprintManager.connected)
        self.assertIn("antwortet", FingerprintManager.last_error)

    def test_soft_reset_accepts_integer_ok_from_installed_driver(self):
        self.sensor.soft_reset = Mock()
        self.sensor.verify_password = Mock(return_value=FakeCodes.OK)
        FingerprintManager._serial = None
        with patch("FingerprintManager.time.sleep"):
            self.assertTrue(FingerprintManager.softReset())
        self.assertTrue(FingerprintManager.connected)

    def test_soft_reset_rejects_integer_handshake_error(self):
        self.sensor.soft_reset = Mock()
        self.sensor.verify_password = Mock(return_value=FakeCodes.PACKETRECIEVEERR)
        FingerprintManager._serial = None
        with patch("FingerprintManager.time.sleep"):
            self.assertFalse(FingerprintManager.softReset())
        self.assertFalse(FingerprintManager.connected)

    def test_soft_reset_timeout_is_reported_and_retry_remains_possible(self):
        self.sensor.soft_reset = Mock(side_effect=TimeoutError("UART timeout"))
        FingerprintManager._serial = None
        self.assertFalse(FingerprintManager.softReset())
        self.assertIn("UART timeout", FingerprintManager.last_error)
        self.sensor.soft_reset = Mock()
        self.sensor.verify_password = Mock(return_value=True)
        with patch("FingerprintManager.time.sleep"):
            self.assertTrue(FingerprintManager.softReset())


    def test_configurable_led_profiles_are_applied(self):
        FingerprintManager.configure_led_profiles(
            {
                "ready": {"color": "purple", "pattern": "breathing", "speed": 120},
                "scan": {"color": "red", "pattern": "flashing", "speed": 20},
            }
        )
        FingerprintManager.setLedRingReady()
        FingerprintManager.setLedRingScan()
        self.assertEqual(self.sensor.led_calls[-2], (3, 1, 120, 0))
        self.assertEqual(self.sensor.led_calls[-1], (1, 2, 20, 0))

    def test_all_r503_colors_are_supported(self):
        expected = {"red": 1, "blue": 2, "purple": 3, "green": 4, "yellow": 5, "cyan": 6, "white": 7}
        for color, code in expected.items():
            FingerprintManager.configure_led_profiles({"ready": {"color": color, "pattern": "on", "speed": 0}})
            FingerprintManager.setLedRingReady()
            self.assertEqual(self.sensor.led_calls[-1], (code, 3, 0, 0))

class SettingsTests(unittest.TestCase):
    def test_numeric_settings_are_bounded(self):
        self.assertEqual(SettingsManager._as_int("999", 45, 10, 180), 180)
        self.assertEqual(SettingsManager._as_int("invalid", 45, 10, 180), 45)
        self.assertEqual(SettingsManager._as_float("99999", 50.0, 0, 10000), 10000)
        self.assertEqual(SettingsManager._as_float("invalid", 50.0, 0, 10000), 50.0)
        self.assertEqual(SettingsManager._as_optional_pin("27"), 27)
        self.assertIsNone(SettingsManager._as_optional_pin("28"))

    def test_mqtt_patch_supports_all_types_and_bounds(self):
        original = SettingsManager.appSettings
        try:
            SettingsManager.appSettings = AppSettings(
                mqttRootTopic="doorPi",
                callTimeoutSeconds=45,
            )
            updated = SettingsManager.updatedAppSettings(
                {
                    "cameraAutoNight": "false",
                    "irLedEnablePin": "18",
                    "irLedAuto": "true",
                    "speakerEnablePin": "1",
                    "callTimeoutSeconds": 999,
                    "publicBaseUrl": "https://doorpi.example/",
                    "cameraStandbyEnabled": "true",
                    "microphoneGainPercent": 999,
                }
            )
            self.assertFalse(updated.cameraAutoNight)
            self.assertEqual(updated.irLedEnablePin, 18)
            self.assertTrue(updated.irLedAuto)
            self.assertEqual(updated.speakerEnablePin, 1)
            self.assertEqual(updated.callTimeoutSeconds, 180)
            self.assertEqual(updated.publicBaseUrl, "https://doorpi.example")
            self.assertTrue(updated.cameraStandbyEnabled)
            self.assertEqual(updated.microphoneGainPercent, 999)
            safety = SettingsManager.updatedAppSettings({
                "bellPin": 17,
                "bellActiveLow": "false",
                "unknownFingerprintCallsEnabled": "true",
            })
            self.assertEqual(safety.bellPin, 17)
            self.assertFalse(safety.bellActiveLow)
            self.assertTrue(safety.unknownFingerprintCallsEnabled)
            with self.assertRaises(ValueError):
                SettingsManager.updatedAppSettings({"doesNotExist": True})
        finally:
            SettingsManager.appSettings = original

    def test_led_settings_validate_choices_and_speed(self):
        original = SettingsManager.appSettings
        try:
            SettingsManager.appSettings = AppSettings()
            updated = SettingsManager.updatedAppSettings(
                {
                    "fingerprintLedReadyColor": "green",
                    "fingerprintLedReadyPattern": "flashing",
                    "fingerprintLedReadySpeed": 999,
                    "audioPlaybackDevice": "plughw:1,0",
                }
            )
            self.assertEqual(updated.fingerprintLedReadyColor, "green")
            self.assertEqual(updated.fingerprintLedReadyPattern, "flashing")
            self.assertEqual(updated.fingerprintLedReadySpeed, 255)
            with self.assertRaises(ValueError):
                SettingsManager.updatedAppSettings({"fingerprintLedErrorColor": "orange"})
        finally:
            SettingsManager.appSettings = original

    def test_mqtt_state_never_exposes_secrets(self):
        state = SettingsManager.mqttState(
            AppSettings(
                mqttPassword="mqtt-secret",
                sensorPairingCode="pairing-secret",
            )
        )
        self.assertNotIn("mqttPassword", state)
        self.assertNotIn("sensorPairingCode", state)
        self.assertTrue(state["mqttPasswordConfigured"])
        self.assertTrue(state["sensorPairingCodeConfigured"])


if __name__ == "__main__":
    unittest.main()
