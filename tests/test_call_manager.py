import sys
import types
import time
import unittest
from unittest.mock import patch, Mock

paho = types.ModuleType("paho")
paho_mqtt = types.ModuleType("paho.mqtt")
paho_client = types.ModuleType("paho.mqtt.client")
paho.mqtt = paho_mqtt
paho_mqtt.client = paho_client
sys.modules.setdefault("paho", paho)
sys.modules.setdefault("paho.mqtt", paho_mqtt)
sys.modules.setdefault("paho.mqtt.client", paho_client)

from main import CallManager, IRLedController
from SettingsManager import AppSettings


class FakeMqtt:
    def __init__(self):
        self.messages = []

    def publish(self, topic, value):
        self.messages.append((topic, value))


class FakeSpeaker:
    def __init__(self, actions=None):
        self.actions = actions
        self.played_path = None

    def play(self, path, started_event=None, cancel_event=None):
        self.played_path = path
        if self.actions is not None:
            self.actions.append("audio")
        if started_event is not None:
            started_event.set()

    def stop_ringtone(self):
        return None

    def mute(self):
        return None


class FakeEvents:
    def __init__(self):
        self.messages = []

    def send(self, event, payload):
        self.messages.append((event, payload))


class FakeStatus:
    def __init__(self):
        self.messages = []

    def add(self, message, level="info"):
        self.messages.append((message, level))


class FakeGPIO:
    OUT = "out"
    LOW = 0
    HIGH = 1

    def __init__(self):
        self.levels = {}

    def setup(self, pin, _mode, initial):
        self.levels[pin] = initial

    def output(self, pin, level):
        self.levels[pin] = level


class FakeIRLeds:
    def __init__(self):
        self.actions = []

    def pause_for_probe(self):
        self.actions.append("pause")
        return True

    def set_night_mode(self, night):
        self.actions.append(("night", night))

    def restore(self, enabled):
        self.actions.append(("restore", enabled))


class IRLedControllerTests(unittest.TestCase):
    def test_automatic_output_follows_cached_and_refreshed_night_mode(self):
        gpio = FakeGPIO()
        settings = AppSettings(
            irLedEnablePin=18,
            irLedAuto=True,
            cameraAutoNight=True,
        )
        with patch("main.cached_mode", return_value=(True, 4.2, "test")):
            controller = IRLedController(gpio, settings, FakeStatus())

        self.assertEqual(gpio.levels[18], gpio.HIGH)
        previous = controller.pause_for_probe()
        self.assertTrue(previous)
        self.assertEqual(gpio.levels[18], gpio.LOW)
        controller.restore(previous)
        self.assertEqual(gpio.levels[18], gpio.HIGH)
        controller.set_night_mode(False)
        self.assertEqual(gpio.levels[18], gpio.LOW)

    def test_manual_output_is_persistent_and_ignores_night_updates(self):
        gpio = FakeGPIO()
        settings = AppSettings(
            irLedEnablePin=18,
            irLedAuto=False,
            irLedManualEnabled=True,
        )
        controller = IRLedController(gpio, settings, FakeStatus())

        self.assertEqual(gpio.levels[18], gpio.HIGH)
        controller.set_night_mode(False)
        self.assertEqual(gpio.levels[18], gpio.HIGH)
        self.assertFalse(controller.apply_mode(False, False))
        self.assertEqual(gpio.levels[18], gpio.LOW)
        with patch("main.cached_mode", return_value=(True, 4.2, "test")):
            self.assertTrue(controller.apply_mode(True, False))
        self.assertEqual(gpio.levels[18], gpio.HIGH)

    def test_reserved_gpio_is_not_configured(self):
        gpio = FakeGPIO()
        status = FakeStatus()
        IRLedController(
            gpio,
            AppSettings(irLedEnablePin=25, irLedAuto=True),
            status,
        )

        self.assertNotIn(25, gpio.levels)
        self.assertTrue(any("bereits belegt" in message for message, _ in status.messages))


