from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SettingsExpertModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "settings.html").read_text(encoding="utf-8")
        cls.css = (ROOT / "app.css").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "app.js").read_text(encoding="utf-8")

    def test_expert_mode_controls_all_technical_content(self):
        self.assertIn("data-expert-mode-toggle", self.html)
        self.assertIn("data-expert-mode-state", self.html)
        self.assertNotIn("<details class=\"advanced-config", self.html)
        self.assertGreaterEqual(self.html.count("data-expert-only"), 5)
        self.assertRegex(
            self.html,
            r'<a href="#hardware-tests" data-expert-only hidden>',
        )
        self.assertRegex(
            self.html,
            r'<section id="hardware-tests" class="config-section" data-expert-only hidden>',
        )

    def test_all_pages_share_width_and_footer_stays_at_bottom(self):
        self.assertIn(
            "main { width: 100%; max-width: 1240px; flex: 1 0 auto;",
            self.css,
        )
        self.assertIn("display: flex;\n  flex-direction: column;", self.css)
        self.assertIn(
            "footer { width: 100%; max-width: 1240px; flex: 0 0 auto;",
            self.css,
        )
        self.assertNotIn("main { max-width: 1080px;", self.css)

    def test_optional_mqtt_does_not_block_saving_other_settings(self):
        mqtt_server = re.search(
            r'<input id="mqtt_server"[^>]*>',
            self.html,
        )
        self.assertIsNotNone(mqtt_server)
        self.assertNotRegex(mqtt_server.group(0), r'\brequired\b')

    def test_expert_mode_is_persisted_and_blocks_hidden_sections(self):
        self.assertIn('localStorage.getItem("nexusentry_expert_mode")', self.javascript)
        self.assertIn('localStorage.setItem("nexusentry_expert_mode"', self.javascript)
        self.assertIn('section.hasAttribute("data-expert-only")', self.javascript)
        self.assertIn('item.hidden = !expertMode', self.javascript)
        self.assertIn(
            '.config-sidebar a[hidden], [data-expert-only][hidden] { display: none !important; }',
            self.css,
        )

    def test_manual_ir_enable_switch_is_persistent_config(self):
        self.assertIn('id="ir_led_manual_enabled"', self.html)
        self.assertIn('name="ir_led_manual_enabled"', self.html)
        self.assertIn("%IR_LED_MANUAL_ENABLED%", self.html)
        self.assertIn("IR-Enable manuell EIN", self.html)

    def test_ringtone_volume_is_configurable(self):
        self.assertIn('id="ringtone_volume"', self.html)
        self.assertIn('name="ringtone_volume"', self.html)
        self.assertIn("%RINGTONE_VOLUME%", self.html)
        self.assertIn('name="ringtone_repeat"', self.html)
        self.assertIn("%RINGTONE_REPEAT_CHECKED%", self.html)

    def test_microphone_gain_and_camera_standby_are_configurable(self):
        self.assertIn('id="microphone_gain"', self.html)
        self.assertIn('name="microphone_gain"', self.html)
        self.assertIn("%MICROPHONE_GAIN%", self.html)
        self.assertIn('max="4000"', self.html)
        self.assertIn('id="microphone_high_pass_enabled"', self.html)
        self.assertIn('name="microphone_high_pass_cutoff_hz"', self.html)
        self.assertIn("%MICROPHONE_HIGH_PASS_ENABLED%", self.html)
        self.assertIn("%MICROPHONE_HIGH_PASS_CUTOFF_HZ%", self.html)
        self.assertIn('id="camera_standby_enabled"', self.html)
        self.assertIn('name="camera_standby_enabled"', self.html)
        self.assertIn("%CAMERA_STANDBY_ENABLED%", self.html)

    def test_hardware_cards_show_live_device_availability(self):
        for device in (
            "camera",
            "microphone",
            "speaker",
            "ir",
            "button",
            "fingerprint",
            "relay",
            "input1",
            "input2",
        ):
            self.assertIn(f'data-hardware-status="{device}"', self.html)
        self.assertIn("data-hardware-status-refresh", self.html)
        self.assertIn('fetch("/api/diagnostics"', self.javascript)
        self.assertIn("state?.testable === false", self.javascript)
        self.assertIn("hardware-device-status is-", self.javascript)
    def test_microphone_test_has_live_level_stop_and_persistent_playback(self):
        for marker in (
            "data-microphone-start",
            "data-microphone-stop",
            "data-microphone-meter",
            "data-microphone-playback",
            "data-microphone-device-play",
        ):
            self.assertIn(marker, self.html)
        for endpoint in (
            "/api/microphone-test/start",
            "/api/microphone-test/status",
            "/api/microphone-test/stop",
            "/api/microphone-test/play",
            "/api/microphone-test/cleanup",
        ):
            self.assertIn(endpoint, self.javascript)
        self.assertIn("navigator.sendBeacon", self.javascript)
        self.assertIn("window.setInterval(poll, 250)", self.javascript)

        self.assertIn('name="audio_capture_channel"', self.html)
        self.assertIn('data-selected="%AUDIO_CAPTURE_CHANNEL%"', self.html)
        self.assertIn('name="speaker_playback_channel"', self.html)
        self.assertIn('data-selected="%SPEAKER_PLAYBACK_CHANNEL%"', self.html)
        self.assertIn("data.captureChannel", self.javascript)
        self.assertIn("data.gainPercent", self.javascript)
        self.assertIn("data.highPassCutoffHz", self.javascript)
        self.assertIn("Eingangskanal", self.javascript)
        self.assertIn(".hardware-device-status.is-bad", self.css)

    def test_connections_combine_jarvis_and_mqtt(self):
        self.assertIn('<a href="#calls"><span>01</span>Verbindungen</a>', self.html)
        self.assertNotIn('href="#mqtt"', self.html)
        calls = self.html.split('<section id="calls"', 1)[1].split('<section id="media"', 1)[0]
        self.assertIn("<h3>Ruf & NexusHome</h3>", calls)
        self.assertIn("<h3>MQTT & ioBroker</h3>", calls)
        self.assertIn('id="mqtt_server"', calls)

    def test_night_mode_only_hides_technical_gpio_in_expert_mode(self):
        self.assertNotIn("Kamera-Nachlauf", self.html)
        self.assertNotIn("IR-Hardware", self.html)
        self.assertIn("<strong>Nachtmodus</strong>", self.html)
        self.assertIn('data-visible-when-checked="camera_auto_night"', self.html)
        self.assertIn('id="ir_led_enable_pin"', self.html)
        self.assertIn("updateConditionalSettings", self.javascript)

    def test_fingerprint_enrollment_hides_sensor_slot_management(self):
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('name="newFingerprintId"', index)
        self.assertIn("wählt automatisch den ersten freien Speicherplatz", index)

    def test_brand_is_consistent_on_all_modern_pages(self):
        fingerprint_path = 'M12 3a7 7 0 0 0-7 7'
        smooth_lower_left_path = 'M12 6.5A3.5 3.5 0 0 0 8.5 10c0 4.5-1 7.5-3 10'
        overlapping_lower_left_path = 'M8 20c-1.8-2.1-2.8-4.6-2.8-7.2'
        for filename in (
            "index.html",
            "video.html",
            "settings.html",
            "visitors.html",
            "console.html",
            "login.html",
        ):
            page = (ROOT / filename).read_text(encoding="utf-8")
            self.assertIn("<strong>NexusEntry</strong>", page, filename)
            self.assertIn("<small>Smart Entry Station</small>", page, filename)
            self.assertIn(fingerprint_path, page, filename)
            self.assertIn(smooth_lower_left_path, page, filename)
            self.assertNotIn(overlapping_lower_left_path, page, filename)
            self.assertNotIn("<strong>%HOSTNAME%</strong>", page, filename)


if __name__ == "__main__":
    unittest.main()
