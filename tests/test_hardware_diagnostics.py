from array import array
import base64
import io
import subprocess
import sys
import types
import unittest
from unittest.mock import patch, Mock
from pathlib import Path
import wave

paho = types.ModuleType("paho")
paho_mqtt = types.ModuleType("paho.mqtt")
paho_client = types.ModuleType("paho.mqtt.client")
paho.mqtt = paho_mqtt
paho_mqtt.client = paho_client
sys.modules.setdefault("paho", paho)
sys.modules.setdefault("paho.mqtt", paho_mqtt)
sys.modules.setdefault("paho.mqtt.client", paho_client)

from main import (
    DOOR_OPENER_PIN,
    DoorbellController,
    EventHub,
    IRLedController,
    SpeakerController,
    StatusLog,
    alsa_device_is_listed,
    MicrophoneTestRecorder,
)
from SettingsManager import AppSettings, SettingsManager


class FakeGPIO:
    BCM = 11
    IN = 1
    OUT = 0
    LOW = 0
    HIGH = 1
    PUD_UP = 22
    PUD_DOWN = 21
    FALLING = 31
    BOTH = 33

    def __init__(self):
        self.levels = {}
        self.setups = {}
        self.outputs = []

    def setup(self, pin, mode, initial=None, pull_up_down=None):
        self.setups[pin] = (mode, pull_up_down)
        if initial is not None:
            self.levels[pin] = initial
        elif pull_up_down == self.PUD_UP:
            self.levels.setdefault(pin, self.HIGH)
        elif pull_up_down == self.PUD_DOWN:
            self.levels.setdefault(pin, self.LOW)

    def input(self, pin):
        return self.levels.get(pin, self.HIGH)

    def output(self, pin, level):
        self.levels[pin] = level
        self.outputs.append((pin, level))


class FakeStatus:
    def __init__(self):
        self.messages = []

    def add(self, message, level="info"):
        self.messages.append((message, level))


class FakeMQTT:
    def __init__(self):
        self.messages = []

    def publish(self, topic, value):
        self.messages.append((topic, value))


class FakeSpeaker:
    def __init__(self):
        self.tested = 0
        self.played_pcm = []
        self.played_wavs = []

    def test_tone(self):
        self.tested += 1

    def play_pcm(self, pcm, sample_rate, channels, normalize=False):
        self.played_pcm.append((pcm, sample_rate, channels, normalize))
        return 1.5

    def play_wav(self, path):
        self.played_wavs.append(path)


class FakeCall:
    def __init__(self):
        self.calls = []

    def ring(self, source):
        self.calls.append(source)


class NexusEntryConfigurationTests(unittest.TestCase):
    def test_board_defaults_match_the_fixed_nexusentry_board(self):
        settings = AppSettings()

        self.assertEqual(settings.speakerEnablePin, 1)
        self.assertTrue(settings.speakerEnableActiveHigh)
        self.assertEqual(settings.bellPin, 23)
        self.assertFalse(settings.bellActiveLow)
        self.assertEqual(settings.audioCaptureDevice, "plughw:CARD=sndrpigooglevoi,DEV=0")
        self.assertEqual(settings.audioCaptureChannel, 1)
        self.assertEqual(settings.speakerPlaybackChannel, 2)
        self.assertEqual(settings.speakerVolumePercent, 100)
        self.assertEqual(settings.ringtoneVolumePercent, 100)
        self.assertEqual(settings.audioPlaybackDevice, "default")
        self.assertEqual(settings.auxInput1Pin, 17)
        self.assertEqual(settings.auxInput2Pin, 27)
        self.assertEqual(settings.irLedEnablePin, 26)
        self.assertEqual(SettingsManager._fixed_pin(None, 26), 26)
        self.assertEqual(SettingsManager._fixed_pin("18", 26), 18)
    def test_alsa_default_route_counts_as_available(self):
        output = """null
    Discard all samples
default:CARD=Headphones
    bcm2835 Headphones
plughw:CARD=sndrpigooglevoi,DEV=0
    Google voiceHAT SoundCard
"""
        self.assertTrue(alsa_device_is_listed(output, "default"))
        self.assertTrue(alsa_device_is_listed(output, "plughw:CARD=sndrpigooglevoi,DEV=0"))
        self.assertFalse(alsa_device_is_listed(output, "plughw:CARD=missing,DEV=0"))

    def test_status_log_snapshot_is_newest_first_and_bounded(self):
        status = StatusLog(EventHub(), size=2)
        with patch("builtins.print"):
            status.add("eins")
            status.add("zwei", "ok")
            status.add("drei", "warn")

        snapshot = status.snapshot()
        self.assertEqual([entry["message"] for entry in snapshot], ["drei", "zwei"])
        self.assertEqual(snapshot[0]["level"], "warn")


