import unittest
import sys
import types
from unittest.mock import Mock

paho = types.ModuleType("paho")
paho_mqtt = types.ModuleType("paho.mqtt")
paho_client = types.ModuleType("paho.mqtt.client")
paho.mqtt = paho_mqtt
paho_mqtt.client = paho_client
sys.modules.setdefault("paho", paho)
sys.modules.setdefault("paho.mqtt", paho_mqtt)
sys.modules.setdefault("paho.mqtt.client", paho_client)


from main import DoorbellHTTPHandler
from SettingsManager import AppSettings


class HTTPSecurityTests(unittest.TestCase):
    def test_saved_recipients_are_applied_and_published_immediately(self):
        from unittest.mock import patch
        handler = self.handler()
        handler.app = types.SimpleNamespace(speaker=Mock(), call=Mock(), controller=Mock(), ir_leds=Mock(), status=Mock())
        handler._redirect = Mock()
        with patch("main.SettingsManager.getAppSettings", return_value=AppSettings()), patch("main.SettingsManager.saveAppSettings") as save:
            handler._handle_action("/settings", {"jarvis_users": ["alice,bob"]})
        updated = save.call_args.args[0]
        handler.app.call.configure_recipients.assert_called_once_with("alice,bob")
        handler.app.controller.publish_settings_state.assert_called_once_with(updated)

    def test_call_preview_retains_saved_images_and_waits_only_for_active_call(self):
        for active, frame, expected in ((False, b"jpeg", 200), (False, None, 404), (True, None, 204), (True, b"jpeg", 200)):
            with self.subTest(active=active, frame=frame):
                handler = self.handler()
                handler.path = "/api/call-preview?callId=current"
                auth = Mock(enabled=False)
                handler.app = types.SimpleNamespace(auth=auth, call=Mock(), visitors=Mock())
                handler.app.call.accepts.return_value = active
                handler.app.visitors.frame_for_call.return_value = frame
                handler._json, handler._empty, handler._bytes = Mock(), Mock(), Mock()
                handler._dispatch("GET")
                handler.app.visitors.frame_for_call.assert_called_once_with('current', refresh=active)
                if expected in {404, 204}:
                    handler._empty.assert_called_once_with(expected)
                else:
                    handler._bytes.assert_called_once_with(frame, "image/jpeg", cache="no-store")

    @staticmethod
    def handler(address="127.0.0.1", headers=None):
        handler = DoorbellHTTPHandler.__new__(DoorbellHTTPHandler)
        handler.client_address = (address, 12345)
        handler.headers = headers or {}
        return handler

    def test_local_api_rejects_reverse_proxy_requests(self):
        direct = self.handler()
        proxied = self.handler(headers={"X-Forwarded-For": "192.0.2.40"})
        remote = self.handler(address="192.0.2.40")
        self.assertTrue(direct._is_direct_local())
        self.assertFalse(proxied._is_direct_local())
        self.assertFalse(remote._is_direct_local())

    def test_proxy_address_is_used_only_for_local_proxy(self):
        proxied = self.handler(headers={"X-Forwarded-For": "192.0.2.40, 127.0.0.1"})
        remote = self.handler(address="198.51.100.20", headers={"X-Forwarded-For": "203.0.113.8"})
        self.assertEqual("192.0.2.40", proxied._remote_address())
        self.assertEqual("198.51.100.20", remote._remote_address())

    def test_form_parameter_helper_does_not_bind_handler_as_params(self):
        handler = self.handler()
        self.assertEqual("camera", handler._first({"device": ["camera"]}, "device"))
        self.assertEqual("", handler._first({}, "missing"))



if __name__ == "__main__":
    unittest.main()
