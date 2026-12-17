import sys
import types
import unittest
from types import SimpleNamespace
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


class FrameSourcesTest(unittest.TestCase):
    def sources(self, media_url):
        handler = SimpleNamespace(app=SimpleNamespace(call=Mock(_media_base_url=Mock(return_value=media_url))))
        return DoorbellHTTPHandler._frame_sources(handler)

    def test_configured_media_origin_is_allowed(self):
        self.assertEqual(self.sources("https://192.0.2.10:8443"),
                         "'self' https://192.0.2.10:8443 https://nexusentry.local:8443")

    def test_http_or_invalid_media_url_falls_back_to_mdns(self):
        self.assertEqual(self.sources("http://raspberrypi:1984"), "'self' https://nexusentry.local:8443")
        self.assertEqual(self.sources("https://bad host'"), "'self' https://nexusentry.local:8443")

    def test_mdns_origin_is_not_duplicated(self):
        self.assertEqual(self.sources("https://nexusentry.local:8443/"), "'self' https://nexusentry.local:8443")


if __name__ == "__main__":
    unittest.main()
