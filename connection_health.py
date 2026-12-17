"""Broker round trips and systemd watchdog, independent of hardware modules."""
import json
import os
import socket
import time
import uuid


class ConnectionHealth:
    def __init__(self):
        self.started = time.monotonic()
        self.last_reply = None
        self.pending = None

    def probe(self):
        self.pending = uuid.uuid4().hex
        return self.pending

    def accept(self, payload):
        if self.pending is not None and payload == self.pending:
            self.last_reply = time.monotonic()
            self.pending = None
            return True
        return False

    def invalidate(self):
        self.last_reply = None
        self.pending = None
        self.started = time.monotonic()

    def healthy(self):
        return self.last_reply is not None and time.monotonic() - self.last_reply < 60

    def stalled(self):
        return time.monotonic() - (self.last_reply if self.last_reply is not None else self.started) > 180


def notify_systemd(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        sock.sendto(message.encode(), address)


class ServiceMonitor:
    def __init__(self, mqtt, status):
        self.mqtt = mqtt
        self.status = status
        self.next_probe = 0
        self.failed = False
        notify_systemd("READY=1")

    def tick(self):
        now = time.monotonic()
        if now < self.next_probe:
            return
        self.next_probe = now + 20
        mqtt = self.mqtt
        transport_stalled = False
        if mqtt.client is not None and mqtt.health.stalled():
            host, port = mqtt._server_parts(mqtt.settings.mqttServer)
            try:
                with socket.create_connection((host, port), timeout=2):
                    transport_stalled = True
            except OSError:
                pass  # A broker/network outage is not fixed by restarting the Pi.
        command_stalled = mqtt._command_started is not None and now - mqtt._command_started > 180
        if transport_stalled or command_stalled:
            if not self.failed:
                self.status.add("Verbindungswatchdog: MQTT-Verarbeitung hängt; systemd startet den Dienst neu.", "bad")
                self.failed = True
            return
        self.failed = False
        notify_systemd("WATCHDOG=1")
        healthy = mqtt.connected.is_set() and mqtt._control_subscribed and mqtt.health.healthy()
        mqtt.publish("availability", "online" if healthy else "offline", retain=True)
        if healthy:
            mqtt.publish("health/heartbeat", json.dumps({"sequence": uuid.uuid4().hex, "time": int(time.time())}), retain=False)
        if mqtt.connected.is_set() and mqtt._control_subscribed:
            mqtt.publish("health/probe", mqtt.health.probe())