class CallManagerTests(unittest.TestCase):
    def test_answered_call_expires_without_phone_hangup(self):
        manager = self.manager()
        call = manager.ring()
        try:
            manager.command('answer', 'alice', call['callId'])
            self.assertIsNotNone(manager._timer)
            manager._deadline = time.monotonic() - 1
            manager.check_timeout()
            self.assertIsNone(manager.snapshot())
            self.assertEqual(manager.mqtt.messages[-2][1]['endReason'], 'duration-limit')
            self.assertNotEqual(manager.ring()['callId'], call['callId'])
        finally:
            manager.end('test')

    def test_repeat_ring_preserves_answered_call_and_does_not_extend_deadline(self):
        manager = self.manager()
        first = manager.ring()
        try:
            manager.command('answer', 'alice', first['callId'])
            # The cancelled ringing timer may already have started running.
            manager._expire(first['callId'], 'timeout')
            self.assertEqual(manager.snapshot()['state'], 'answered')
            deadline, timer = manager._deadline, manager._timer
            manager.ring_handler = Mock()
            second = manager.ring()
            self.assertEqual(second['callId'], first['callId'])
            self.assertEqual(second['state'], 'answered')
            self.assertEqual(second['answeredBy'], 'alice')
            self.assertEqual(manager._deadline, deadline)
            self.assertIs(manager._timer, timer)
            manager.ring_handler.assert_called_once()
            self.assertEqual(manager.mqtt.messages[-1][0], 'ring/event')
            manager._expire('old-call', 'duration-limit')
            self.assertEqual(manager.snapshot()['callId'], second['callId'])
        finally:
            manager.end('test')

    def test_failed_end_publication_still_releases_call(self):
        manager = self.manager()
        manager.ring()
        manager.mqtt.publish = Mock(side_effect=RuntimeError('offline'))
        manager.end('test')
        self.assertIsNone(manager.snapshot())

    def manager(self, users="alice"):
        speaker = FakeSpeaker()
        speaker.stop_ringtone = Mock()
        manager = CallManager(AppSettings(jarvisUsers=users, ringCooldownSeconds=0), FakeMqtt(), speaker, FakeEvents(), FakeStatus())
        manager._mode_probe_timer.cancel()
        manager._start_prewarm = lambda: None
        manager._stop_prewarm = lambda: None
        manager._schedule_mode_probe = lambda *args: None
        return manager

    def test_test_call_uses_saved_recipients_and_preserves_a_running_call(self):
        manager = self.manager("alice,bob")
        manager.visitors = Mock()
        manager.ring_handler = Mock()
        try:
            call = manager.ring("test")
            self.assertEqual(call["targetUsers"], ["alice"])
            self.assertIn(("call/event", call), manager.mqtt.messages)
            manager.visitors.capture_async.assert_called_once_with("test", call["callId"])
            manager.ring_handler.assert_not_called()
            time.sleep(0.05)
            self.assertIsNone(manager.speaker.played_path)
            self.assertNotIn(("ring", "on"), manager.mqtt.messages)
            self.assertFalse(manager.accepts(call["callId"], "bob"))
            with self.assertRaisesRegex(ValueError, "läuft bereits"):
                manager.ring("test")
            self.assertEqual(manager.snapshot()["callId"], call["callId"])
            manager.end("test")
            manager.configure_ring_cooldown(60)
            with self.assertRaisesRegex(ValueError, "Cooldown"):
                manager.ring("test")
        finally:
            manager.end("test")

    def test_cooldown_suppresses_repeat_and_applies_without_restart(self):
        manager = self.manager()
        manager.configure_ring_cooldown(5)
        manager.ring_handler = Mock()
        with patch('main.time.monotonic', return_value=100) as clock:
            first = manager.ring()
            try:
                manager.command('answer', 'alice', first['callId'])
                clock.return_value = 104.9
                self.assertEqual(manager.ring()['callId'], first['callId'])
                self.assertEqual(manager.ring_handler.call_count, 1)
                clock.return_value = 105
                manager.ring()
                self.assertEqual(manager.ring_handler.call_count, 2)
                manager.configure_ring_cooldown(0)
                manager.ring()
                self.assertEqual(manager.ring_handler.call_count, 3)
            finally:
                manager.end('test')

    def test_recipient_updates_apply_to_next_ring_without_restart(self):
        manager = self.manager()
        manager.configure_recipients("alice,bob")
        call = manager.ring()
        try:
            self.assertEqual(call["targetUsers"], ["alice", "bob"])
            self.assertTrue(manager.accepts(call["callId"], "bob"))
        finally:
            manager.end("test")

    def test_active_call_keeps_original_recipients_after_configuration_change(self):
        manager = self.manager()
        first = manager.ring()
        try:
            manager.configure_recipients("alice,bob")
            self.assertFalse(manager.accepts(first["callId"], "bob"))
            self.assertFalse(manager.command("answer", "bob", first["callId"]))
        finally:
            manager.end("test")
        second = manager.ring()
        try:
            self.assertEqual(second["targetUsers"], ["alice", "bob"])
        finally:
            manager.end("test")

    def test_first_answer_cancels_ringback_and_cannot_be_overwritten(self):
        manager = self.manager("alice,bob")
        call = manager.ring()
        try:
            self.assertTrue(manager.command("answer", "bob", call["callId"]))
            self.assertTrue(manager._ringtone_cancel.is_set())
            manager.speaker.stop_ringtone.assert_called_once()
            self.assertTrue(manager.command("answer", "alice", call["callId"]))
            self.assertFalse(manager.command("reject", "alice", call["callId"]))
            self.assertEqual(manager.snapshot()["answeredBy"], "bob")
            self.assertTrue(manager.command("answer", "bob", call["callId"]))
            manager.speaker.stop_ringtone.assert_called_once()
        finally:
            manager.end("test")

    def test_ir_state_and_mode_are_restored_on_every_end_path(self):
        for automatic in (False, True):
            for enabled in (False, True):
                for ending in ("end", "reject", "hangup", "timeout"):
                    with self.subTest(automatic=automatic, enabled=enabled, ending=ending), patch("main.cached_mode", return_value=(enabled, 1, "test")):
                        settings = AppSettings(irLedEnablePin=18, irLedAuto=automatic, irLedManualEnabled=enabled)
                        ir = IRLedController(FakeGPIO(), settings, FakeStatus())
                        before = ir.snapshot_mode()
                        manager = CallManager(settings, FakeMqtt(), FakeSpeaker(), FakeEvents(), FakeStatus(), ir)
                        manager._mode_probe_timer.cancel()
                        manager._start_prewarm = lambda: None
                        manager._stop_prewarm = lambda: None
                        manager._schedule_mode_probe = lambda *args: None
                        manager.ring()
                        manager.command("toggleir")
                        self.assertNotEqual(ir.enabled, enabled)
                        if ending == "timeout":
                            manager.end(ending)
                        else:
                            manager.command(ending)
                        self.assertEqual(ir.snapshot_mode(), before)
                        self.assertIsNone(manager._ir_before_call)
                        manager.end("end")
                        self.assertEqual(ir.snapshot_mode(), before)

    def test_audio_prewarm_only_runs_during_call_and_is_released(self):
        manager = CallManager(AppSettings(), FakeMqtt(), FakeSpeaker(),
                              FakeEvents(), FakeStatus())
        manager._mode_probe_timer.cancel()
        manager._schedule_mode_probe = lambda _delay=10: None
        manager._prewarm_process = Mock()
        manager._prewarm_process.poll.return_value = None
        audio = Mock()
        audio.poll.return_value = None
        with patch("main.RtspWarmup", return_value=audio) as start:
            manager._start_prewarm()
            start.assert_not_called()
            manager._active = {"state": "ringing", "callId": "test"}
            manager._start_prewarm()
            manager._start_prewarm()
            start.assert_called_once()
            self.assertEqual("rtsp://127.0.0.1:8554/doorbell?audio", start.call_args.args[0])
            manager.end("test")
        audio.terminate.assert_called_once()
        self.assertIsNone(manager._audio_prewarm_process)

    def test_video_prewarm_uses_in_process_rtsp_client(self):
        manager = CallManager(AppSettings(), FakeMqtt(), FakeSpeaker(),
                              FakeEvents(), FakeStatus())
        manager._mode_probe_timer.cancel()
        manager._schedule_mode_probe = lambda _delay=10: None
        video = Mock()
        video.poll.return_value = None
        with patch("main.RtspWarmup", return_value=video) as start, \
                patch("main.subprocess.Popen") as popen:
            manager._start_prewarm()
            manager._start_prewarm()
            start.assert_called_once_with("rtsp://127.0.0.1:8554/doorbell?video")
            popen.assert_not_called()
            manager._stop_prewarm(force=True)
        video.terminate.assert_called_once()
        self.assertIsNone(manager._prewarm_process)

    def test_active_call_is_not_replaced_by_repeated_trigger(self):
        mqtt = FakeMqtt()
        events = FakeEvents()
        status = FakeStatus()
        manager = CallManager(
            AppSettings(jarvisUsers="alice"),
            mqtt,
            FakeSpeaker(),
            events,
            status,
        )
        manager._mode_probe_timer.cancel()
        manager._mode_probe_timer = None
        manager._start_prewarm = lambda: None
        manager._stop_prewarm = lambda: None
        manager._schedule_mode_probe = lambda _delay=10: None

        first = manager.ring("button")
        self.assertIn("media=video+audio", first["mediaUrl"])
        self.assertNotIn("microphone", first["mediaUrl"])
        self.assertIn("src=doorbell_talk", first["talkUrl"])
        self.assertIn("media=microphone", first["talkUrl"])
        self.assertEqual(first["streamUrl"].split("media=", 1)[1], "video")
        repeated = manager.ring("unknown-fingerprint")

        self.assertEqual(repeated["callId"], first["callId"])
        self.assertEqual(len(events.messages), 1)
        self.assertEqual(
            sum(1 for topic, value in mqtt.messages if topic == "ring" and value == "on"),
            1,
        )
        self.assertEqual(len([m for m in mqtt.messages if m[0] == 'call/event']), 1)
        manager.end("test")

    def test_ringtone_camera_and_signaling_start_without_blocking_each_other(self):
        actions = []
        speaker = FakeSpeaker(actions)
        visitors = types.SimpleNamespace(
            capture_async=lambda _reason, _call_id: actions.append("visitor")
        )
        manager = CallManager(
            AppSettings(jarvisUsers="alice"),
            FakeMqtt(),
            speaker,
            FakeEvents(),
            FakeStatus(),
            None,
            visitors,
        )
        manager._mode_probe_timer.cancel()
        manager._mode_probe_timer = None
        manager._start_prewarm = lambda: actions.append("camera")
        manager._stop_prewarm = lambda: None
        manager._schedule_mode_probe = lambda _delay=10: None

        manager.ring("button")

        self.assertIn("camera", actions)
        self.assertIn("visitor", actions)
        self.assertLess(actions.index("camera"), actions.index("visitor"))
        for _ in range(20):
            if speaker.played_path is not None:
                break
            time.sleep(0.01)
        self.assertEqual(speaker.played_path.name, "klingel.wav")
        manager.end("test")

    def test_successful_low_light_probe_updates_ir_output(self):
        ir_leds = FakeIRLeds()
        manager = CallManager(
            AppSettings(),
            FakeMqtt(),
            FakeSpeaker(),
            FakeEvents(),
            FakeStatus(),
            ir_leds,
        )
        manager._mode_probe_timer.cancel()
        manager._mode_probe_timer = None

        with patch(
            "main.subprocess.run",
            return_value=types.SimpleNamespace(returncode=0),
        ), patch("main.cached_mode", return_value=(True, 3.5, "test")):
            manager._refresh_camera_mode()

        self.assertEqual(ir_leds.actions, ["pause", ("night", True)])

    def test_failed_low_light_probe_restores_ir_output(self):
        ir_leds = FakeIRLeds()
        manager = CallManager(
            AppSettings(),
            FakeMqtt(),
            FakeSpeaker(),
            FakeEvents(),
            FakeStatus(),
            ir_leds,
        )
        manager._mode_probe_timer.cancel()
        manager._mode_probe_timer = None

        with patch(
            "main.subprocess.run",
            return_value=types.SimpleNamespace(returncode=1),
        ):
            manager._refresh_camera_mode()

        self.assertEqual(ir_leds.actions, ["pause", ("restore", True)])


if __name__ == "__main__":
    unittest.main()