class HardwareDiagnosticsTests(unittest.TestCase):
    def test_ringtone_cancelled_before_worker_starts_does_not_play(self):
        import threading
        with patch.object(SpeakerController, "apply_volume", return_value=True):
            speaker = SpeakerController(FakeGPIO(), AppSettings(speakerEnablePin=None), FakeStatus())
        cancelled, started = threading.Event(), threading.Event()
        cancelled.set()
        filename = types.SimpleNamespace(exists=lambda: True, name="ringtone.wav")
        with patch("main.subprocess.Popen") as popen, patch("main.subprocess.run") as run:
            speaker.play(filename, started, cancelled)
        self.assertTrue(started.is_set())
        self.assertFalse(speaker._ringtone_active)
        popen.assert_not_called()
        run.assert_not_called()

    def test_mqtt_call_requires_current_call_id_and_recipient(self):
        import json
        controller, *_ = self.make_controller()
        controller._clear_command_topic = Mock()
        controller.call.accepts = Mock(side_effect=lambda call_id, user: call_id == "current" and user == "bob")
        controller.call.command = Mock()
        controller.open_door = Mock()
        for call_id, user in (("old", "bob"), ("", "bob"), ("current", ""), ("current", "unknown")):
            controller.mqtt_message("fingerprintDoorbell/call/command", json.dumps({"action": "openDoor", "callId": call_id, "user": user}))
        controller.open_door.assert_not_called()
        controller.mqtt_message("fingerprintDoorbell/call/command", json.dumps({"action": "answer", "callId": "current", "user": "bob"}))
        controller.call.command.assert_called_once_with("answer", "bob", "current")

    def test_live_microphone_recording_creates_replayable_wav_and_cleans_it_up(self):
        mono = array("h", [4600, 5400, 4800, 5200] * 1200)
        samples = array(
            "h", (value for sample in mono for value in (sample, 0))
        ).tobytes()

        class FakeCaptureProcess:
            def __init__(self):
                self.stdout = io.BytesIO(samples)
                self.stderr = io.BytesIO(b"")
                self.returncode = 0

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return self.returncode

            def terminate(self):
                self.returncode = -15

            def kill(self):
                self.returncode = -9

        recorder = MicrophoneTestRecorder(
            "plughw:9,0", gain_percent=200, high_pass_enabled=False
        )
        with patch("main.subprocess.Popen", return_value=FakeCaptureProcess()) as popen:
            started = recorder.start()
            recorder._state["thread"].join(timeout=2)
            result = recorder.stop(started["sessionId"])

        self.assertIn("plughw:9,0", popen.call_args.args[0])
        self.assertEqual(popen.call_args.args[0][0], "arecord")
        self.assertIn(["-c", "2"], [popen.call_args.args[0][i:i + 2] for i in range(len(popen.call_args.args[0]) - 1)])
        self.assertTrue(result["hasAudio"])
        self.assertGreater(result["peakPercent"], 0)
        self.assertEqual(result["captureChannel"], 1)
        self.assertAlmostEqual(result["dcOffset"], 10000, delta=1)
        self.assertEqual(result["gainPercent"], 200)
        self.assertFalse(result["highPassEnabled"])
        self.assertEqual(result["playbackGain"], 1)
        recording = recorder.audio_path(started["sessionId"])
        with wave.open(str(recording), "rb") as wav_file:
            self.assertEqual(wav_file.getnchannels(), 1)
            self.assertEqual(wav_file.getframerate(), 48000)
            self.assertGreater(wav_file.getnframes(), 0)
            normalized = array("h")
            normalized.frombytes(wav_file.readframes(wav_file.getnframes()))
            self.assertAlmostEqual(sum(normalized) / len(normalized), 0, delta=1)
            self.assertGreater(max(normalized), (max(mono) - 5000) * 1.9)
        self.assertTrue(recorder.cleanup(started["sessionId"]))
        self.assertFalse(recording.exists())

    def test_microphone_recording_can_play_over_configured_speaker_channel(self):
        controller, _gpio, _status, _mqtt, speaker, _call = self.make_controller(
            AppSettings(speakerPlaybackChannel=2)
        )
        controller.microphone_test = types.SimpleNamespace(
            audio_path=lambda session_id: "recording.wav"
        )

        result = controller.play_microphone_test("session")

        self.assertTrue(result["ok"])
        self.assertEqual(result["playbackChannel"], 2)
        self.assertEqual(speaker.played_wavs, ["recording.wav"])

    def test_microphone_test_refreshes_saved_gain_and_filter_without_restart(self):
        controller, *_rest = self.make_controller(
            AppSettings(microphoneGainPercent=100)
        )
        original = SettingsManager.appSettings
        try:
            SettingsManager.appSettings = AppSettings(
                microphoneGainPercent=275,
                microphoneHighPassEnabled=False,
                microphoneHighPassCutoffHz=70,
            )
            controller.microphone_test.start = lambda: {
                "gainPercent": controller.microphone_test.gain_percent,
                "highPassEnabled": controller.microphone_test.high_pass_enabled,
                "highPassCutoffHz": controller.microphone_test.high_pass_cutoff_hz,
            }
            result = controller.start_microphone_test()
            self.assertEqual(result["gainPercent"], 275)
            self.assertFalse(result["highPassEnabled"])
            self.assertEqual(result["highPassCutoffHz"], 70)
        finally:
            controller._finish_microphone_test()
            SettingsManager.appSettings = original

    def make_controller(self, settings=None):
        gpio = FakeGPIO()
        status = FakeStatus()
        mqtt = FakeMQTT()
        speaker = FakeSpeaker()
        call = FakeCall()
        controller = DoorbellController(
            gpio,
            settings or AppSettings(),
            mqtt,
            speaker,
            call,
            status,
            types.SimpleNamespace(send=lambda *_args: None),
        )
        return controller, gpio, status, mqtt, speaker, call

    def test_aux_inputs_use_individual_pullups_and_reject_reserved_pin(self):
        controller, gpio, status, *_rest = self.make_controller(
            AppSettings(auxInput1Pin=17, auxInput2Pin=DOOR_OPENER_PIN)
        )

        controller._setup_aux_inputs()

        self.assertEqual(controller._aux_inputs, {"input1": 17})
        self.assertEqual(gpio.setups[17], (gpio.IN, gpio.PUD_UP))
        self.assertNotIn(DOOR_OPENER_PIN, gpio.setups)
        self.assertTrue(any("bereits belegt" in message for message, _ in status.messages))

    def test_manual_fingerprint_reset_is_exclusive_and_reports_result(self):
        controller, *_ = self.make_controller()
        with patch("main.FingerprintManager.softReset", return_value=True) as reset:
            with controller._operation_lock:
                self.assertFalse(controller.run_hardware_test("fingerprint-reset")["ok"])
                reset.assert_not_called()
            self.assertTrue(controller.run_hardware_test("fingerprint-reset")["ok"])
            reset.assert_called_once_with()
        self.assertFalse(controller._hardware_test_active.is_set())
        self.assertFalse(controller._operation_lock.locked())

    def test_touch_during_health_probe_is_scanned_after_probe(self):
        controller, gpio, *_ = self.make_controller()
        gpio.levels[24] = gpio.LOW
        controller.fingerprint_health.probing.set()
        calls = []
        def delay(_duration):
            calls.append(_duration)
            if len(calls) == 2:
                controller.fingerprint_health.probing.clear()
        with patch("main.time.sleep", side_effect=delay), patch.object(controller, "start_scan") as scan:
            controller._confirm_touch()
        scan.assert_called_once_with()
        self.assertEqual(calls, [0.06, 0.02])

    def test_button_diagnostic_suppresses_the_normal_call_callback(self):
        settings = AppSettings(bellPin=23, bellActiveLow=False)
        controller, gpio, _status, _mqtt, _speaker, call = self.make_controller(settings)
        gpio.levels[23] = gpio.HIGH
        controller._hardware_test_active.set()

        controller._evaluate_bell_state(0)

        self.assertEqual(call.calls, [])

    def test_relay_test_always_returns_output_to_low(self):
        controller, gpio, _status, mqtt, *_rest = self.make_controller()
        with patch("main.time.sleep", return_value=None):
            result = controller.run_hardware_test("relay")

        self.assertTrue(result["ok"])
        self.assertEqual(
            gpio.outputs[-2:],
            [(DOOR_OPENER_PIN, gpio.HIGH), (DOOR_OPENER_PIN, gpio.LOW)],
        )
        self.assertEqual(mqtt.messages, [])

    def test_door_request_is_a_resetting_signal_without_relay_by_default(self):
        for source in ("fingerprint:1", "Jarvis:user", "web"):
            controller, gpio, _status, mqtt, *_rest = self.make_controller()
            with patch("main.time.sleep", return_value=None):
                controller._request_door_open(source)
            self.assertEqual([value for topic, value in mqtt.messages if topic == "door/openRequested"], ["true", "false"])
            self.assertEqual(gpio.outputs, [])
            event = next(value for topic, value in mqtt.messages if topic == "door/openEvent")
            self.assertEqual(event["source"], source)
            self.assertTrue(event["requestId"])

    def test_relay_role_separates_bell_from_opening(self):
        for role in ("disabled", "bell", "mqtt", "door"):
            controller, gpio, _status, mqtt, *_rest = self.make_controller(AppSettings(relayAction=role))
            with patch("main.time.sleep", return_value=None):
                controller._request_door_open("Jarvis:user")
            self.assertEqual(len(gpio.outputs), 2 if role == "door" else 0)
            with patch("main.threading.Thread") as thread:
                controller._relay_on_ring()
            self.assertEqual(thread.called, role == "bell")

    def test_request_signal_is_reset_if_local_relay_fails(self):
        controller, _gpio, _status, mqtt, *_rest = self.make_controller(AppSettings(relayAction="door"))
        with patch.object(controller, "_pulse_door_opener", side_effect=RuntimeError("GPIO failed")):
            with self.assertRaises(RuntimeError):
                controller._request_door_open("web")
        self.assertIn(("door/openRequested", "false"), mqtt.messages)
        self.assertFalse(controller._open_request_lock.locked())

    def test_camera_test_returns_transient_jpeg_preview(self):
        frame = b"\xff\xd8camera-test\xff\xd9"
        controller, _gpio, _status, _mqtt, _speaker, _call = self.make_controller()
        controller._camera_snapshot = lambda: frame

        result = controller.run_hardware_test("camera")

        self.assertTrue(result["ok"])
        self.assertEqual(result["bytes"], len(frame))
        prefix, encoded = result["imageData"].split(",", 1)
        self.assertEqual(prefix, "data:image/jpeg;base64")
        self.assertEqual(base64.b64decode(encoded), frame)

    def test_microphone_test_reports_measured_signal(self):
        controller, _gpio, _status, _mqtt, speaker, _call = self.make_controller(
            AppSettings(audioCaptureDevice="plughw:9,0")
        )
        mono = array("h", [0, 1000, -1000, 500] * 4000)
        stereo = array("h", (value for sample in mono for value in (sample, 0)))
        completed = subprocess.CompletedProcess([], 0, stdout=stereo.tobytes(), stderr=b"")

        with patch("main.subprocess.run", return_value=completed) as run:
            result = controller.run_hardware_test("microphone")

        self.assertTrue(result["ok"])
        self.assertGreater(result["levelPercent"], 0)
        self.assertIn("plughw:9,0", run.call_args.args[0])
        self.assertEqual(speaker.played_pcm, [(mono.tobytes(), 48000, 1, True)])
        self.assertEqual(result["captureChannel"], 1)
        self.assertEqual(result["playbackGain"], 1.5)
        self.assertEqual(result["playbackChannel"], 2)
        self.assertEqual(result["playbackRate"], 48000)

    def test_speaker_test_uses_speaker_controller(self):
        controller, _gpio, _status, _mqtt, speaker, _call = self.make_controller()

        result = controller.run_hardware_test("speaker")

        self.assertTrue(result["ok"])
        self.assertEqual(speaker.tested, 1)

    def test_speaker_volume_uses_a_practical_logarithmic_curve(self):
        self.assertEqual(SpeakerController._mixer_volume_argument(100), "4.00dB")
        self.assertEqual(SpeakerController._mixer_volume_argument(50), "-2.02dB")
        self.assertEqual(SpeakerController._mixer_volume_argument(10), "-16.00dB")
        self.assertEqual(SpeakerController._mixer_volume_argument(0), "0%")

    def test_speaker_controller_uses_default_route_and_pcm_volume(self):
        gpio = FakeGPIO()
        status = FakeStatus()
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch("main.subprocess.run", return_value=completed) as run:
            speaker = SpeakerController(
                gpio,
                AppSettings(
                    audioPlaybackDevice="default",
                    speakerEnablePin=1,
                    speakerVolumePercent=64,
                ),
                status,
            )
            speaker.test_tone()

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            commands[0],
            ["amixer", "-D", "default", "sset", "PCM", "--", "0.12dB"],
        )
        self.assertEqual(
            commands[1],
            ["speaker-test", "-c", "2", "-t", "wav", "-s", "2", "-l", "1"],
        )
        pcm = b"\x00\x00\x10\x00"
        with patch(
            "main.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        ) as pcm_run, patch("main.time.sleep", return_value=None):
            gain = speaker.play_pcm(
                pcm,
                sample_rate=48000,
                channels=1,
                normalize=True,
            )
        command = pcm_run.call_args.args[0]
        self.assertEqual(
            command[:8],
            ["speaker-test", "-D", "default", "-c", "2", "-t", "wav", "-w"],
        )
        self.assertTrue(command[8].endswith(".wav"))
        self.assertEqual(command[9:], ["-s", "2"])
        self.assertEqual(gain, 12.0)
        self.assertEqual(gpio.outputs[-1], (1, gpio.LOW))

    def test_ringback_follows_single_bell_and_stops_on_cancel(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), patch("main.subprocess.run"), patch("main.time.sleep"):
                speaker = SpeakerController(FakeGPIO(), AppSettings(ringtoneRepeatEnabled=enabled), FakeStatus())
                bell, freitone = Mock(), Mock()
                bell.poll.return_value = 0
                bell.returncode = 0
                bell.communicate.return_value = (b"", b"")
                freitone.poll.return_value = None
                freitone.returncode = -15
                freitone.communicate.return_value = (b"", b"")
                def launch(command, **kwargs):
                    if command[0] == "speaker-test":
                        self.assertEqual(command[-2:], ["-l", "1"])
                        return bell
                    self.assertTrue(command[1].endswith("ringback.py"))
                    speaker._cancel.set()
                    return freitone
                with patch("main.subprocess.Popen", side_effect=launch) as popen, patch.object(Path, "exists", return_value=True):
                    speaker.play(Path("bell.wav"))
                self.assertEqual(popen.call_count, 2 if enabled else 1)
                if enabled:
                    freitone.terminate.assert_called_once()
                self.assertIsNone(speaker._ringtone_process)
                self.assertFalse(speaker._ringtone_active)

    def test_ir_enable_test_restores_previous_output(self):
        gpio = FakeGPIO()
        status = FakeStatus()
        ir_leds = IRLedController(
            gpio,
            AppSettings(irLedEnablePin=26, irLedAuto=False),
            status,
        )
        controller, _gpio, _status, _mqtt, _speaker, call = self.make_controller()
        call.ir_leds = ir_leds

        with patch("main.time.sleep", return_value=None):
            result = controller.run_hardware_test("ir")

        self.assertTrue(result["ok"])
        self.assertEqual(result["gpio"], 26)
        self.assertEqual(gpio.outputs[-2:], [(26, gpio.HIGH), (26, gpio.LOW)])
        self.assertFalse(ir_leds._enabled)

    def test_aux_input_settings_are_mqtt_configurable(self):
        original = SettingsManager.appSettings
        try:
            SettingsManager.appSettings = AppSettings()
            updated = SettingsManager.updatedAppSettings(
                {
                    "auxInput1Pin": "17",
                    "auxInput2Pin": 27,
                    "speakerVolumePercent": 150,
                    "ringtoneVolumePercent": -20,
                    "ringtoneRepeatEnabled": "true",
                    "audioCaptureChannel": 9,
                    "speakerPlaybackChannel": 0,
                    "microphoneHighPassEnabled": False,
                    "microphoneHighPassCutoffHz": 900,
                    "microphoneGainPercent": 5000,
                }
            )
            self.assertEqual(updated.auxInput1Pin, 17)
            self.assertEqual(updated.auxInput2Pin, 27)
            self.assertEqual(updated.speakerVolumePercent, 100)
            self.assertEqual(updated.ringtoneVolumePercent, 0)
            self.assertTrue(updated.ringtoneRepeatEnabled)
            self.assertEqual(updated.audioCaptureChannel, 2)
            self.assertEqual(updated.speakerPlaybackChannel, 1)
            self.assertFalse(updated.microphoneHighPassEnabled)
            self.assertEqual(updated.microphoneHighPassCutoffHz, 500)
            self.assertEqual(updated.microphoneGainPercent, 4000)
        finally:
            SettingsManager.appSettings = original


if __name__ == "__main__":
    unittest.main()
