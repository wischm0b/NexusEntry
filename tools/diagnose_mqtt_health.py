"""Observe health echoes only; never publish actuator commands or credentials."""
import sys
import time

sys.path.insert(0, "/opt/fingerprint-doorbell/current")
from SettingsManager import SettingsManager
import paho.mqtt.client as mqtt
from urllib.parse import urlparse

SettingsManager.loadAppSettings()
settings = SettingsManager.appSettings
server = urlparse("mqtt://" + settings.mqttServer)
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="nexusentry-health-diagnostic")
if settings.mqttUsername:
    client.username_pw_set(settings.mqttUsername, settings.mqttPassword)
client.on_connect = lambda c, *_: c.subscribe(settings.mqttRootTopic + "/health/#")
client.on_message = lambda c, u, m: print(m.topic, repr(m.payload), "retained=", m.retain, flush=True)
client.connect(server.hostname, server.port or 1883, 20)
client.loop_start()
time.sleep(45)
client.disconnect()
client.loop_stop()
