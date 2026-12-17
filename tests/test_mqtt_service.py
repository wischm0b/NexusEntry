import sys
import json
import time
import types
import unittest
from unittest.mock import patch

mqtt_client = types.ModuleType("paho.mqtt.client")
mqtt_client.MQTT_ERR_SUCCESS = 0
mqtt_package = types.ModuleType("paho.mqtt")
mqtt_package.client = mqtt_client
paho_package = types.ModuleType("paho")
paho_package.mqtt = mqtt_package
sys.modules.setdefault("paho", paho_package)
sys.modules.setdefault("paho.mqtt", mqtt_package)
sys.modules.setdefault("paho.mqtt.client", mqtt_client)

from SettingsManager import AppSettings
from main import MQTTService


class FakeStatus:
    def add(self, *_args, **_kwargs):
        pass


class FakeMQTTClient:
    def __init__(self):
        self.subscriptions = []
        self.published = []
        self.loop_started = False

    def username_pw_set(self, *_args):
        pass

    def reconnect_delay_set(self, **_kwargs):
        pass

    def max_queued_messages_set(self, *_args):
        pass

    def will_set(self, *_args, **_kwargs):
        pass

    def connect_async(self, *_args, **_kwargs):
        pass

    def loop_start(self):
        self.loop_started = True

    def subscribe(self, topics):
        self.subscriptions.append(topics)
        return 0, len(self.subscriptions)

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))
        return types.SimpleNamespace(rc=0)


class MQTTServiceTests(unittest.TestCase):
    def test_callback_queues_work_without_running_handler(self):
        from unittest.mock import Mock
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        service.message_handler = Mock()
        message = types.SimpleNamespace(topic="entry/relay/command", payload=b"pulse", retain=False)
        service._on_message(None, None, message)
        service.message_handler.assert_not_called()
        queued = service._commands.get_nowait()
        self.assertEqual(queued[:3], ("entry/relay/command", "pulse", False))
        service._process_message(*queued[:3])
        service.message_handler.assert_called_once_with("entry/relay/command", "pulse")

    def test_probe_bypasses_full_queue_and_accepts_only_current_retained_echo(self):
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        message = types.SimpleNamespace(topic="entry/relay/command", payload=b"pulse", retain=False)
        for _ in range(40):
            service._on_message(None, None, message)
        self.assertEqual(service._commands.qsize(), 32)
        probe = service.health.probe()
        message = types.SimpleNamespace(topic="entry/health/reply", payload=b"old-probe", retain=True)
        service._on_message(None, None, message)
        self.assertFalse(service.health.healthy())
        message.payload = probe.encode()
        service._on_message(None, None, message)
        self.assertTrue(service.health.healthy())

    def test_fresh_retained_iobroker_call_commands_are_processed_once(self):
        from unittest.mock import Mock
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        service.message_handler = Mock()
        message = types.SimpleNamespace(topic="entry/call/command", retain=True,
            payload=json.dumps({"action": "answer", "callId": "current", "user": "bob",
                "requestId": "current-request", "issuedAt": time.time() * 1000}).encode())
        service._process_message(message.topic, message.payload.decode(), message.retain)
        service._process_message(message.topic, message.payload.decode(), message.retain)
        service.message_handler.assert_called_once()

    def test_fresh_retained_test_call_is_processed_once_and_stale_one_ignored(self):
        from unittest.mock import Mock
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        service.message_handler = Mock()
        fresh = json.dumps({"requestId": "test-request", "issuedAt": time.time() * 1000})
        service._process_message("entry/call/test", fresh, True)
        service._process_message("entry/call/test", fresh, True)
        stale = json.dumps({"requestId": "stale-request", "issuedAt": time.time() * 1000 - 60000})
        service._process_message("entry/call/test", stale, True)
        service._process_message("entry/call/test", "true", True)
        service._process_message("entry/call/test", '{"requestId": "no-time"}', True)
        service.message_handler.assert_called_once_with("entry/call/test", fresh)

    def test_old_future_or_invalid_call_commands_are_rejected(self):
        from unittest.mock import Mock
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        service.message_handler = Mock()
        now = time.time() * 1000
        for timestamp in (now - 60000, now + 60000, "invalid", None, True, float('nan')):
            message = types.SimpleNamespace(topic="entry/call/command", retain=True,
                payload=json.dumps({"action": "openDoor", "callId": "current", "user": "bob",
                    "requestId": "old-request", "issuedAt": timestamp}).encode())
            service._process_message(message.topic, message.payload.decode(), message.retain)
        service.message_handler.assert_not_called()

    def test_cleared_command_and_replayed_legacy_command_are_ignored(self):
        from unittest.mock import Mock
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        service.message_handler = Mock()
        for payload in (b'{}', b'{"action":"answer","callId":"old","user":"bob"}'):
            service._process_message("entry/call/command", payload.decode(), True)
        service.message_handler.assert_not_called()

    def test_retained_actuator_commands_cannot_trigger_on_reconnect(self):
        from unittest.mock import Mock
        service = MQTTService(AppSettings(mqttRootTopic="entry"), FakeStatus())
        service.message_handler = Mock()
        for topic in ("entry/doorOpener", "entry/relay/command", "entry/call/command"):
            service._process_message(topic, "true", True)
        service.message_handler.assert_not_called()
        for _ in range(2):
            service._process_message("entry/relay/command", "pulse", False)
        self.assertEqual(service.message_handler.call_count, 2)

    def test_control_topics_are_subscribed_only_on_connect(self):
        settings = AppSettings(
            mqttServer="192.0.2.20:1893",
            mqttRootTopic="doorPi",
        )
        service = MQTTService(settings, FakeStatus())
        state_client = FakeMQTTClient()
        control_client = FakeMQTTClient()

        with patch.object(
            service,
            "_new_client",
            side_effect=[state_client, control_client],
        ), patch("main.threading.Thread") as thread:
            service.start()

        thread.assert_called_once()
        self.assertEqual(control_client.subscriptions, [])

        service._on_control_connect(control_client, None, None, 0)
        self.assertEqual(len(control_client.subscriptions), 1)
        self.assertEqual(
            control_client.subscriptions[0],
            service._control_topics(),
        )

        service._on_control_disconnect(control_client, None, 1)
        service._on_control_connect(control_client, None, None, 0)
        self.assertEqual(len(control_client.subscriptions), 2)

    def test_call_event_uses_qos_one(self):
        settings = AppSettings(mqttRootTopic="doorPi")
        service = MQTTService(settings, FakeStatus())
        client = FakeMQTTClient()
        service.client = client

        self.assertTrue(service.publish("call/event", {"state": "ringing"}))
        self.assertTrue(service.publish("ring", "on"))

        self.assertEqual(
            client.published[0],
            ("doorPi/call/event", '{"state":"ringing"}', 1, False),
        )
        self.assertEqual(client.published[1], ("doorPi/ring", "on", 0, False))


if __name__ == "__main__":
    unittest.main()
