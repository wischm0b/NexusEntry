import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import media_camera as camera


class CameraModeTests(unittest.TestCase):
    def test_hysteresis_keeps_mode_in_transition_band(self):
        self.assertFalse(camera.choose_night(45, 50, False))
        self.assertTrue(camera.choose_night(55, 50, True))
        self.assertTrue(camera.choose_night(30, 50, False))
        self.assertFalse(camera.choose_night(70, 50, True))

    def test_live_metadata_is_fresh_finite_and_post_ir_pause(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(camera, 'LIVE_PATH', Path(directory) / 'metadata.json'):
            now = time.time()
            for stamp, lux, valid in [(now, 120, True), (now - 10, 120, False), (now, float('nan'), False), (now, -1, False)]:
                camera.LIVE_PATH.write_text(json.dumps({'measuredAt': stamp, 'lux': lux}))
                self.assertEqual(camera.live_lux() is not None, valid)
            camera.LIVE_PATH.write_text(json.dumps({'measuredAt': now, 'lux': 120}))
            self.assertIsNone(camera.live_lux(now + 1))

    def test_probe_consumes_live_lux_without_competing_camera(self):
        with patch.object(camera, 'load_camera_settings', return_value=(True, 50)), patch.object(camera, 'live_lux', return_value=150), \
             patch.object(camera, 'cached_mode', return_value=(True, 1, 'test')), patch.object(camera, 'store_mode') as store, \
             patch.object(camera, 'measure_lux') as capture:
            self.assertEqual(camera.probe_mode(), 0)
            capture.assert_not_called()
            store.assert_called_once_with(False, 150, 50)

    def test_missing_metadata_directory_does_not_break_video_and_can_recover(self):
        with tempfile.TemporaryDirectory() as directory:
            metadata = Path(directory) / 'camera' / 'metadata.json'
            with patch.object(camera, 'LIVE_PATH', metadata):
                camera.publish_live_metadata(123, night=False)
                self.assertIsNone(camera.live_lux())
                metadata.parent.mkdir()
                camera.publish_live_metadata(123, night=False)
                self.assertEqual(camera.live_lux(), 123)

    def test_standby_probe_never_claims_the_sensor_when_metadata_is_missing(self):
        with patch.object(camera, 'load_camera_settings', return_value=(True, 50)), \
             patch.object(camera.time, 'monotonic', side_effect=(0, 5)), \
             patch.object(camera, 'measure_lux') as capture:
            self.assertEqual(camera.probe_mode(allow_still_capture=False), 1)
            capture.assert_not_called()

    def test_day_is_colour_and_night_is_mono_with_same_sensor_tuning(self):
        with patch.object(camera, 'NOIR_TUNING_FILE', Path('/not-installed.json')):
            day = camera.camera_arguments('rpicam-vid', False)
            night = camera.camera_arguments('rpicam-vid', True)
            self.assertEqual(day[day.index('--saturation') + 1], '1')
            self.assertEqual(night[night.index('--saturation') + 1], '0')
            self.assertEqual(day[day.index('--awb') + 1], 'auto')


if __name__ == '__main__':
    unittest.main()
