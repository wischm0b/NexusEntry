import base64
import json
import sys
import types
import unittest
from unittest.mock import Mock

paho = types.ModuleType("paho")
paho_mqtt = types.ModuleType("paho.mqtt")
paho_client = types.ModuleType("paho.mqtt.client")
paho.mqtt = paho_mqtt
paho_mqtt.client = paho_client
sys.modules.setdefault("paho", paho)
sys.modules.setdefault("paho.mqtt", paho_mqtt)
sys.modules.setdefault("paho.mqtt.client", paho_client)

from main import CallManager
from notify import RingNotifier, valid_notify_url
from SettingsManager import AppSettings, SettingsManager
from test_call_manager import FakeEvents, FakeMqtt, FakeSpeaker, FakeStatus

CALL = {
    "callId": "abc",
    "reason": "button",
    "createdAt": 1700000000,
    "expiresAt": 1700000045,
    "videoUrl": "https://door.example/video.html",
    "previewUrl": "https://door.example/api/call-preview?callId=abc",
}


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return b"{}"


class Recorder:
    def __init__(self, error=None):
        self.requests = []
        self.error = error

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        return FakeResponse()


def notifier(opener, frame=None, **settings):
    values = {"notifyType": "ntfy", "notifyUrl": "https://ntfy.example/door"}
    values.update(settings)
    status = FakeStatus()
    return RingNotifier(AppSettings(**values), status, (lambda: frame), opener), status


class RingNotifierTests(unittest.TestCase):
    def test_off_or_invalid_url_is_not_configured(self):
        self.assertFalse(RingNotifier(AppSettings(), FakeStatus()).configured)
        self.assertFalse(notifier(Recorder(), notifyUrl="ntfy.sh/door")[0].configured)
        self.assertIsNone(RingNotifier(AppSettings(), FakeStatus()).send_async(CALL))
        self.assertFalse(valid_notify_url("ftp://x/y"))

    def test_ntfy_text_message_with_click_link_and_token(self):
        opener = Recorder()
        sender, status = notifier(opener, notifyToken="tk_secret")
        self.assertTrue(sender.send(CALL))
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://ntfy.example/door")
        self.assertEqual(request.get_header("Click"), CALL["videoUrl"])
        self.assertEqual(request.get_header("Priority"), "high")
        self.assertEqual(request.get_header("Authorization"), "Bearer tk_secret")
        title = request.get_header("Title")
        self.assertTrue(title.startswith("=?UTF-8?B?"))
        self.assertEqual(base64.b64decode(title[10:-2]).decode(), "Es klingelt an der Tür")
        self.assertIn("Livebild", request.data.decode())
        self.assertEqual(status.messages[-1][1], "ok")

    def test_ntfy_snapshot_is_uploaded_as_attachment(self):
        opener = Recorder()
        sender, _ = notifier(opener, frame=b"\xff\xd8jpeg\xff\xd9", notifySnapshot=True)
        sender.send(CALL, test=True)
        request = opener.requests[0]
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.data, b"\xff\xd8jpeg\xff\xd9")
        self.assertEqual(request.get_header("Filename"), "tuer.jpg")
        self.assertEqual(request.get_header("Priority"), "default")

    def test_snapshot_is_skipped_unless_enabled(self):
        opener = Recorder()
        sender, _ = notifier(opener, frame=b"\xff\xd8x\xff\xd9")
        sender.send(CALL)
        self.assertEqual(opener.requests[0].get_method(), "POST")

    def test_webhook_posts_call_json(self):
        opener = Recorder()
        sender, _ = notifier(opener, notifyType="webhook", notifyUrl="http://hook.example/x")
        sender.send(CALL)
        request = opener.requests[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["event"], "ring")
        self.assertEqual(payload["callId"], "abc")
        self.assertEqual(payload["videoUrl"], CALL["videoUrl"])
        self.assertFalse(payload["test"])
        self.assertNotIn("snapshotJpegBase64", payload)
        self.assertIsNone(request.get_header("Authorization"))

    def test_failure_only_warns(self):
        sender, status = notifier(Recorder(error=OSError("unreachable")))
        self.assertFalse(sender.send(CALL))
        self.assertEqual(status.messages[-1][1], "warn")


class CallWithoutJarvisTests(unittest.TestCase):
    def manager(self, users="", notify=None):
        manager = CallManager(AppSettings(jarvisUsers=users, ringCooldownSeconds=0),
                              FakeMqtt(), FakeSpeaker(), FakeEvents(), FakeStatus(), notifier=notify)
        manager._mode_probe_timer.cancel()
        manager._start_prewarm = lambda: None
        manager._stop_prewarm = lambda: None
        manager._schedule_mode_probe = lambda *args: None
        return manager

    def test_test_call_needs_some_recipient(self):
        manager = self.manager()
        with self.assertRaisesRegex(ValueError, "Benachrichtigung"):
            manager.ring("test")

    def test_test_call_without_jarvis_notifies_and_web_can_answer(self):
        notify = Mock(configured=True)
        manager = self.manager(notify=notify)
        try:
            call = manager.ring("test")
            notify.send_async.assert_called_once()
            self.assertEqual(notify.send_async.call_args.kwargs, {"test": True})
            self.assertEqual(call["targetUsers"], [])
            self.assertTrue(manager.command("answer", "web"))
            self.assertTrue(manager.command("end", "web"))
            self.assertIsNone(manager.snapshot())
        finally:
            manager.end("cleanup")

    def test_repeat_ring_does_not_notify_again(self):
        notify = Mock(configured=True)
        manager = self.manager(users="alice", notify=notify)
        try:
            manager.ring("button")
            manager.ring("button")
            self.assertEqual(notify.send_async.call_count, 1)
        finally:
            manager.end("cleanup")

    def test_jarvis_call_still_rejects_web_commands(self):
        manager = self.manager(users="alice", notify=Mock(configured=True))
        try:
            manager.ring("button")
            self.assertFalse(manager.command("answer", "web"))
        finally:
            manager.end("cleanup")


class NotifySettingsTests(unittest.TestCase):
    def test_token_is_secret_and_type_is_validated(self):
        state = SettingsManager.mqttState(AppSettings(notifyToken="tk"))
        self.assertNotIn("notifyToken", state)
        self.assertTrue(state["notifyTokenConfigured"])
        saved = SettingsManager.appSettings
        try:
            SettingsManager.appSettings = AppSettings()
            updated = SettingsManager.updatedAppSettings(
                {"notifyType": "NTFY", "notifyUrl": " https://ntfy.sh/x ", "notifySnapshot": "true"})
            self.assertEqual((updated.notifyType, updated.notifyUrl, updated.notifySnapshot),
                             ("ntfy", "https://ntfy.sh/x", True))
            with self.assertRaises(ValueError):
                SettingsManager.updatedAppSettings({"notifyType": "mail"})
            with self.assertRaises(ValueError):
                SettingsManager.updatedAppSettings({"notifyUrl": "ntfy.sh/x"})
        finally:
            SettingsManager.appSettings = saved


if __name__ == "__main__":
    unittest.main()
