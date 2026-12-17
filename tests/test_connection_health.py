import types
import unittest
from unittest.mock import Mock, patch

from connection_health import ConnectionHealth, ServiceMonitor


class HealthTests(unittest.TestCase):
    def test_only_own_current_probe_counts_and_expires(self):
        with patch("connection_health.time.monotonic", return_value=100) as clock:
            health = ConnectionHealth()
            token = health.probe()
            self.assertFalse(health.accept("old"))
            self.assertTrue(health.accept(token))
            self.assertFalse(health.accept(token))
            self.assertTrue(health.healthy())
            clock.return_value = 161
            self.assertFalse(health.healthy())
            clock.return_value = 281
            self.assertTrue(health.stalled())
            health.invalidate()
            self.assertFalse(health.stalled())

    def monitor(self):
        mqtt = Mock()
        mqtt._command_started = None
        mqtt.settings.mqttServer = "broker:1883"
        mqtt._server_parts.return_value = ("broker", 1883)
        mqtt.health = ConnectionHealth()
        return ServiceMonitor(mqtt, Mock())

    @patch("connection_health.notify_systemd")
    def test_missing_control_path_with_reachable_broker_stops_watchdog(self, notify):
        monitor = self.monitor()
        monitor.mqtt.health.started -= 181
        monitor.mqtt._control_subscribed = False
        with patch("connection_health.socket.create_connection"):
            monitor.tick()
        self.assertTrue(monitor.failed)
        notify.assert_called_once_with("READY=1")

    @patch("connection_health.notify_systemd")
    def test_broker_outage_keeps_local_bell_alive(self, notify):
        monitor = self.monitor()
        monitor.mqtt.health.started -= 181
        monitor.mqtt.connected.is_set.return_value = False
        with patch("connection_health.socket.create_connection", side_effect=OSError):
            monitor.tick()
        notify.assert_called_with("WATCHDOG=1")
        self.assertFalse(monitor.failed)
        monitor.mqtt.publish.assert_called_once_with("availability", "offline", retain=True)

    @patch("connection_health.notify_systemd")
    def test_blocked_command_stops_watchdog_even_without_broker(self, notify):
        monitor = self.monitor()
        monitor.mqtt._command_started = __import__('time').monotonic() - 181
        monitor.tick()
        self.assertTrue(monitor.failed)
        notify.assert_called_once_with("READY=1")


if __name__ == "__main__":
    unittest.main()
