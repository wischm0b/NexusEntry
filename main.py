from __future__ import annotations

from array import array
import base64
from collections import deque
from dataclasses import replace
from html import escape
from http import server
import io
import json
import logging
import math
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import socket
import socketserver
import threading
import tempfile
import time
import wave
from urllib.parse import parse_qs, quote, unquote, urlparse
import uuid

MDNS_MEDIA_ORIGIN = "https://nexusentry.local:8443"

from FingerprintManager import FingerprintManager, ScanResult
from fingerprint_health import FingerprintHealth
from camera_diagnostics import probe_camera, snapshot_error
from diagnostic_console import DiagnosticConsole
from web_auth import AuthManager
from jarvis_identity import JarvisIdentity, BRIDGE_HEADER, BRIDGE_PREFIX
from media_camera import cached_mode
from media_microphone import HighPassFilter, apply_gain, park_encoder
from media_warmup import RtspWarmup
from notify import NOTIFY_SETTING_NAMES, RingNotifier, valid_notify_url
from SettingsManager import SettingsManager
from visitor_recognition import VisitorRecognitionService
from paho.mqtt import client as mqtt_client
from connection_health import ConnectionHealth


VERSION = "0.16.5"
HOSTNAME = "NexusEntry"
HTTP_PORT = 8000
TOUCH_RING_PIN = 24
BELL_PIN = 23
DOOR_OPENER_PIN = 25
BASE_DIR = Path(__file__).resolve().parent

def alsa_device_is_listed(output: str, device: str) -> bool:
    names = {
        line.strip()
        for line in output.splitlines()
        if line and not line[0].isspace()
    }
    if device in names:
        return True
    if device == "default":
        return any(name.startswith("default:CARD=") for name in names)
    return False


class EventHub:
    def __init__(self):
        self._subscribers: set[queue.Queue] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        listener = queue.Queue(maxsize=20)
        with self._lock:
            self._subscribers.add(listener)
        return listener

    def unsubscribe(self, listener: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(listener)

    def send(self, event: str, data) -> None:
        payload = json.dumps(data, ensure_ascii=False)
        with self._lock:
            listeners = list(self._subscribers)
        for listener in listeners:
            try:
                listener.put_nowait((event, payload))
            except queue.Full:
                try:
                    listener.get_nowait()
                    listener.put_nowait((event, payload))
                except (queue.Empty, queue.Full):
                    pass


class StatusLog:
    def __init__(self, events: EventHub, size: int = 50):
        self._messages = deque(maxlen=size)
        self._events = events
        self._lock = threading.Lock()

    def add(self, message: str, level: str = "info") -> None:
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "message": str(message),
            "level": level,
        }
        print(f"[{entry['time']}] {entry['message']}")
        with self._lock:
            self._messages.appendleft(entry)
        self._events.send("status", entry)

    def latest(self) -> dict:
        with self._lock:
            return (
                self._messages[0]
                if self._messages
                else {"time": "", "message": "System startet …", "level": "info"}
            )

    def snapshot(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return [dict(entry) for entry in list(self._messages)[:limit]]


class MQTTService:
    def __init__(self, settings, status: StatusLog):
        self.settings = settings
        self.status = status
        self.client = None
        self.control_client = None
        self.connected = threading.Event()
        self.message_handler = None
        self.connected_handler = None
        self._control_subscribed = False
        self._last_control_payloads = {}
        self._call_request_ids = {}
        self.health = ConnectionHealth()
        self._commands = queue.Queue(maxsize=32)
        self._stopping = threading.Event()
        self._command_started = None

    @staticmethod
    def _new_client(client_id: str):
        try:
            return mqtt_client.Client(
                mqtt_client.CallbackAPIVersion.VERSION1,
                client_id=client_id,
            )
        except (AttributeError, TypeError):
            return mqtt_client.Client(client_id=client_id)

    def _configure_client(self, client) -> None:
        if self.settings.mqttUsername:
            client.username_pw_set(
                self.settings.mqttUsername,
                self.settings.mqttPassword,
            )
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.max_queued_messages_set(32)

    def start(self) -> None:
        host, port = self._server_parts(self.settings.mqttServer)
        if not host:
            self.status.add("MQTT ist nicht konfiguriert.", "warn")
            return
        try:
            suffix = uuid.uuid4().hex[:8]
            self.client = self._new_client(f"fpdoor-{suffix}-state")
            self.control_client = self._new_client(f"fpdoor-{suffix}-ctrl")
            self._configure_client(self.client)
            self._configure_client(self.control_client)
            self.client.will_set(f"{self.settings.mqttRootTopic}/availability", "offline", qos=1, retain=True)
            threading.Thread(target=self._command_worker, daemon=True, name="mqtt-commands").start()

            self.client.on_connect = self._on_publish_connect
            self.client.on_disconnect = self._on_publish_disconnect
            self.control_client.on_connect = self._on_control_connect
            self.control_client.on_disconnect = self._on_control_disconnect
            self.control_client.on_subscribe = self._on_subscribe
            self.control_client.on_message = self._on_message

            self.client.connect_async(host, port, keepalive=20)
            self.control_client.connect_async(host, port, keepalive=20)
            self.client.loop_start()
            self.control_client.loop_start()
        except Exception as exc:
            self.status.add(f"MQTT-Start fehlgeschlagen: {exc}", "bad")

    @staticmethod
    def _server_parts(value: str) -> tuple[str, int]:
        value = str(value or "").strip()
        if not value:
            return "", 1883
        parsed = urlparse(value if "://" in value else f"mqtt://{value}")
        return parsed.hostname or "", parsed.port or 1883

    def _on_publish_connect(self, _client, _userdata, _flags, result_code, *_args):
        if int(result_code) != 0:
            self.status.add(f"MQTT-Publish-Verbindung abgelehnt: {result_code}", "bad")
            return
        self.connected.set()
        self.status.add("MQTT verbunden.", "ok")
        if self.connected_handler:
            self.connected_handler()

    def _on_control_connect(self, client, _userdata, _flags, result_code, *_args):
        if int(result_code) != 0:
            self.status.add(f"MQTT-Steuerverbindung abgelehnt: {result_code}", "bad")
            return
        self._subscribe_control(client)

    def _control_topics(self):
        root = self.settings.mqttRootTopic
        return [
            (f"{root}/ignoreTouchRing", 0),
            (f"{root}/doorOpener", 0),
            (f"{root}/call/command", 1),
            (f"{root}/call/test", 0),
            (f"{root}/relay/command", 0),
            (f"{root}/settings/get", 0),
            (f"{root}/settings/set", 0),
            (f"{root}/health/reply", 1),
        ]

    def _subscribe_control(self, client=None) -> None:
        client = client or self.control_client
        if client is not None:
            client.subscribe(self._control_topics())

    def _on_subscribe(self, _client, _userdata, _mid, granted_qos, *_args):
        if any(int(qos) == 128 for qos in granted_qos):
            self._control_subscribed = False
            self.status.add("Mindestens ein MQTT-Steuertopic wurde abgelehnt.", "bad")
        elif not self._control_subscribed:
            self._control_subscribed = True
            self.status.add("MQTT-Steuertopics abonniert.", "ok")

    def _on_publish_disconnect(self, _client, _userdata, result_code, *_args):
        self.connected.clear()
        self.health.invalidate()
        if int(result_code) != 0:
            self.status.add("MQTT-Publish-Verbindung unterbrochen; Neuverbindung läuft.", "warn")

    def _on_control_disconnect(self, _client, _userdata, result_code, *_args):
        self._control_subscribed = False
        self.health.invalidate()
        if int(result_code) != 0:
            self.status.add("MQTT-Steuerverbindung unterbrochen; Neuverbindung läuft.", "warn")

    def _on_message(self, _client, _userdata, message):
        payload = message.payload.decode("utf-8", errors="replace")
        if message.topic == f"{self.settings.mqttRootTopic}/health/reply":
            # ioBroker can mark even fresh echoes as retained. Only the unique
            # currently outstanding nonce counts, so a stored old probe cannot.
            self.health.accept(payload)
            return
        try:
            self._commands.put_nowait((message.topic, payload, getattr(message, "retain", False), time.monotonic()))
        except queue.Full:
            self.status.add("MQTT-Befehlswarteschlange voll; Befehl verworfen.", "warn")

    def _command_worker(self):
        while not self._stopping.is_set():
            try:
                topic, payload, retained, received = self._commands.get(timeout=1)
            except queue.Empty:
                continue
            if time.monotonic() - received > 30:
                self.status.add("Wartender MQTT-Befehl ist veraltet; verworfen.", "warn")
                continue
            self._command_started = time.monotonic()
            try:
                self._process_message(topic, payload, retained)
            except Exception as exc:
                self.status.add(f"MQTT-Verarbeitung fehlgeschlagen: {exc}", "bad")
            finally:
                self._command_started = None

    def _process_message(self, topic, payload, retained):
        if not payload.strip():
            return
        root = self.settings.mqttRootTopic
        call_command = topic == f"{root}/call/command"
        # ioBroker delivers a fresh call/test as retained as well. Accept it
        # only with a unique, current requestId/issuedAt like call/command.
        test_command = topic == f"{root}/call/test" and retained and payload.lstrip().startswith("{")
        if (call_command or test_command) and not self._accept_call_message(payload, retained):
            return
        actuator = topic in {f"{root}/doorOpener", f"{root}/relay/command", f"{root}/call/command", f"{root}/call/test"}
        if actuator and not call_command and not test_command and retained:
            self.status.add(f"Gespeicherter Aktorbefehl beim Verbinden ignoriert: {topic}", "warn")
            return
        if not actuator and self._last_control_payloads.get(topic) == payload:
            return
        self._last_control_payloads[topic] = payload
        root = self.settings.mqttRootTopic
        if topic in {
            f"{root}/settings/set",
            f"{root}/call/command",
            f"{root}/call/test",
        }:
            self.status.add(f"MQTT-Steuerung empfangen: {topic}")
        if self.message_handler:
            try:
                self.message_handler(topic, payload)
            except Exception as exc:
                self.status.add(f"MQTT-Nachricht fehlgeschlagen: {exc}", "bad")

    def _accept_call_message(self, payload: str, retained: bool) -> bool:
        # ioBroker's MQTT server marks fresh state commands as retained too.
        # Accept only timestamped, unique commands in that case; the controller
        # additionally requires the current call ID and an authorized recipient.
        try:
            command = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            return False
        if not isinstance(command, dict) or not command:
            return False
        request_id = command.get("requestId")
        if not request_id:
            if retained:
                self.status.add("Gespeicherter Call-Befehl ohne aktuelle Request-ID ignoriert.", "warn")
            return not retained
        issued_at = command.get("issuedAt")
        if (not isinstance(request_id, str) or len(request_id) > 128
                or isinstance(issued_at, bool) or not isinstance(issued_at, (int, float))
                or not math.isfinite(issued_at)
                or not -5000 <= time.time() * 1000 - issued_at <= 30000):
            self.status.add("Veralteter oder ungültiger Call-Befehl ignoriert.", "warn")
            return False
        if request_id in self._call_request_ids:
            return False
        self._call_request_ids[request_id] = issued_at
        while len(self._call_request_ids) > 256:
            del self._call_request_ids[next(iter(self._call_request_ids))]
        return True

    def publish(self, suffix: str, payload, retain: bool = False) -> bool:
        client = self.client
        if client is None:
            return False
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        topic = f"{self.settings.mqttRootTopic}/{suffix.lstrip('/')}"
        qos = 1 if suffix.strip("/") in {"call/event", "door/openRequested", "door/openEvent"} else 0
        return self.publish_topic(topic, payload, retain, qos=qos)

    def publish_topic(self, topic: str, payload, retain: bool = False, qos: int = 0) -> bool:
        client = self.client
        if client is None:
            return False
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            info = client.publish(topic, payload, qos=max(0, min(1, int(qos))), retain=retain)
            return info.rc == getattr(mqtt_client, "MQTT_ERR_SUCCESS", 0)
        except Exception as exc:
            self.status.add(f"MQTT Publish auf {topic} fehlgeschlagen: {exc}", "warn")
            return False

    def stop(self) -> None:
        self._stopping.set()
        try:
            if self.client is not None:
                self.publish("availability", "offline", retain=True)
                self.client.disconnect()
                self.client.loop_stop()
            if self.control_client is not None:
                self.control_client.disconnect()
                self.control_client.loop_stop()
        except Exception:
            pass


class SpeakerController:
    def __init__(self, gpio, settings, status: StatusLog):
        self.gpio = gpio
        self.settings = settings
        self.status = status
        self._play_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._cancel = threading.Event()
        self._ringtone_active = False
        self._media_senders = set()
        self._ringtone_process = None
        self._pin = settings.speakerEnablePin
        if self._pin in {TOUCH_RING_PIN, settings.bellPin, DOOR_OPENER_PIN}:
            self.status.add(
                f"GPIO {self._pin} ist bereits belegt; Verstärker-Pin wird ignoriert.",
                "bad",
            )
            self._pin = None
        if self._pin is not None:
            inactive = not settings.speakerEnableActiveHigh
            self.gpio.setup(self._pin, self.gpio.OUT, initial=inactive)
        self.apply_volume(settings.speakerVolumePercent, announce=False)

    @staticmethod
    def _mixer_volume_argument(percent: int) -> str:
        percent = max(0, min(100, int(percent)))
        if percent == 0:
            return "0%"
        # The hardware PCM control spans roughly -102..+4 dB. Passing its
        # raw percent makes the lower half effectively silent, so map the UI
        # percentage to linear signal amplitude instead.
        decibels = 4.0 + 20.0 * math.log10(percent / 100.0)
        return f"{decibels:.2f}dB"

    def _write_amplifier(self, enabled: bool) -> None:
        if self._pin is None:
            return
        level = enabled == self.settings.speakerEnableActiveHigh
        self.gpio.output(self._pin, level)

    def _update_amplifier(self) -> None:
        self._write_amplifier(self._ringtone_active or bool(self._media_senders))

    def set_media_active(self, active: bool, sender: str = "") -> None:
        with self._state_lock:
            if active:
                self._media_senders.add(sender)
            else:
                self._media_senders.discard(sender)
            self._update_amplifier()

    def play(
        self,
        filename: Path,
        started_event: threading.Event | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if not filename.exists():
            self.status.add(f"Audiodatei fehlt: {filename.name}", "warn")
            if started_event is not None:
                started_event.set()
            return
        with self._play_lock:
            cancel = cancel_event if cancel_event is not None else self._cancel
            if cancel_event is None:
                cancel.clear()
            if cancel.is_set():
                if started_event is not None:
                    started_event.set()
                return
            self._cancel = cancel
            process = None
            pygame_active = False
            try:
                with self._state_lock:
                    self._ringtone_active = True
                    self._update_amplifier()
                ringtone_pcm = self.settings.ringtoneVolumePercent
                subprocess.run(
                    ["amixer", "-D", "default", "sset", "PCM", "--", self._mixer_volume_argument(ringtone_pcm)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=4,
                    check=False,
                )
                if cancel.is_set():
                    return

                if filename.suffix.lower() == ".wav":
                    device = str(
                        self.settings.audioPlaybackDevice or "default"
                    ).strip()
                    # Wake the external amplifier before ALSA starts consuming
                    # the first samples of the doorbell signal.
                    time.sleep(0.3)
                    if cancel.is_set():
                        return
                    process = subprocess.Popen(
                        [
                            "speaker-test", "-D", device, "-c", "2",
                            "-t", "wav", "-w", str(filename),
                            "-s", str(max(1, min(2, self.settings.speakerPlaybackChannel))),
                            "-l", "1",
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    self._ringtone_process = process
                    # Popen confirms that audio owns the output. A short lead makes
                    # the doorbell signal the first observable ring action.
                    time.sleep(0.1)
                    if started_event is not None:
                        started_event.set()
                    while process.poll() is None and not cancel.is_set():
                        time.sleep(0.04)
                    if cancel.is_set() and process.poll() is None:
                        process.terminate()
                    _stdout, stderr = process.communicate(timeout=2)
                    if process.returncode and not cancel.is_set():
                        detail = stderr.decode("utf-8", errors="replace").strip()
                        raise RuntimeError(detail or f"speaker-test-Code {process.returncode}")
                else:
                    import pygame

                    pygame_active = True
                    pygame.mixer.init()
                    pygame.mixer.music.load(str(filename))
                    pygame.mixer.music.play()
                    if started_event is not None:
                        started_event.set()
                    while pygame.mixer.music.get_busy() and not cancel.is_set():
                        time.sleep(0.05)
                    pygame.mixer.quit()
                    pygame_active = False
                if self.settings.ringtoneRepeatEnabled and not cancel.is_set():
                    # A separate generator owns the cadence. speaker-test's
                    # single-channel mode does not provide a repeating call tone.
                    process = subprocess.Popen(
                        [sys.executable, str(BASE_DIR / "ringback.py"),
                         "--device", self.settings.audioPlaybackDevice or "default",
                         "--channel", str(max(1, min(2, self.settings.speakerPlaybackChannel)))],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                    )
                    self._ringtone_process = process
                    while process.poll() is None and not cancel.wait(0.04):
                        pass
                    if process.poll() is None:
                        process.terminate()
                    _, stderr = process.communicate(timeout=2)
                    if process.returncode and not cancel.is_set():
                        raise RuntimeError(stderr.decode("utf-8", errors="replace").strip())
            except Exception as exc:
                self.status.add(f"Audio-Wiedergabe fehlgeschlagen: {exc}", "warn")
            finally:
                if started_event is not None:
                    started_event.set()
                self._ringtone_process = None
                if process is not None and process.poll() is None:
                    process.kill()
                if pygame_active:
                    try:
                        pygame.mixer.music.stop()
                        pygame.mixer.quit()
                    except Exception:
                        pass
                try:
                    subprocess.run(
                        ["amixer", "-D", "default", "sset", "PCM", "--", self._mixer_volume_argument(self.settings.speakerVolumePercent)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
                with self._state_lock:
                    self._ringtone_active = False
                    self._update_amplifier()

    def apply_volume(self, percent: int, announce: bool = True) -> bool:
        percent = max(0, min(100, int(percent)))
        result = subprocess.run(
            ["amixer", "-D", "default", "sset", "PCM", "--", self._mixer_volume_argument(percent)],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            if announce:
                self.status.add(
                    f"Lautstärke konnte nicht gesetzt werden: {detail or result.returncode}",
                    "warn",
                )
            return False
        self.settings.speakerVolumePercent = percent
        if announce:
            self.status.add(f"Lautstärke auf {percent} % gesetzt.", "ok")
        return True

    def play_pcm(
        self,
        pcm: bytes,
        sample_rate: int = 48000,
        channels: int = 1,
        normalize: bool = False,
    ) -> float:
        if not pcm:
            raise RuntimeError("Die Mikrofonaufnahme enthält keine Audiodaten.")

        samples = array("h")
        samples.frombytes(pcm[: len(pcm) & ~1])
        if channels > 1:
            frame_count = len(samples) // channels
            mono = array(
                "h",
                (
                    round(
                        sum(samples[index * channels : (index + 1) * channels])
                        / channels
                    )
                    for index in range(frame_count)
                ),
            )
        else:
            mono = samples
        peak = max((abs(value) for value in mono), default=0)
        rms = math.sqrt(
            sum(value * value for value in mono) / len(mono)
        ) if mono else 0.0
        playback_gain = 1.0
        if normalize and rms:
            # Speech is normalized by its average energy. Short input spikes may
            # clip in the limiter below, but no longer make the whole recording quiet.
            playback_gain = min(12.0, max(1.0, 6000 / rms))
        normalized = array(
            "h",
            (
                max(-32768, min(32767, round(value * playback_gain)))
                for value in mono
            ),
        )

        device = str(self.settings.audioPlaybackDevice or "default").strip()
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="nexusentry-microphone-",
                suffix=".wav",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
            with wave.open(str(temporary_path), "wb") as recording:
                recording.setnchannels(1)
                recording.setsampwidth(2)
                recording.setframerate(sample_rate)
                recording.writeframes(normalized.tobytes())

            command = ["speaker-test", "-D", device, "-c", "2", "-t", "wav"]
            command.extend(["-w", str(temporary_path), "-s", str(max(1, min(2, self.settings.speakerPlaybackChannel)))])
            duration = len(normalized) / max(1, sample_rate)

            with self._play_lock:
                self._cancel.clear()
                with self._state_lock:
                    self._ringtone_active = True
                    self._update_amplifier()
                try:
                    # The external amplifier needs a short wake-up time. The same
                    # speaker-test path is used by the known-good loudspeaker test.
                    time.sleep(0.3)
                    result = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        timeout=max(8, duration + 6),
                        check=False,
                    )
                    if result.returncode:
                        detail = result.stderr.strip() or result.stdout.strip()
                        raise RuntimeError(
                            detail or f"speaker-test-Code {result.returncode}"
                        )
                    time.sleep(0.15)
                finally:
                    with self._state_lock:
                        self._ringtone_active = False
                        self._update_amplifier()
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        return playback_gain

    def play_wav(self, path: Path) -> None:
        with wave.open(str(path), "rb") as recording:
            duration = recording.getnframes() / max(1, recording.getframerate())
        device = str(self.settings.audioPlaybackDevice or "default").strip()
        command = ["speaker-test", "-D", device, "-c", "2", "-t", "wav"]
        command.extend(
            [
                "-w",
                str(path),
                "-s",
                str(max(1, min(2, self.settings.speakerPlaybackChannel))),
            ]
        )
        with self._play_lock:
            self._cancel.clear()
            with self._state_lock:
                self._ringtone_active = True
                self._update_amplifier()
            try:
                time.sleep(0.3)
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=max(8, duration + 6),
                    check=False,
                )
                if result.returncode:
                    detail = result.stderr.strip() or result.stdout.strip()
                    raise RuntimeError(
                        detail or f"speaker-test-Code {result.returncode}"
                    )
                time.sleep(0.15)
            finally:
                with self._state_lock:
                    self._ringtone_active = False
                    self._update_amplifier()

    def test_tone(self) -> None:
        command = ["speaker-test"]
        device = str(self.settings.audioPlaybackDevice or "default").strip()
        if device and device != "default":
            command.extend(["-D", device])
        command.extend(["-c", "2", "-t", "wav", "-s", str(max(1, min(2, self.settings.speakerPlaybackChannel))), "-l", "1"])

        with self._play_lock:
            self._cancel.clear()
            with self._state_lock:
                self._ringtone_active = True
                self._update_amplifier()
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=12,
                    check=False,
                )
                if result.returncode:
                    detail = result.stderr.strip() or result.stdout.strip()
                    raise RuntimeError(detail or f"speaker-test-Code {result.returncode}")
            finally:
                with self._state_lock:
                    self._ringtone_active = False
                    self._update_amplifier()
    def stop_ringtone(self) -> None:
        self._cancel.set()
        process = self._ringtone_process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
        try:
            pygame_module = sys.modules.get("pygame")
            if pygame_module is not None:
                pygame_module.mixer.music.stop()
        except Exception:
            pass
        with self._state_lock:
            self._ringtone_active = False
            self._update_amplifier()

    def mute(self) -> None:
        self.stop_ringtone()
        with self._state_lock:
            self._media_senders.clear()
            self._update_amplifier()


class IRLedController:
    def __init__(self, gpio, settings, status: StatusLog):
        self.gpio = gpio
        self.status = status
        self._lock = threading.Lock()
        self._pin = settings.irLedEnablePin
        self._automatic = settings.irLedAuto and settings.cameraAutoNight
        self._manual_enabled = settings.irLedManualEnabled
        self._enabled = False
        reserved_pins = {
            TOUCH_RING_PIN,
            settings.bellPin,
            DOOR_OPENER_PIN,
            settings.speakerEnablePin,
        }
        if self._pin is not None and self._pin in reserved_pins:
            self.status.add(
                f"GPIO {self._pin} ist bereits belegt; IR-LED-Pin wird ignoriert.",
                "bad",
            )
            self._pin = None
        if self._pin is None:
            return
        self.gpio.setup(self._pin, self.gpio.OUT, initial=self.gpio.LOW)
        if self._automatic:
            night, _lux, _source = cached_mode()
            self.set_night_mode(night)
        else:
            self._write(self._manual_enabled)
        self.status.add(
            f"IR-LED-Enable an BCM GPIO {self._pin} bereit"
            + (
                " (Low-Light-Automatik)."
                if self._automatic
                else f" (manuell {'ein' if self._enabled else 'aus'})."
            ),
            "ok",
        )

    def _write(self, enabled: bool) -> None:
        if self._pin is None:
            self._enabled = False
            return
        self._enabled = bool(enabled)
        self.gpio.output(
            self._pin,
            self.gpio.HIGH if self._enabled else self.gpio.LOW,
        )

    def apply_mode(self, automatic: bool, manual_enabled: bool) -> bool:
        with self._lock:
            self._automatic = bool(automatic)
            self._manual_enabled = bool(manual_enabled)
            if self._automatic:
                night, _lux, _source = cached_mode()
                self._write(night)
            else:
                self._write(self._manual_enabled)
            return self._enabled

    def snapshot_mode(self) -> tuple[bool, bool, bool]:
        with self._lock:
            return self._automatic, self._manual_enabled, self._enabled

    def restore_mode(self, state: tuple[bool, bool, bool]) -> None:
        with self._lock:
            self._automatic, self._manual_enabled, enabled = state
            self._write(enabled)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def toggle(self) -> bool:
        with self._lock:
            if self._pin is None:
                raise RuntimeError("IR-Enable ist nicht konfiguriert.")
            self._write(not self._enabled)
            return self._enabled

    def live_status(self) -> dict:
        with self._lock:
            return {"available": self._pin is not None, "enabled": self._enabled}

    def set_live_enabled(self, enabled: bool) -> bool:
        with self._lock:
            if self._pin is None:
                raise RuntimeError("IR-Enable ist nicht konfiguriert.")
            self._write(enabled)
            return self._enabled

    def set_night_mode(self, night: bool) -> None:
        with self._lock:
            if self._automatic:
                self._write(night)
            else:
                self._write(self._manual_enabled)

    def pause_for_probe(self) -> bool:
        with self._lock:
            previous = self._enabled
            self._write(False)
            return previous

    def restore(self, enabled: bool) -> None:
        with self._lock:
            self._write(enabled)

    def test_enable(self, duration: float = 3.0) -> int:
        with self._lock:
            if self._pin is None:
                raise RuntimeError("IR-Enable ist nicht konfiguriert oder der GPIO ist belegt.")
            previous = self._enabled
            self._write(True)
            try:
                time.sleep(max(0.1, float(duration)))
            finally:
                self._write(previous)
            return self._pin

    def close(self) -> None:
        with self._lock:
            self._write(False)


class StreamingOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.sequence = 0
        self.condition = threading.Condition()

    def write(self, buffer):
        with self.condition:
            self.frame = bytes(buffer)
            self.sequence += 1
            self.condition.notify_all()
        return len(buffer)

    def wait_for_frame(self, after_sequence: int, timeout: float = 5):
        with self.condition:
            self.condition.wait_for(
                lambda: self.sequence != after_sequence,
                timeout=timeout,
            )
            return self.sequence, self.frame


class CameraManager:
    def __init__(self, idle_seconds: int, status: StatusLog):
        self.idle_seconds = idle_seconds
        self.status = status
        self.output = StreamingOutput()
        self._camera = None
        self._recording = False
        self._viewers = 0
        self._stop_timer = None
        self._lock = threading.RLock()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._recording

    def acquire(self) -> None:
        with self._lock:
            self._viewers += 1
            if self._stop_timer:
                self._stop_timer.cancel()
                self._stop_timer = None
            if not self._recording:
                self._start()

    def release(self) -> None:
        with self._lock:
            self._viewers = max(0, self._viewers - 1)
            if self._viewers:
                return
            if self.idle_seconds <= 0:
                self._stop()
                return
            self._stop_timer = threading.Timer(self.idle_seconds, self._stop_if_idle)
            self._stop_timer.daemon = True
            self._stop_timer.start()

    def _start(self) -> None:
        try:
            from picamera2 import Picamera2
            from picamera2.encoders import JpegEncoder
            from picamera2.outputs import FileOutput

            if self._camera is None:
                self._camera = Picamera2()
                config = self._camera.create_video_configuration(
                    main={"size": (1280, 720)},
                    controls={"FrameRate": 15},
                )
                self._camera.configure(config)
            self._camera.start_recording(JpegEncoder(), FileOutput(self.output))
            self._recording = True
            self.status.add("Kamera für Live-Stream aktiviert.", "ok")
        except Exception as exc:
            self._recording = False
            self.status.add(f"Kamera konnte nicht gestartet werden: {exc}", "bad")
            raise

    def _stop_if_idle(self) -> None:
        with self._lock:
            if self._viewers == 0:
                self._stop()

    def _stop(self) -> None:
        if self._recording and self._camera:
            try:
                self._camera.stop_recording()
            except Exception:
                pass
        self._recording = False
        self.status.add("Kamera wegen Inaktivität ausgeschaltet.")

    def close(self) -> None:
        with self._lock:
            if self._stop_timer:
                self._stop_timer.cancel()
            self._stop()
            if self._camera:
                try:
                    self._camera.close()
                except Exception:
                    pass
                self._camera = None



class CallManager:
    MAX_ANSWERED_SECONDS = 300

    def __init__(
        self,
        settings,
        mqtt,
        speaker,
        events,
        status,
        ir_leds=None,
        visitors=None,
        notifier=None,
    ):
        self.settings = settings
        self.notifier = notifier
        self.mqtt = mqtt
        self.speaker = speaker
        self.events = events
        self.status_log = status
        self.ir_leds = ir_leds
        self.visitors = visitors
        self.ring_handler = None
        self._active = None
        self._ir_before_call = None
        self._ringtone_cancel = None
        self._timer = None
        self._deadline = 0
        self._last_ring = None
        self._prewarm_process = None
        self._audio_prewarm_process = None
        self._prewarm_timer = None
        self._mode_probe_timer = None
        self._lock = threading.RLock()
        self._schedule_mode_probe(12)
        if self.settings.cameraStandbyEnabled:
            standby_timer = threading.Timer(4, self._start_prewarm)
            standby_timer.daemon = True
            standby_timer.start()

    def _start_prewarm(self) -> None:
        if self._active and (self._audio_prewarm_process is None
                             or self._audio_prewarm_process.poll() is not None):
            stream = self.settings.mediaStreamName or "doorbell"
            # Starting an ffmpeg consumer took 2 to 9 s under call load; a
            # small in-process RTSP client starts the microphone at once.
            self._audio_prewarm_process = RtspWarmup(f"rtsp://127.0.0.1:8554/{stream}?audio")
        if self._prewarm_process and self._prewarm_process.poll() is None:
            return
        self._stop_prewarm(force=True)
        stream = self.settings.mediaStreamName or "doorbell"
        try:
            # An ffmpeg consumer here cost about 40 MB of RAM and swap around
            # the clock in standby, which pushed the rest of the Pi into swap
            # and slowed the first microphone start after idle to 8-13 s.
            self._prewarm_process = RtspWarmup(f"rtsp://127.0.0.1:8554/{stream}?video")
        except OSError as exc:
            self.status_log.add(f"Kamera-Prewarm konnte nicht starten: {exc}", "warn")
            return
        if not self.settings.cameraStandbyEnabled:
            self._prewarm_timer = threading.Timer(20, self._stop_prewarm)
            self._prewarm_timer.daemon = True
            self._prewarm_timer.start()

    def _stop_prewarm(self, force: bool = False) -> None:
        if self.settings.cameraStandbyEnabled and not force:
            return
        if self._prewarm_timer:
            self._prewarm_timer.cancel()
            self._prewarm_timer = None
        process = self._prewarm_process
        self._prewarm_process = None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()

    def _schedule_mode_probe(self, delay: float = 10) -> None:
        if self._mode_probe_timer:
            self._mode_probe_timer.cancel()
        self._mode_probe_timer = threading.Timer(delay, self._refresh_camera_mode)
        self._mode_probe_timer.daemon = True
        self._mode_probe_timer.start()

    def _refresh_camera_mode(self) -> None:
        self._mode_probe_timer = None
        with self._lock:
            if self._active:
                self._schedule_mode_probe(30)
                return
        previous_ir_state = (
            self.ir_leds.pause_for_probe() if self.ir_leds is not None else False
        )
        updated_ir_state = False
        try:
            probe = [sys.executable, str(BASE_DIR / "media_camera.py"), "--probe"]
            if self.settings.cameraStandbyEnabled:
                probe.append("--standby")
            result = subprocess.run(
                probe,
                check=False,
                timeout=10,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if result.returncode == 0 and self.ir_leds is not None:
                night, _lux, _source = cached_mode()
                self.ir_leds.set_night_mode(night)
                updated_ir_state = True
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            if self.ir_leds is not None and not updated_ir_state:
                self.ir_leds.restore(previous_ir_state)
            self._schedule_mode_probe(60)

    @property
    def target_users(self) -> list[str]:
        return [
            value.strip()
            for value in self.settings.jarvisUsers.split(",")
            if value.strip()
        ]

    def configure_recipients(self, jarvis_users: str) -> None:
        with self._lock:
            # Change future calls immediately; an already ringing/answered call
            # retains its original recipient list and authorization boundary.
            self.settings = replace(self.settings, jarvisUsers=jarvis_users)

    def _notifier_configured(self) -> bool:
        return self.notifier is not None and self.notifier.configured

    def configure_ring_cooldown(self, seconds):
        with self._lock:
            self.settings = replace(self.settings, ringCooldownSeconds=seconds)

    def _active_target_users(self) -> list[str]:
        return self._active.get("targetUsers", self.target_users) if self._active else self.target_users

    def _base_url(self) -> str:
        return self.settings.publicBaseUrl or f"http://{socket.gethostname()}:{HTTP_PORT}"

    def _media_base_url(self) -> str:
        return self.settings.mediaBaseUrl or f"http://{socket.gethostname()}:1984"

    def _webrtc_url(self, microphone: bool = True) -> str:
        media = "video+audio" if microphone else "video"
        return (
            f"{self._media_base_url()}/webrtc.html"
            f"?src={self.settings.mediaStreamName}"
            f"&media={media}"
        )

    def _talk_url(self) -> str:
        return (
            f"{self._media_base_url()}/webrtc.html"
            f"?src={self.settings.mediaStreamName}_talk"
            f"&media=microphone"
        )

    def ring(self, reason: str = "button") -> dict:
        with self._lock:
            self.check_timeout()
            targets = self.target_users
            test_call = reason in {"test", "mqtt-test"}
            if test_call:
                if self._active:
                    raise ValueError("Ein Klingelruf läuft bereits.")
                if not targets and not self._notifier_configured():
                    raise ValueError("Speichere zuerst mindestens einen NexusHome-Nutzer oder eine Benachrichtigung.")
                targets = targets[:1]
            now = time.monotonic()
            if self._last_ring is not None and now - self._last_ring < self.settings.ringCooldownSeconds:
                if test_call:
                    raise ValueError("Die Klingel ist noch im Cooldown. Versuche es gleich erneut.")
                return dict(self._active) if self._active else {'state': 'cooldown'}
            self._last_ring = now
            if self._active:
                # Keep call, media, owner and deadline unchanged. A repeat press
                # is a bell event, not another call setup.
                self.mqtt.publish('ring', 'on')
                self.mqtt.publish('ring/event', {'sequence': uuid.uuid4().hex,
                    'callId': self._active['callId'], 'repeat': True,
                    'targetUsers': list(self._active_target_users()), 'time': int(time.time())})
                if reason == 'button' and self.ring_handler is not None:
                    self.ring_handler()
                self.status_log.add(f'Erneutes Klingeln ({reason}); laufender Ruf bleibt bestehen.', 'ok')
                return dict(self._active)

            call_id = uuid.uuid4().hex
            self._ir_before_call = self.ir_leds.snapshot_mode() if self.ir_leds is not None else None
            self._active = {
                "callId": call_id,
                "state": "ringing",
                "reason": reason,
                "targetUsers": targets,
                "createdAt": int(time.time()),
                "expiresAt": int(time.time()) + self.settings.callTimeoutSeconds,
                "videoUrl": f"{self._base_url()}/video.html",
                "streamUrl": self._webrtc_url(microphone=False),
                "mediaUrl": self._webrtc_url(microphone=True),
                "mediaTransport": "webrtc-direct",
                "previewUrl": f"{self._base_url()}/api/call-preview?callId={call_id}",
                "talkUrl": self._talk_url(),
                "irEnabled": self.ir_leds.enabled if self.ir_leds is not None else False,
            }
            self._arm_timeout(self.settings.callTimeoutSeconds, 'timeout')

            # Ringtone, camera warm-up and signaling start in parallel.
            # A test call checks the phone path only; it must stay silent at
            # the door (no local ringtone, no bell relay via ring_handler).
            ringtone_started = threading.Event()
            self._ringtone_cancel = threading.Event()
            if not test_call:
                threading.Thread(
                    target=self.speaker.play,
                    args=(BASE_DIR / "klingel.wav", ringtone_started, self._ringtone_cancel),
                    daemon=True,
                ).start()
            self._start_prewarm()
            if self.visitors is not None:
                self.visitors.capture_async(reason, call_id)
            self._publish()
            if self._notifier_configured():
                self.notifier.send_async(self._active, test=test_call)
            # ioBroker drives the real house chime from NexusEntry/ring. The
            # phone push depends only on call/event, so a test call skips it.
            if not test_call:
                self.mqtt.publish("ring", "on")
            if reason == "button" and self.ring_handler is not None:
                self.ring_handler()
            self.status_log.add(
                f"Klingelruf gestartet (Quelle: {reason})"
                + (
                    f" für {', '.join(targets)}."
                    if targets
                    else (
                        "; Benachrichtigung ohne NexusHome-Nutzer."
                        if self._notifier_configured()
                        else "; noch keine NexusHome-Nutzer oder Benachrichtigung konfiguriert."
                    )
                ),
                "ok" if targets or self._notifier_configured() else "warn",
            )
            return dict(self._active)

    def _arm_timeout(self, seconds, reason):
        if self._timer:
            self._timer.cancel()
        call_id = self._active['callId']
        self._deadline = time.monotonic() + seconds
        self._active['expiresAt'] = int(time.time() + seconds)
        self._timer = threading.Timer(seconds, lambda: self._expire(call_id, reason))
        self._timer.daemon = True
        self._timer.start()

    def _expire(self, call_id, reason):
        with self._lock:
            # A timer that already fired before cancellation must never end a new
            # call, nor the same call after it was answered and got a new deadline.
            if self._active and self._active['callId'] == call_id and time.monotonic() >= self._deadline:
                self.end(reason)

    def check_timeout(self):
        with self._lock:
            if self._active and time.monotonic() >= self._deadline:
                self.end('duration-limit' if self._active['state'] == 'answered' else 'timeout')

    def command(self, action: str, user: str = "", call_id: str = "") -> bool:
        action = action.lower().strip()
        with self._lock:
            if not self._active:
                return False
            if call_id and call_id != self._active["callId"]:
                self.status_log.add("Veralteter Call-Befehl verworfen.", "warn")
                return False
            targets = self._active_target_users()
            if targets and user and user not in targets:
                self.status_log.add(
                    f"Call-Befehl von nicht berechtigtem Nutzer '{user}' verworfen.",
                    "warn",
                )
                return False
            if action == "answer":
                if self._active["state"] == "answered":
                    # A second recipient can open a talk channel while the
                    # first recipient keeps ownership of the shared call.
                    return bool(user) or not targets
                if self._ringtone_cancel is not None:
                    self._ringtone_cancel.set()
                self.speaker.stop_ringtone()
                self._active["state"] = "answered"
                self._active["answeredBy"] = user
                self._arm_timeout(self.MAX_ANSWERED_SECONDS, 'duration-limit')
                self._publish()
                self.status_log.add(f"Klingelruf angenommen ({user or 'web'}); Freiton gestoppt.", "ok")
                return True
            if action in {"toggleir", "toggle_ir"}:
                if self.ir_leds is None:
                    return False
                try:
                    enabled = self.ir_leds.toggle()
                except RuntimeError as exc:
                    self.status_log.add(str(exc), "warn")
                    return False
                self._active["irEnabled"] = enabled
                self._publish()
                self.status_log.add(f"IR im Anruf {'aktiviert' if enabled else 'deaktiviert'}.", "ok")
                return True
            if action in {"reject", "end", "hangup"}:
                if self._active["state"] == "answered" and user != self._active.get("answeredBy", ""):
                    return False
                self.end(action, user)
                return True
            return False

    def set_live_ir(self, enabled: bool) -> bool:
        with self._lock:
            if self.ir_leds is None:
                raise RuntimeError("IR-Enable ist nicht konfiguriert.")
            enabled = self.ir_leds.set_live_enabled(enabled)
            if self._active and self._active.get("irEnabled") is not enabled:
                self._active["irEnabled"] = enabled
                self._publish()
            return enabled

    def end(self, reason: str, user: str = "") -> None:
        with self._lock:
            if not self._active:
                return
            if self._timer:
                self._timer.cancel()
                self._timer = None
            finished = self._active
            self._active = None  # Release the call even when signaling/cleanup fails.
            self._deadline = 0
            finished["state"] = "ended"
            if self.ir_leds is not None and self._ir_before_call is not None:
                try:
                    self.ir_leds.restore_mode(self._ir_before_call)
                    finished["irEnabled"] = self.ir_leds.enabled
                except Exception as exc:
                    self.status_log.add(f'IR-Rückstellung fehlgeschlagen: {exc}', 'warn')
                self._ir_before_call = None
            finished["endReason"] = reason
            if user:
                finished["user"] = user
            self.status_log.add(
                f"Klingelruf beendet ({reason}"
                + (f", {user}" if user else "")
                + f", Dauer {int(time.time()) - int(finished.get('createdAt', time.time()))} s).",
                "ok",
            )
            for send in (lambda: self.mqtt.publish('call/event', dict(finished)),
                         lambda: self.events.send('call', dict(finished)),
                         lambda: self.mqtt.publish('ring', 'off')):
                try:
                    send()
                except Exception as exc:
                    self.status_log.add(f'Rufende konnte nicht signalisiert werden: {exc}', 'warn')
            if self._ringtone_cancel is not None:
                self._ringtone_cancel.set()
            try:
                self.speaker.mute()
            except Exception as exc:
                self.status_log.add(f'Ruf-Audio konnte nicht gestoppt werden: {exc}', 'warn')
            audio = self._audio_prewarm_process
            self._audio_prewarm_process = None
            ready_after = getattr(audio, "ready_after", None)
            warmup_error = getattr(audio, "error", "")
            if isinstance(ready_after, (int, float)):
                self.status_log.add(f"Mikrofon war {ready_after:.1f} s nach dem Klingeln bereit.", "ok")
            elif isinstance(warmup_error, str) and warmup_error:
                self.status_log.add(f"Mikrofon-Vorstart fehlgeschlagen: {warmup_error}", "warn")
            if audio and audio.poll() is None:
                audio.terminate()
                # Waiting for the old consumer must not delay the next ring.
                threading.Thread(target=self._reap_audio, args=(audio,), daemon=True).start()
            self._stop_prewarm()
            self._schedule_mode_probe(10)

    @staticmethod
    def _reap_audio(audio):
        try:
            audio.wait(timeout=2)
        except subprocess.TimeoutExpired:
            audio.kill()
            audio.wait(timeout=2)
        except OSError:
            pass

    def _publish(self) -> None:
        if self._active:
            payload = dict(self._active)
            self.mqtt.publish("call/event", payload)
            self.events.send("call", payload)

    def accepts(self, call_id: str, user: str = "") -> bool:
        with self._lock:
            if not self._active or not call_id or call_id != self._active["callId"]:
                return False
            targets = self._active_target_users()
            return not targets or not user or user in targets

    def snapshot(self):
        with self._lock:
            return dict(self._active) if self._active else None


class MicrophoneTestRecorder:
    SAMPLE_RATE = 48000
    MAX_SECONDS = 300

    def __init__(
        self, capture_device: str, capture_channel: int = 1,
        gain_percent: int = 100, high_pass_enabled: bool = True,
        high_pass_cutoff_hz: int = 100, finished_callback=None,
    ):
        self.capture_device = str(capture_device or "default").strip()
        self.capture_channel = max(1, min(2, int(capture_channel)))
        self.gain_percent = max(0, min(4000, int(gain_percent)))
        self.high_pass_enabled = bool(high_pass_enabled)
        self.high_pass_cutoff_hz = max(20, min(500, int(high_pass_cutoff_hz)))
        self.finished_callback = finished_callback
        self._lock = threading.RLock()
        self._state = None

    def configure_processing(
        self, gain_percent: int, high_pass_enabled: bool, high_pass_cutoff_hz: int
    ) -> None:
        """Apply saved processing settings to the next diagnostic recording."""
        with self._lock:
            self.gain_percent = max(0, min(4000, int(gain_percent)))
            self.high_pass_enabled = bool(high_pass_enabled)
            self.high_pass_cutoff_hz = max(20, min(500, int(high_pass_cutoff_hz)))

    def start(self) -> dict:
        with self._lock:
            if self._state is not None:
                raise RuntimeError("Es existiert bereits eine Mikrofonaufnahme.")
            temporary = tempfile.NamedTemporaryFile(
                prefix="nexusentry-microphone-test-",
                suffix=".wav",
                delete=False,
            )
            path = Path(temporary.name)
            temporary.close()
            process = subprocess.Popen(
                [
                    "arecord", "-q", "-D", self.capture_device,
                    "-t", "raw", "-f", "S16_LE",
                    "-r", str(self.SAMPLE_RATE), "-c", "2", "-",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            session_id = uuid.uuid4().hex
            state = {
                "id": session_id,
                "path": path,
                "process": process,
                "thread": None,
                "started": time.monotonic(),
                "recording": True,
                "stopRequested": False,
                "frames": 0,
                "sampleSum": 0,
                "squareSum": 0,
                "minimum": 32767,
                "maximum": -32768,
                "levelPercent": 0.0,
                "dcOffset": 0.0,
                "playbackGain": 1.0,
                "error": "",
            }
            self._state = state
            thread = threading.Thread(
                target=self._capture,
                args=(state,),
                name="microphone-test-recorder",
                daemon=True,
            )
            state["thread"] = thread
            thread.start()
            return self.status(session_id)

    def _capture(self, state: dict) -> None:
        process = state["process"]
        try:
            with wave.open(str(state["path"]), "wb") as recording:
                recording.setnchannels(1)
                recording.setsampwidth(2)
                recording.setframerate(self.SAMPLE_RATE)
                pending = b""
                high_pass = HighPassFilter(
                    self.SAMPLE_RATE, self.high_pass_cutoff_hz
                ) if self.high_pass_enabled else None
                while True:
                    incoming = process.stdout.read(4096)
                    if not incoming:
                        break
                    chunk = pending + incoming
                    complete = len(chunk) - (len(chunk) % 4)
                    pending = chunk[complete:]
                    if not complete:
                        continue
                    stereo = array("h")
                    stereo.frombytes(chunk[:complete])
                    samples = array("h", stereo[self.capture_channel - 1::2])
                    if high_pass is not None:
                        samples = high_pass.process(samples)
                    samples = apply_gain(samples, self.gain_percent)
                    recording.writeframesraw(samples.tobytes())
                    sample_sum = sum(samples)
                    chunk_mean = sample_sum / len(samples) if samples else 0.0
                    peak = max((abs(value - chunk_mean) for value in samples), default=0)
                    with self._lock:
                        if self._state is not state:
                            break
                        state["frames"] += len(samples)
                        state["sampleSum"] += sample_sum
                        state["squareSum"] += sum(value * value for value in samples)
                        if samples:
                            state["minimum"] = min(state["minimum"], min(samples))
                            state["maximum"] = max(state["maximum"], max(samples))
                        state["levelPercent"] = round(min(100.0, peak / 32767 * 100), 1)
                        if state["frames"] >= self.SAMPLE_RATE * self.MAX_SECONDS:
                            state["stopRequested"] = True
                            process.terminate()
        except (OSError, wave.Error) as exc:
            with self._lock:
                if self._state is state:
                    state["error"] = str(exc)
            if process.poll() is None:
                process.terminate()
        finally:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            stderr = process.stderr.read().decode("utf-8", errors="replace").strip()
            with self._lock:
                if self._state is state:
                    if (
                        process.returncode not in {0, 255, -15}
                        and not state["stopRequested"]
                        and not state["error"]
                    ):
                        state["error"] = stderr or f"arecord-Code {process.returncode}"
            try:
                if not state["error"] and state["frames"]:
                    self._normalize_recording(state)
            except (OSError, wave.Error) as exc:
                with self._lock:
                    if self._state is state:
                        state["error"] = f"Aufnahme konnte nicht aufbereitet werden: {exc}"
            with self._lock:
                if self._state is state:
                    state["recording"] = False
                    state["levelPercent"] = 0.0
            if self.finished_callback:
                self.finished_callback()

    def _normalize_recording(self, state: dict) -> None:
        frames = state["frames"]
        dc_offset = state["sampleSum"] / frames
        variance = max(0.0, state["squareSum"] / frames - dc_offset * dc_offset)
        ac_rms = math.sqrt(variance)
        # Keep replay faithful to the live-call path. Extra normalization hid
        # the effect of the configured microphone gain in this diagnostic.
        playback_gain = 1.0
        temporary = tempfile.NamedTemporaryFile(
            prefix="nexusentry-microphone-normalized-",
            suffix=".wav",
            dir=str(state["path"].parent),
            delete=False,
        )
        normalized_path = Path(temporary.name)
        temporary.close()
        try:
            with wave.open(str(state["path"]), "rb") as source, wave.open(
                str(normalized_path), "wb"
            ) as target:
                target.setparams(source.getparams())
                while True:
                    raw = source.readframes(8192)
                    if not raw:
                        break
                    samples = array("h")
                    samples.frombytes(raw)
                    normalized = array(
                        "h",
                        (
                            max(
                                -32768,
                                min(32767, round((value - dc_offset) * playback_gain)),
                            )
                            for value in samples
                        ),
                    )
                    target.writeframesraw(normalized.tobytes())
            normalized_path.replace(state["path"])
        finally:
            normalized_path.unlink(missing_ok=True)
        with self._lock:
            if self._state is state:
                state["dcOffset"] = round(dc_offset, 1)
                state["playbackGain"] = round(playback_gain, 2)

    def status(self, session_id: str) -> dict:
        with self._lock:
            state = self._require(session_id)
            frames = state["frames"]
            mean = state["sampleSum"] / frames if frames else 0.0
            variance = (
                max(0.0, state["squareSum"] / frames - mean * mean)
                if frames else 0.0
            )
            rms = math.sqrt(variance)
            peak = (
                max(
                    abs(state["minimum"] - mean),
                    abs(state["maximum"] - mean),
                )
                if frames else 0.0
            )
            return {
                "sessionId": state["id"],
                "captureChannel": self.capture_channel,
                "gainPercent": self.gain_percent,
                "highPassEnabled": self.high_pass_enabled,
                "highPassCutoffHz": self.high_pass_cutoff_hz,
                "recording": state["recording"],
                "durationSeconds": round(frames / self.SAMPLE_RATE, 2),
                "levelPercent": state["levelPercent"],
                "peakPercent": round(min(100.0, peak / 32767 * 100), 1),
                "rms": round(rms, 1),
                "dcOffset": state["dcOffset"],
                "playbackGain": state["playbackGain"],
                "hasAudio": frames > 0 and not state["recording"] and not state["error"],
                "error": state["error"],
            }

    def stop(self, session_id: str) -> dict:
        with self._lock:
            state = self._require(session_id)
            process = state["process"]
            thread = state["thread"]
            if state["recording"]:
                state["stopRequested"] = True
                process.terminate()
        if thread is not threading.current_thread():
            thread.join(timeout=8)
        if thread.is_alive():
            process.kill()
            thread.join(timeout=3)
        with self._lock:
            if state["recording"]:
                raise RuntimeError("Die Mikrofonaufnahme konnte nicht beendet werden.")
            result = self.status(session_id)
            if result["error"]:
                raise RuntimeError(result["error"])
            return result

    def audio_path(self, session_id: str) -> Path:
        with self._lock:
            state = self._require(session_id)
            if state["recording"] or state["error"] or state["frames"] <= 0:
                raise RuntimeError("Die Aufnahme ist noch nicht abspielbereit.")
            return state["path"]

    def cleanup(self, session_id: str = "") -> bool:
        with self._lock:
            state = self._state
            if state is None or (session_id and session_id != state["id"]):
                return False
        try:
            self.stop(state["id"])
        except RuntimeError:
            pass
        with self._lock:
            if self._state is state:
                self._state = None
        state["path"].unlink(missing_ok=True)
        return True

    def _require(self, session_id: str) -> dict:
        if self._state is None or not session_id or session_id != self._state["id"]:
            raise ValueError("Mikrofonaufnahme nicht gefunden oder bereits gelöscht.")
        return self._state
class DoorbellController:
    def __init__(
        self,
        gpio,
        settings,
        mqtt,
        speaker,
        call,
        status,
        events,
        camera_snapshot=None,
    ):
        self.gpio = gpio
        self.settings = settings
        self.mqtt = mqtt
        self.speaker = speaker
        self.call = call
        self.status = status
        self.events = events
        self._camera_snapshot = camera_snapshot
        self._operation_lock = threading.Lock()
        self._relay_lock = threading.Lock()
        self._open_request_lock = threading.Lock()
        self.call.ring_handler = self._relay_on_ring
        self._hardware_test_lock = threading.Lock()
        self._hardware_test_active = threading.Event()
        self.fingerprint_health = FingerprintHealth(
            FingerprintManager, self._operation_lock, self._hardware_test_active,
            self.mqtt, self.status,
        )
        self._aux_inputs = {}
        self._settings_update_lock = threading.Lock()
        self._settings_restart_timer = None
        self._last_bell = 0.0
        self._bell_pin = settings.bellPin
        self._bell_active_level = self.gpio.LOW if settings.bellActiveLow else self.gpio.HIGH
        self._bell_inactive_level = self.gpio.HIGH if settings.bellActiveLow else self.gpio.LOW
        self._bell_armed = False
        self._bell_generation = 0
        self._bell_state_lock = threading.Lock()
        self._microphone_test_guard = threading.Lock()
        self._microphone_test_lock_held = False
        self.microphone_test = MicrophoneTestRecorder(
            settings.audioCaptureDevice,
            settings.audioCaptureChannel,
            settings.microphoneGainPercent,
            settings.microphoneHighPassEnabled,
            settings.microphoneHighPassCutoffHz,
            finished_callback=self._finish_microphone_test,
        )

    def start_microphone_test(self) -> dict:
        self.cleanup_microphone_test()
        if not self._hardware_test_lock.acquire(blocking=False):
            raise RuntimeError("Ein anderer Hardwaretest läuft bereits.")
        with self._microphone_test_guard:
            self._microphone_test_lock_held = True
        self._hardware_test_active.set()
        try:
            current = SettingsManager.getAppSettings()
            self.microphone_test.configure_processing(
                current.microphoneGainPercent,
                current.microphoneHighPassEnabled,
                current.microphoneHighPassCutoffHz,
            )
            result = self.microphone_test.start()
        except Exception:
            self._finish_microphone_test()
            raise
        self.status.add("Mikrofon-Liveaufnahme gestartet.", "info")
        return result

    def microphone_test_status(self, session_id: str) -> dict:
        return self.microphone_test.status(session_id)

    def stop_microphone_test(self, session_id: str) -> dict:
        result = self.microphone_test.stop(session_id)
        result["audioUrl"] = (
            "/api/microphone-test/audio?id=" + quote(session_id, safe="")
        )
        self.status.add(
            "Mikrofonaufnahme beendet "
            f"({result['durationSeconds']:.1f} s, Spitze {result['peakPercent']:.1f} %).",
            "ok" if result["hasAudio"] else "warn",
        )
        return result

    def microphone_test_audio(self, session_id: str) -> Path:
        return self.microphone_test.audio_path(session_id)

    def play_microphone_test(self, session_id: str) -> dict:
        if not self._hardware_test_lock.acquire(blocking=False):
            raise RuntimeError("Ein anderer Hardwaretest läuft bereits.")
        self._hardware_test_active.set()
        try:
            recording = self.microphone_test.audio_path(session_id)
            self.speaker.play_wav(recording)
            playback_channel = max(
                1, min(2, int(self.settings.speakerPlaybackChannel))
            )
            self.status.add(
                f"Mikrofonaufnahme über Lautsprecherkanal {playback_channel} abgespielt.",
                "ok",
            )
            return {
                "ok": True,
                "playbackChannel": playback_channel,
            }
        finally:
            self._hardware_test_active.clear()
            self._hardware_test_lock.release()

    def cleanup_microphone_test(self, session_id: str = "") -> bool:
        cleaned = self.microphone_test.cleanup(session_id)
        if cleaned:
            self.status.add("Temporäre Mikrofonaufnahme gelöscht.", "info")
        return cleaned

    def _finish_microphone_test(self) -> None:
        with self._microphone_test_guard:
            if not self._microphone_test_lock_held:
                return
            self._microphone_test_lock_held = False
            self._hardware_test_active.clear()
            self._hardware_test_lock.release()

    @staticmethod
    def _fingerprint_led_profiles(settings) -> dict:
        return {
            "ready": {
                "color": settings.fingerprintLedReadyColor,
                "pattern": settings.fingerprintLedReadyPattern,
                "speed": settings.fingerprintLedReadySpeed,
            },
            "scan": {
                "color": settings.fingerprintLedScanColor,
                "pattern": settings.fingerprintLedScanPattern,
                "speed": settings.fingerprintLedScanSpeed,
            },
            "success": {
                "color": settings.fingerprintLedSuccessColor,
                "pattern": settings.fingerprintLedSuccessPattern,
                "speed": 0,
            },
            "error": {
                "color": settings.fingerprintLedErrorColor,
                "pattern": settings.fingerprintLedErrorPattern,
                "speed": 0,
            },
        }

    def apply_fingerprint_led_settings(self, settings) -> None:
        FingerprintManager.configure_led_profiles(
            self._fingerprint_led_profiles(settings)
        )
        if FingerprintManager.connected:
            FingerprintManager.setLedRingReady()
    def setup(self) -> None:
        self.gpio.setmode(self.gpio.BCM)
        self.gpio.setwarnings(False)
        self.gpio.setup(
            TOUCH_RING_PIN, self.gpio.IN, pull_up_down=self.gpio.PUD_UP
        )
        bell_pull = self.gpio.PUD_UP if self.settings.bellActiveLow else self.gpio.PUD_DOWN
        self.gpio.setup(self._bell_pin, self.gpio.IN, pull_up_down=bell_pull)
        self._bell_armed = (
            self.gpio.input(self._bell_pin) == self._bell_inactive_level
        )
        self.gpio.setup(
            DOOR_OPENER_PIN, self.gpio.OUT, initial=self.gpio.LOW
        )
        self._setup_aux_inputs()
        FingerprintManager.configure(
            touch_pin=TOUCH_RING_PIN,
            status_callback=self.status.add,
            led_profiles=self._fingerprint_led_profiles(self.settings),
        )
        FingerprintManager.connect()
        self._add_gpio_event(TOUCH_RING_PIN, self._touch_callback, self.gpio.FALLING)
        self._add_gpio_event(self._bell_pin, self._bell_callback, self.gpio.BOTH)
        self.status.add(
            f"Klingeltaster bereit: BCM GPIO {self._bell_pin}, "
            + ("aktiv LOW." if self.settings.bellActiveLow else "aktiv HIGH."),
            "ok",
        )
        if not self._bell_armed:
            self.status.add(
                "Klingeltaster nicht scharf: Eingang liegt beim Start bereits aktiv; "
                "warte auf 500 ms stabilen Ruhepegel.",
                "warn",
            )

    def _setup_aux_inputs(self) -> None:
        reserved = {
            TOUCH_RING_PIN,
            self._bell_pin,
            DOOR_OPENER_PIN,
            self.settings.speakerEnablePin,
            self.settings.irLedEnablePin,
        }
        for name, label, pin in (
            ("input1", "Eingang 1", self.settings.auxInput1Pin),
            ("input2", "Eingang 2", self.settings.auxInput2Pin),
        ):
            if pin is None:
                continue
            if pin in reserved or pin in self._aux_inputs.values():
                self.status.add(
                    f"{label}: GPIO {pin} ist bereits belegt und wird ignoriert.",
                    "bad",
                )
                continue
            self.gpio.setup(pin, self.gpio.IN, pull_up_down=self.gpio.PUD_UP)
            self._aux_inputs[name] = pin
            self.status.add(
                f"{label} an BCM GPIO {pin} bereit (aktiv LOW, interner Pull-up).",
                "ok",
            )

    def _add_gpio_event(self, pin, callback, edge) -> None:
        try:
            self.gpio.add_event_detect(
                pin,
                edge,
                callback=callback,
                bouncetime=300,
            )
        except RuntimeError as exc:
            self.status.add(f"GPIO-Interrupt für Pin {pin} fehlgeschlagen: {exc}", "bad")

    def _touch_callback(self, _channel) -> None:
        if self._hardware_test_active.is_set() or FingerprintManager.ignoreTouchRing:
            return
        threading.Thread(target=self._confirm_touch, daemon=True).start()

    def _confirm_touch(self) -> None:
        time.sleep(0.06)
        # A health probe briefly shares the sensor lock. Preserve the touch edge
        # until it finishes instead of dropping the user's scan request.
        deadline = time.monotonic() + 3
        while self.fingerprint_health.probing.is_set():
            if time.monotonic() >= deadline or self._hardware_test_active.is_set():
                return
            time.sleep(0.02)
        if self._hardware_test_active.is_set():
            return
        if self.gpio.input(TOUCH_RING_PIN) == self.gpio.LOW:
            self.start_scan()

    def _bell_callback(self, _channel) -> None:
        with self._bell_state_lock:
            self._bell_generation += 1
            generation = self._bell_generation
        threading.Thread(
            target=self._evaluate_bell_state,
            args=(generation,),
            daemon=True,
        ).start()

    def _evaluate_bell_state(self, generation: int) -> None:
        if self._hardware_test_active.is_set():
            return
        level = self.gpio.input(self._bell_pin)
        if level == self._bell_inactive_level:
            time.sleep(0.5)
            with self._bell_state_lock:
                if (
                    generation == self._bell_generation
                    and self.gpio.input(self._bell_pin) == self._bell_inactive_level
                ):
                    self._bell_armed = True
            return

        time.sleep(0.1)
        with self._bell_state_lock:
            if generation != self._bell_generation:
                return
            if self.gpio.input(self._bell_pin) != self._bell_active_level:
                return
            if not self._bell_armed:
                self.status.add(
                    "Aktiver Klingeltasterpegel ohne stabilen Ruhepegel ignoriert.",
                    "warn",
                )
                return
            now = time.monotonic()
            if now - self._last_bell < 3.0:
                return
            self._bell_armed = False
            self._last_bell = now
        self.status.add(f"Klingeltaster an GPIO {self._bell_pin} bestätigt.", "ok")
        self.call.ring("button")
    def start_scan(self) -> bool:
        if self._operation_lock.locked():
            return False
        threading.Thread(target=self._scan_worker, daemon=True).start()
        return True

    def _scan_worker(self) -> None:
        if self._hardware_test_active.is_set():
            return
        with self._operation_lock:
            if self._hardware_test_active.is_set():
                return
            try:
                FingerprintManager.setLedRingScan()
                match = FingerprintManager.scanFingerprint()
            except Exception as exc:
                FingerprintManager.last_error = f"R503-Scan fehlgeschlagen: {exc}"
                match = FingerprintManager.FingerMatch(ScanResult.error, returnCode=-1)
            self.fingerprint_health.observe_scan(match, FingerprintManager.last_error)
            if match.scanResult == ScanResult.matchFound:
                self.status.add(
                    f"Fingerabdruck erkannt: {match.matchName} "
                    f"(Slot {match.matchId}, Konfidenz {match.matchConfidence}).",
                    "ok",
                )
                self.mqtt.publish("matchId", match.matchId)
                self.mqtt.publish("matchName", match.matchName)
                self.mqtt.publish("matchConfidence", match.matchConfidence)
                self.open_door(f"fingerprint:{match.matchId}")
                self.mqtt.publish("ring", "off")
                time.sleep(1)
                FingerprintManager.setLedRingReady()
            elif match.scanResult == ScanResult.noMatchFound:
                FingerprintManager.setLedRingError()
                self.status.add("Unbekannter Fingerabdruck erkannt.", "warn")
                if self.settings.unknownFingerprintCallsEnabled:
                    self.call.ring("unknown-fingerprint")
                time.sleep(1)
                FingerprintManager.setLedRingReady()
            elif match.scanResult == ScanResult.error:
                self.status.add(
                    FingerprintManager.last_error or "Fingerprint-Scan fehlgeschlagen.",
                    "bad",
                )

    def start_enrollment(self, name) -> bool:
        if self._operation_lock.locked():
            self.status.add("Scanner ist gerade beschäftigt.", "warn")
            return False
        threading.Thread(
            target=self._enroll_worker,
            args=(name,),
            daemon=True,
        ).start()
        return True

    def _enroll_worker(self, name) -> None:
        with self._operation_lock:
            success = FingerprintManager.enrollFinger(None, name)
            self.events.send(
                "fingerlist",
                {"html": FingerprintManager.getFingerListAsHtmlOptionList()},
            )
            self.events.send(
                "enrollment",
                {
                    "success": success,
                    "message": (
                        "Fingerabdruck gespeichert."
                        if success
                        else FingerprintManager.last_error
                    ),
                },
            )

    def _pulse_door_opener(self, source: str) -> None:
        with self._relay_lock:
            self.status.add(f"Relaisimpuls ausgelöst ({source}).", "ok")
            self.gpio.output(DOOR_OPENER_PIN, self.gpio.HIGH)
            try:
                time.sleep(self.settings.relayPulseSeconds)
            finally:
                self.gpio.output(DOOR_OPENER_PIN, self.gpio.LOW)

    def _relay_on_ring(self) -> None:
        if self.settings.relayAction == "bell":
            threading.Thread(target=self._pulse_door_opener, args=("Hausklingel",), daemon=True).start()

    def _request_door_open(self, source: str) -> None:
        if not self._open_request_lock.acquire(blocking=False):
            return
        try:
            self.status.add(f"Türöffnung angefordert ({source}).", "ok")
            self.mqtt.publish("door/openEvent", {"requestId": uuid.uuid4().hex, "source": source, "createdAt": int(time.time())})
            self.mqtt.publish("door/openRequested", "true")
            try:
                # The default is MQTT only. GPIO pulses require the user's
                # explicit selection of the door-opener role in configuration.
                if self.settings.relayAction == "door":
                    self._pulse_door_opener(source)
                else:
                    time.sleep(1)
            finally:
                self.mqtt.publish("door/openRequested", "false")
                self.mqtt.publish("doorOpener", "false")
        finally:
            self._open_request_lock.release()

    def open_door(self, source: str = "web") -> None:
        threading.Thread(
            target=self._request_door_open,
            args=(source,),
            daemon=True,
        ).start()

    def _hardware_result(
        self,
        device: str,
        ok: bool,
        message: str,
        level: str | None = None,
        **details,
    ) -> dict:
        level = level or ("ok" if ok else "bad")
        self.status.add(f"Hardwaretest {device}: {message}", level)
        return {
            "device": device,
            "ok": ok,
            "level": level,
            "message": message,
            **details,
        }

    def run_hardware_test(self, device: str) -> dict:
        device = str(device or "").strip().lower()
        tests = {
            "microphone": self._test_microphone,
            "speaker": self._test_speaker,
            "camera": self._test_camera,
            "ir": self._test_ir_enable,
            "button": self._test_button,
            "fingerprint": self._test_fingerprint,
            "fingerprint-reset": self._reset_fingerprint,
            "relay": self._test_relay,
            "input1": lambda: self._test_aux_input("input1", "Eingang 1"),
            "input2": lambda: self._test_aux_input("input2", "Eingang 2"),
        }
        if device not in tests:
            raise ValueError("Unbekanntes Testgerät.")
        if not self._hardware_test_lock.acquire(blocking=False):
            return self._hardware_result(
                device,
                False,
                "Ein anderer Hardwaretest läuft bereits.",
                "warn",
            )
        self._hardware_test_active.set()
        try:
            return tests[device]()
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            return self._hardware_result(device, False, str(exc))
        finally:
            self._hardware_test_active.clear()
            if self.gpio.input(self._bell_pin) == self._bell_inactive_level:
                with self._bell_state_lock:
                    self._bell_armed = True
            self._hardware_test_lock.release()

    def _test_microphone(self) -> dict:
        duration = 3
        result = subprocess.run(
            [
                "arecord", "-q", "-D", self.settings.audioCaptureDevice,
                "-t", "raw", "-f", "S16_LE",
                "-r", "48000", "-c", "2", "-d", str(duration), "-",
            ],
            capture_output=True,
            timeout=duration + 6,
            check=False,
        )
        if result.returncode:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or f"arecord-Code {result.returncode}")
        stereo = array("h")
        stereo.frombytes(result.stdout[: len(result.stdout) - (len(result.stdout) % 4)])
        capture_channel = max(1, min(2, self.settings.audioCaptureChannel))
        samples = array("h", stereo[capture_channel - 1::2])
        if not samples:
            return self._hardware_result(
                "microphone",
                False,
                "Das Audiogerät lieferte keine Samples.",
            )
        peak = max(abs(value) for value in samples)
        rms = math.sqrt(sum(value * value for value in samples) / len(samples))
        level_percent = round(min(100.0, peak / 32767 * 100), 1)
        detected = peak >= 200
        playback_gain = self.speaker.play_pcm(
            samples.tobytes(),
            sample_rate=48000,
            channels=1,
            normalize=True,
        )
        return self._hardware_result(
            "microphone",
            detected,
            (
                f"Signal erkannt (Spitze {level_percent} %, RMS {rms:.0f}); "
                "die Aufnahme wurde über den Lautsprecher abgespielt."
                if detected
                else "Die Aufnahme war praktisch stumm und wurde zur Kontrolle "
                "über den Lautsprecher abgespielt."
            ),
            None if detected else "warn",
            peak=peak,
            rms=round(rms, 1),
            levelPercent=level_percent,
            durationSeconds=duration,
            playbackGain=round(playback_gain, 2),
            captureChannel=capture_channel,
            playbackChannel=self.settings.speakerPlaybackChannel,
            playbackRate=48000,
        )

    def _test_speaker(self) -> dict:
        self.speaker.test_tone()
        return self._hardware_result(
            "speaker",
            True,
            f"Der Testton wurde über Lautsprecherkanal {self.settings.speakerPlaybackChannel} ausgegeben.",
        )

    def _test_camera(self) -> dict:
        if self._camera_snapshot is None:
            return self._hardware_result(
                "camera",
                False,
                "Kamera-Snapshot ist nicht verfügbar.",
                "warn",
            )
        started = time.perf_counter()
        frame = self._camera_snapshot()
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        validation_error = snapshot_error(frame)
        if validation_error:
            raise RuntimeError(validation_error)
        size_kib = round(len(frame) / 1024, 1)
        return self._hardware_result(
            "camera",
            True,
            f"Kamerabild aufgenommen ({size_kib} KiB in {elapsed_ms} ms); es wurde nicht gespeichert.",
            imageData="data:image/jpeg;base64,"
            + base64.b64encode(frame).decode("ascii"),
            bytes=len(frame),
            elapsedMs=elapsed_ms,
        )

    def _test_ir_enable(self) -> dict:
        ir_leds = getattr(self.call, "ir_leds", None)
        if ir_leds is None:
            return self._hardware_result(
                "ir",
                False,
                "IR-Enable ist nicht verfügbar.",
                "warn",
            )
        pin = ir_leds.test_enable(3.0)
        return self._hardware_result(
            "ir",
            True,
            f"IR-Enable an GPIO {pin} war drei Sekunden HIGH und wurde anschließend zurückgesetzt.",
            gpio=pin,
            active=False,
        )

    def _test_button(self) -> dict:
        self._hardware_test_active.set()
        with self._bell_state_lock:
            self._bell_armed = False
            self._bell_generation += 1
        try:
            if self.gpio.input(self._bell_pin) == self._bell_active_level:
                return self._hardware_result(
                    "button",
                    False,
                    f"GPIO {self._bell_pin} liegt bereits aktiv an. Ruhepegel bzw. Widerstand prüfen.",
                    "warn",
                    gpio=self._bell_pin,
                    active=True,
                )
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if self.gpio.input(self._bell_pin) == self._bell_active_level:
                    return self._hardware_result(
                        "button",
                        True,
                        f"Tastendruck an GPIO {self._bell_pin} erkannt; kein Anruf wurde ausgelöst.",
                        gpio=self._bell_pin,
                        active=True,
                    )
                time.sleep(0.05)
            return self._hardware_result(
                "button",
                False,
                "Innerhalb von 10 Sekunden wurde kein Tastendruck erkannt.",
                "warn",
                gpio=self._bell_pin,
                active=False,
            )
        finally:
            with self._bell_state_lock:
                self._bell_generation += 1
                self._bell_armed = False
            self._hardware_test_active.clear()
            if self.gpio.input(self._bell_pin) == self._bell_inactive_level:
                with self._bell_state_lock:
                    self._bell_armed = True

    def _test_fingerprint(self) -> dict:
        if not FingerprintManager.connected and not FingerprintManager.connect():
            return self._hardware_result(
                "fingerprint",
                False,
                FingerprintManager.last_error or "R503 ist nicht verbunden.",
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.gpio.input(TOUCH_RING_PIN) == self.gpio.LOW:
                break
            time.sleep(0.05)
        else:
            return self._hardware_result(
                "fingerprint",
                False,
                "Innerhalb von 10 Sekunden wurde kein Finger aufgelegt.",
                "warn",
            )

        with self._operation_lock:
            try:
                FingerprintManager.setLedRingScan()
                match = FingerprintManager.scanFingerprint()
                if match.scanResult == ScanResult.matchFound:
                    return self._hardware_result(
                        "fingerprint",
                        True,
                        f"R503 arbeitet; erkannt: {match.matchName} (Slot {match.matchId}).",
                        matchId=match.matchId,
                        confidence=match.matchConfidence,
                    )
                if match.scanResult == ScanResult.noMatchFound:
                    return self._hardware_result(
                        "fingerprint",
                        True,
                        "R503 hat den Finger gelesen; der Abdruck ist nicht gespeichert.",
                        "warn",
                    )
                return self._hardware_result(
                    "fingerprint",
                    False,
                    FingerprintManager.last_error or "Der Finger konnte nicht gelesen werden.",
                    "warn",
                )
            finally:
                FingerprintManager.setLedRingReady()

    def _reset_fingerprint(self) -> dict:
        if not self._operation_lock.acquire(blocking=False):
            return self._hardware_result("fingerprint-reset", False,
                                         "Scanner ist beschäftigt. Bitte später erneut versuchen.", "warn")
        try:
            ok = FingerprintManager.softReset()
            return self._hardware_result(
                "fingerprint-reset", ok,
                "R503 neu gestartet und Verbindung geprüft. Bitte jetzt mit einem Finger testen."
                if ok else FingerprintManager.last_error,
            )
        finally:
            self._operation_lock.release()

    def _test_relay(self) -> dict:
        self._pulse_door_opener("Hardwaretest")
        return self._hardware_result(
            "relay",
            True,
            f"Relais wurde für {self.settings.relayPulseSeconds:g} Sekunden geschaltet.",
        )

    def _test_aux_input(self, name: str, label: str) -> dict:
        pin = self._aux_inputs.get(name)
        if pin is None:
            return self._hardware_result(
                name,
                False,
                f"{label} ist nicht konfiguriert oder der GPIO ist belegt.",
                "warn",
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.gpio.input(pin) == self.gpio.LOW:
                return self._hardware_result(
                    name,
                    True,
                    f"{label} an GPIO {pin} wurde gegen GND aktiv.",
                    gpio=pin,
                    active=True,
                )
            time.sleep(0.05)
        return self._hardware_result(
            name,
            False,
            f"{label} blieb 10 Sekunden inaktiv (HIGH).",
            "warn",
            gpio=pin,
            active=False,
        )

    def mqtt_connected(self) -> None:
        self.fingerprint_health.publish()
        self.publish_settings_state()
        if not self._open_request_lock.locked():
            self.mqtt.publish("door/openRequested", "false", retain=True)

    def publish_settings_state(self, settings=None, root: str = "") -> None:
        settings = settings or SettingsManager.getAppSettings()
        root = root or settings.mqttRootTopic
        state = SettingsManager.mqttState(settings)
        self.mqtt.publish_topic(f"{root}/settings/state", state, retain=True)
        for name, value in state.items():
            if value is None:
                value = "null"
            elif isinstance(value, bool):
                value = "true" if value else "false"
            self.mqtt.publish_topic(
                f"{root}/settings/state/{name}",
                value,
                retain=True,
            )

    def _settings_result(self, root: str, status: str, **details) -> None:
        self.mqtt.publish_topic(
            f"{root}/settings/result",
            {"status": status, **details},
        )

    @staticmethod
    def _decode_setting_value(payload: str):
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            return payload

    def _apply_settings_patch(self, patch: dict, request_id: str = "") -> None:
        old_settings = SettingsManager.getAppSettings()
        old_root = old_settings.mqttRootTopic
        result_context = {"requestId": request_id} if request_id else {}
        try:
            updated = SettingsManager.updatedAppSettings(patch)
        except ValueError as exc:
            self.status.add(f"MQTT-Einstellungen verworfen: {exc}", "warn")
            self._settings_result(old_root, "error", message=str(exc), **result_context)
            return

        changed = sorted(
            name
            for name in patch
            if getattr(old_settings, name) != getattr(updated, name)
        )
        if not changed:
            self.publish_settings_state(old_settings, old_root)
            self._settings_result(old_root, "unchanged", changed=[], **result_context)
            return

        SettingsManager.saveAppSettings(updated)
        self.settings.jarvisUsers = updated.jarvisUsers
        for name in NOTIFY_SETTING_NAMES:
            setattr(self.settings, name, getattr(updated, name))
        self.call.configure_recipients(updated.jarvisUsers)
        self.call.configure_ring_cooldown(updated.ringCooldownSeconds)
        if "speakerVolumePercent" in changed:
            self.speaker.apply_volume(updated.speakerVolumePercent)
        if "ringtoneVolumePercent" in changed:
            self.speaker.settings.ringtoneVolumePercent = updated.ringtoneVolumePercent
        if "ringtoneRepeatEnabled" in changed:
            self.speaker.settings.ringtoneRepeatEnabled = updated.ringtoneRepeatEnabled
        if "relayAction" in changed:
            self.settings.relayAction = updated.relayAction
        if "relayPulseSeconds" in changed:
            self.settings.relayPulseSeconds = updated.relayPulseSeconds
        self.publish_settings_state(updated, old_root)
        self._settings_result(
            old_root,
            "updated",
            changed=changed,
            restartEvaluationScheduled=True,
            **result_context,
        )
        self.status.add("MQTT-Einstellungen gespeichert.", "ok")
        self._schedule_settings_restart()

    def _schedule_settings_restart(self) -> None:
        with self._settings_update_lock:
            if self._settings_restart_timer:
                self._settings_restart_timer.cancel()
            self._settings_restart_timer = threading.Timer(
                2,
                self._finish_settings_update,
            )
            self._settings_restart_timer.daemon = True
            self._settings_restart_timer.start()

    def _finish_settings_update(self) -> None:
        with self._settings_update_lock:
            self._settings_restart_timer = None
        current = SettingsManager.getAppSettings()
        net_changed = any(
            getattr(self.settings, name) != getattr(current, name)
            for name in SettingsManager.MQTT_SETTING_NAMES
        )
        if not net_changed:
            self.status.add(
                "MQTT-Einstellungsblock entspricht dem Startzustand; kein Neustart nötig.",
                "ok",
            )
            return
        self.status.add(
            "MQTT-Einstellungen vollständig übernommen; Dienst wird neu gestartet.",
            "ok",
        )
        self._restart_service()

    def _clear_command_topic(self, topic: str) -> None:
        placeholder = "false" if topic.endswith("/call/test") else "{}"
        self.mqtt.publish_topic(topic, placeholder, retain=True)

    def _restart_service(self) -> None:
        time.sleep(1)
        try:
            result = subprocess.run(
                # No sudo: the service runs with NoNewPrivileges; the polkit
                # rule deploy/polkit/50-nexusentry.rules allows this restart.
                [
                    "systemctl",
                    "--no-ask-password",
                    "--no-block",
                    "restart",
                    "fingerprint-doorbell",
                    "fingerprint-doorbell-media",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError as exc:
            self.status.add(f"Dienstneustart fehlgeschlagen: {exc}", "bad")
            return
        if result.returncode:
            detail = result.stderr.strip() or str(result.returncode)
            self.status.add(f"Dienstneustart fehlgeschlagen: {detail}", "bad")

    def mqtt_message(self, topic: str, payload: str) -> None:
        root = self.settings.mqttRootTopic
        if topic == f"{root}/ignoreTouchRing":
            FingerprintManager.setIgnoreTouchRing(
                payload.strip().lower() in {"1", "true", "yes", "on"}
            )
        elif topic == f"{root}/doorOpener":
            if payload.strip().lower() in {"1", "true", "yes", "on"}:
                self.open_door("mqtt")
        elif topic == f"{root}/relay/command":
            if self.settings.relayAction == "mqtt" and payload.strip().lower() in {"1", "true", "on", "pulse"}:
                self._clear_command_topic(topic)
                threading.Thread(target=self._pulse_door_opener, args=("MQTT-Relais",), daemon=True).start()
        elif topic == f"{root}/settings/get":
            self.publish_settings_state()
        elif topic == f"{root}/settings/set":
            if not payload.strip():
                return
            try:
                command = json.loads(payload)
            except json.JSONDecodeError:
                self._settings_result(root, "error", message="Ungültiges JSON.")
                self._clear_command_topic(topic)
                return
            if not isinstance(command, dict) or not command:
                return
            request_id = ""
            patch = command
            if isinstance(command, dict) and "values" in command:
                request_id = str(command.get("requestId", ""))
                patch = command.get("values")
            elif isinstance(command, dict) and "requestId" in command:
                request_id = str(command.pop("requestId", ""))
                patch = command
            self._apply_settings_patch(patch, request_id)
            self._clear_command_topic(topic)
        elif topic == f"{root}/call/test":
            if payload.strip().lower() not in {
                "", "0", "false", "off", "no", "nan", "null", "{}"
            }:
                self._clear_command_topic(topic)
                def run_test_call():
                    try:
                        self.call.ring("mqtt-test")
                    except ValueError as exc:
                        self.status.add(f"MQTT-Testanruf übersprungen: {exc}", "warn")
                threading.Thread(target=run_test_call, daemon=True).start()
        elif topic == f"{root}/call/command":
            if not payload.strip():
                return
            self._clear_command_topic(topic)
            try:
                command = json.loads(payload)
            except json.JSONDecodeError:
                self.status.add("Ungültiger JSON-Call-Befehl empfangen.", "warn")
                return
            if not isinstance(command, dict) or not command:
                return
            action = str(command.get("action", ""))
            user = str(command.get("user", ""))
            call_id = str(command.get("callId", ""))
            if not call_id or not user or not self.call.accepts(call_id, user):
                self.status.add("Unberechtigter oder veralteter Call-Befehl verworfen.", "warn")
                return
            if action == "openDoor":
                if self.call.accepts(call_id, user):
                    self.open_door(f"Jarvis:{user or 'unknown'}")
                else:
                    self.status.add("Unberechtigter oder veralteter Türöffner-Befehl verworfen.", "warn")
            else:
                self.call.command(action, user, call_id)



class DoorbellHTTPHandler(server.BaseHTTPRequestHandler):
    app = None

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method: str):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query, keep_blank_values=True)
        self._jarvis_session = None
        self._bridge_session = None
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                return self.send_error(400, "Ungültige Content-Length")
            if length < 0 or length > 1024 * 1024:
                return self.send_error(413, "Anfrage ist zu groß")
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            params.update(parse_qs(body, keep_blank_values=True))

        self._auth_session = self.app.auth.session_from_cookie(
            self.headers.get("Cookie", "")
        )

        try:
            identity = getattr(self.app, "jarvis_identity", None)
            if identity and not self.headers.get(BRIDGE_HEADER) and identity.handle(self, method, path, params):
                return
            player_request = False
            try:
                grant = self.headers.get(BRIDGE_HEADER, "")
                media_auth = path == "/api/auth/verify" and bool(self.headers.get("X-Nexus-Media-Auth"))
                target = self.headers.get("X-Forwarded-Uri", "") if media_auth else self.path
                player_request = media_auth and urlparse(target).path == "/webrtc.html"
                target_method = self.headers.get("X-Forwarded-Method", "") if media_auth else method
                if grant:
                    if identity is None:
                        raise PermissionError("Bridge unavailable")
                    self._bridge_session = identity.session_from_grant(grant, target_method, target)
                    self._jarvis_session = self._bridge_session
                else:
                    self._jarvis_session = identity.session_from_cookie(self.headers.get("Cookie", "")) if identity else None
            except Exception:
                if player_request:
                    logging.warning("NexusEntry-Videoplayer: Anmeldung fehlgeschlagen (401)")
                return self._json({"message": "Account unavailable or revoked. Pair this browser again at /account.html."}, status=401)
            if self._jarvis_session:
                if path == "/index.html" and method == "GET" and not (self._jarvis_session.administrator or self._jarvis_session.policy.get("nexusManage") is True):
                    if not identity.permitted(self._jarvis_session, "/video.html", "GET"):
                        return self._json({"message": "Account permission denied."}, status=403)
                    return self._redirect("/video.html")
                allowed = (identity.media_permitted(self._jarvis_session, target, target_method, self.app.call.settings.mediaStreamName)
                           if media_auth or path == "/api/frame.jpeg" else identity.permitted(self._jarvis_session, path, method))
                if not allowed:
                    if player_request:
                        logging.warning("NexusEntry-Videoplayer: Kamerazugriff abgelehnt (403)")
                    return self._json({"message": "Account permission denied."}, status=403)
                self._auth_session = self._jarvis_session
            if path == "/api/health" and method == "GET":
                return self._json({"product": "NexusEntry", "ok": True,
                                   "mqtt": self.app.mqtt.health.healthy()})
            if path == "/api/frame.jpeg" and method == "GET":
                if self._auth_session is None:
                    return self._empty(401)
                if params.get("src") != [self.app.call.settings.mediaStreamName] or set(params) - {"src"}:
                    return self._empty(403)
                frame = self.app.visitors.live_preview()
                if frame is None:
                    return self._empty(204)
                return self._bytes(frame, "image/jpeg", cache="no-store")
            if path in {"/app.css", "/app.js", "/favicon.svg"}:
                return self._serve_static(path.lstrip("/"))
            if path == "/api/amplifier" and method == "POST":
                if not self._is_direct_local():
                    return self._json({"error": "local access only"}, status=403)
                active = self._first(params, "active").strip().lower() in {
                    "1", "true", "yes", "on"
                }
                self.app.speaker.set_media_active(active, self._first(params, "sender")[:24])
                return self._json({"active": active})
            if path == "/api/auth/verify":
                authorized = self._auth_session is not None
                if media_auth and not self._jarvis_session:
                    # Legacy local admin sessions may only reach the same media allowlist.
                    from jarvis_identity import IdentitySession
                    authorized = bool(authorized and identity.media_permitted(
                        IdentitySession("", "admin", "", "", True, {}), target, target_method,
                        self.app.call.settings.mediaStreamName))
                if media_auth and target_method != "GET" and not self._bridge_session:
                    origin = urlparse(self.headers.get("Origin", ""))
                    authorized = bool(authorized and origin.scheme == "https" and origin.netloc == self.headers.get("Host")
                                      and self.app.auth.csrf_valid(self._auth_session, self.headers.get("X-CSRF-Token", "")))
                if player_request:
                    logging.warning("NexusEntry-Videoplayer: Proxy-Anmeldung HTTP %s", 204 if authorized else 401)
                return self._empty(204 if authorized else 401)
            if path == "/login.html" and method == "GET":
                if not self.app.auth.enabled:
                    return self._redirect("/index.html")
                if self._auth_session:
                    return self._redirect("/index.html")
                return self._serve_login("", self._safe_next(self._first(params, "next")))
            if path == "/login" and method == "POST":
                if not self.app.auth.enabled:
                    return self._redirect("/index.html")
                next_target = self._safe_next(self._first(params, "next"))
                session, error = self.app.auth.login(
                    self._first(params, "username"),
                    self._first(params, "password"),
                    self._remote_address(),
                )
                if session is None:
                    self.app.status.add(
                        f"Fehlgeschlagene Web-Anmeldung von {self._remote_address()}.",
                        "warn",
                    )
                    return self._serve_login(error, next_target, status=401)
                self.app.status.add(
                    f"Web-Anmeldung als {session.username}.",
                    "ok",
                )
                return self._redirect(
                    next_target,
                    headers={"Set-Cookie": self.app.auth.session_cookie(session)},
                )

            if (self.app.auth.enabled or (identity and identity.enabled)) and self._auth_session is None:
                return self._unauthorized(path)
            if method == "POST" and (self.app.auth.enabled or self._jarvis_session):
                csrf = self.headers.get("X-CSRF-Token", "") or self._first(
                    params, "_csrf"
                )
                if not self.app.auth.csrf_valid(self._auth_session, csrf):
                    return self._json(
                        {"ok": False, "message": "Ungültiges CSRF-Token."},
                        status=403,
                    )
            if path == "/logout" and method == "POST":
                if self._jarvis_session:
                    return self._redirect("/account.html", headers={"Set-Cookie": self.app.jarvis_identity.expired_cookie()})
                self.app.auth.logout(self._auth_session)
                return self._redirect(
                    "/login.html",
                    headers={"Set-Cookie": self.app.auth.expired_cookie()},
                )
            if path == "/console.html":
                if not self.app.auth.console_enabled:
                    return self.send_error(403, "Diagnosekonsole ist nicht aktiviert")
                return self._serve_page("console.html")
            if path == "/api/console/commands" and method == "GET":
                if not self.app.auth.console_enabled:
                    return self._json({"message": "Diagnosekonsole ist nicht aktiviert."}, status=403)
                return self._json({"commands": self.app.console.command_list()})
            if path == "/api/console" and method == "POST":
                if not self.app.auth.console_enabled:
                    return self._json({"message": "Diagnosekonsole ist nicht aktiviert."}, status=403)
                try:
                    result = self.app.console.execute(self._first(params, "command"))
                except ValueError as exc:
                    return self._json({"message": str(exc)}, status=400)
                return self._json(result)

            if path == "/":
                return self._redirect("/video.html" if self._jarvis_session else "/index.html")
            if path in {"/index.html", "/settings.html", "/video.html", "/visitors.html"}:
                return self._serve_page(path.lstrip("/"))
            if path in {"/app.css", "/app.js", "/favicon.svg"}:
                return self._serve_static(path.lstrip("/"))
            if path == "/events":
                return self._serve_events()
            if path == "/api/test-call" and method == "POST":
                if self._auth_session is None:
                    return self._unauthorized(path)
                try:
                    self.app.call.ring("test")
                except ValueError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=409)
                return self._json({"ok": True, "message": "Testanruf vom Raspberry Pi gestartet."}, status=201)
            if path == "/api/hardware-test" and method == "POST":
                if self._jarvis_session and self._first(params, "device").strip().lower() == "relay" and not identity.permitted(self._jarvis_session, "/open", "POST"):
                    return self._json({"message": "Door permission required for relay test."}, status=403)
                try:
                    result = self.app.controller.run_hardware_test(
                        self._first(params, "device")
                    )
                except ValueError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=400)
                return self._json(result)
            if path == "/api/microphone-test/start" and method == "POST":
                try:
                    return self._json(
                        self.app.controller.start_microphone_test(),
                        status=201,
                    )
                except RuntimeError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=409)
            if path == "/api/microphone-test/status" and method == "GET":
                try:
                    return self._json(
                        self.app.controller.microphone_test_status(
                            self._first(params, "id")
                        )
                    )
                except ValueError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=404)
            if path == "/api/microphone-test/stop" and method == "POST":
                try:
                    return self._json(
                        self.app.controller.stop_microphone_test(
                            self._first(params, "sessionId")
                        )
                    )
                except ValueError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=404)
                except RuntimeError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=500)
            if path == "/api/microphone-test/play" and method == "POST":
                try:
                    return self._json(
                        self.app.controller.play_microphone_test(
                            self._first(params, "sessionId")
                        )
                    )
                except ValueError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=404)
                except RuntimeError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=409)
            if path == "/api/microphone-test/cleanup" and method == "POST":
                cleaned = self.app.controller.cleanup_microphone_test(
                    self._first(params, "sessionId")
                )
                return self._json({"ok": True, "cleaned": cleaned})
            if path == "/api/microphone-test/audio" and method == "GET":
                try:
                    recording = self.app.controller.microphone_test_audio(
                        self._first(params, "id")
                    )
                except ValueError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=404)
                except RuntimeError as exc:
                    return self._json({"ok": False, "message": str(exc)}, status=409)
                return self._serve_audio(recording)
            if path == "/stream.mjpg":
                return self._serve_stream()
            if path == "/api/live-ir":
                session = self._jarvis_session
                if not session or not (session.administrator or session.policy.get("nexusManage") is True):
                    return self._json({"message": "NexusEntry-Verwaltungsrecht erforderlich."}, status=403)
                if method == "GET":
                    return self._json(self.app.ir_leds.live_status())
                enabled = self._first(params, "enabled")
                if enabled not in {"true", "false"}:
                    return self._json({"message": "Ungültiger IR-Schaltwert."}, status=400)
                try:
                    active = self.app.call.set_live_ir(enabled == "true")
                except RuntimeError as error:
                    return self._json({"message": str(error)}, status=409)
                return self._json({"available": True, "enabled": active})
            if path == "/api/status":
                return self._json(
                    {
                        "product": "NexusEntry",
                        "version": VERSION,
                        "scannerConnected": FingerprintManager.connected,
                        "cameraActive": self.app.camera.active,
                        "call": self.app.call.snapshot(),
                    }
                )
            if path == "/api/diagnostics":
                return self._json(self.app.diagnostics())
            if path == "/api/call-preview" and method == "GET":
                call_id = self._first(params, "callId")
                active = self.app.call.accepts(call_id)
                frame = self.app.visitors.frame_for_call(call_id, refresh=active)
                if frame is None:
                    return self._empty(204 if active else 404)
                return self._bytes(frame, "image/jpeg", cache="no-store")
            if path == "/api/visitors":
                return self._json(
                    {
                        "events": self.app.visitors.list_events(),
                        "persons": self.app.visitors.list_persons(),
                    }
                )
            if path.startswith("/visitor-image/") and path.endswith(".jpg"):
                event_text = path.rsplit("/", 1)[-1][:-4]
                try:
                    image_path = self.app.visitors.image_for_event(int(event_text))
                except ValueError:
                    image_path = None
                if image_path is None:
                    return self.send_error(404)
                return self._bytes(
                    image_path.read_bytes(),
                    "image/jpeg",
                    cache="private, max-age=300",
                )
            if method == "POST" and path in {"/enroll", "/editFingerprints", "/settings", "/open", "/call", "/visitors/assign", "/visitors/delete", "/persons/delete", "/restart", "/reboot"}:
                return self._handle_action(path, params)
            self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            logging.exception("HTTP request failed")
            self.app.status.add(f"Web-Anfrage fehlgeschlagen: {exc}", "bad")
            self.send_error(500)

    def _is_direct_local(self) -> bool:
        return (
            self.client_address[0] in {"127.0.0.1", "::1"}
            and not self.headers.get("X-Forwarded-For")
            and not self.headers.get("Forwarded")
        )

    def _remote_address(self) -> str:
        address = self.client_address[0]
        if address not in {"127.0.0.1", "::1"}:
            return address
        forwarded = self.headers.get("X-Forwarded-For", "")
        candidate = forwarded.split(",", 1)[0].strip()
        if candidate and len(candidate) <= 64:
            return candidate
        return address

    @staticmethod
    def _safe_next(value: str) -> str:
        value = str(value or "").strip()
        if not value.startswith("/") or value.startswith("//"):
            return "/index.html"
        parsed = urlparse(value)
        if parsed.scheme or parsed.netloc or parsed.path in {"/login", "/login.html", "/logout"}:
            return "/index.html"
        return value

    def _unauthorized(self, path: str):
        if path.startswith("/api/"):
            return self._json({"ok": False, "message": "Anmeldung erforderlich."}, status=401)
        if path in {"/events", "/stream.mjpg"} or path.startswith("/visitor-image/"):
            return self._empty(401)
        next_target = quote(self.path, safe="/?=&%#")
        identity = getattr(self.app, "jarvis_identity", None)
        return self._redirect("/account.html" if identity and identity.enabled and not self.app.auth.enabled
                              else f"/login.html?next={next_target}")

    def _serve_login(self, error: str, next_target: str, status: int = 200):
        template = (BASE_DIR / "login.html").read_text(encoding="utf-8")
        values = {
            "HOSTNAME": HOSTNAME,
            "VERSIONINFO": VERSION,
            "LOGIN_ERROR": escape(error),
            "LOGIN_ERROR_CLASS": "is-visible" if error else "",
            "LOGIN_NEXT": escape(next_target, quote=True),
        }
        for key, value in values.items():
            template = template.replace(f"%{key}%", value)
        self._bytes(
            template.encode("utf-8"),
            "text/html; charset=utf-8",
            status=status,
            cache="no-store",
        )

    @staticmethod
    def _first(params, key, default=""):
        return params.get(key, [default])[0]

    @classmethod
    def _choice(cls, params, key, allowed, default):
        value = cls._first(params, key, default).strip().lower()
        return value if value in allowed else default

    def _handle_action(self, path: str, params: dict):
        if path == "/visitors/assign":
            try:
                person_text = self._first(params, "person_id").strip()
                self.app.visitors.assign_event(
                    int(self._first(params, "event_id")),
                    int(person_text) if person_text else None,
                    self._first(params, "name"),
                )
            except (TypeError, ValueError) as exc:
                self.app.status.add(f"Zuordnung fehlgeschlagen: {exc}", "bad")
            return self._redirect("/visitors.html")

        if path == "/visitors/delete":
            try:
                deleted = self.app.visitors.delete_event(
                    int(self._first(params, "event_id"))
                )
                if deleted:
                    self.app.status.add("Besucheraufnahme gelöscht.", "ok")
            except (TypeError, ValueError):
                self.app.status.add("Ungültige Besucheraufnahme.", "bad")
            return self._redirect("/visitors.html")

        if path == "/persons/delete":
            try:
                deleted = self.app.visitors.delete_person(
                    int(self._first(params, "person_id"))
                )
                if deleted:
                    self.app.status.add(
                        "Person und zugehörige Gesichtsvektoren gelöscht.",
                        "ok",
                    )
            except (TypeError, ValueError):
                self.app.status.add("Ungültige Person.", "bad")
            return self._redirect("/visitors.html")

        if path == "/restart":
            self.app.status.add("NexusEntry-Software wird neu gestartet.", "warn")
            self._redirect("/settings.html?restart=1#system")
            threading.Thread(
                target=self.app.controller._restart_service,
                daemon=True,
            ).start()
            return

        if path == "/reboot":
            self.app.status.add("Raspberry Pi wird neu gestartet.", "warn")
            self._redirect("/settings.html?reboot=1")
            threading.Thread(target=self._reboot, daemon=True).start()
            return

        if path == "/enroll":
            accepted = self.app.controller.start_enrollment(
                unquote(self._first(params, "newFingerprintName")),
            )
            state = "started" if accepted else "busy"
            return self._redirect(f"/index.html?enrollment={state}")

        if path == "/editFingerprints":
            slot = self._first(params, "selectedFingerprint")
            if "btnDelete" in params:
                FingerprintManager.deleteFinger(slot)
            elif "btnRename" in params:
                FingerprintManager.renameFinger(
                    slot,
                    unquote(self._first(params, "renameNewName")),
                )
            self.app.events.send(
                "fingerlist",
                {"html": FingerprintManager.getFingerListAsHtmlOptionList()},
            )
            return self._redirect("/index.html")

        if path == "/settings":
            current = SettingsManager.getAppSettings()
            updated = replace(
                current,
                mqttServer=self._first(params, "mqtt_server").strip(),
                mqttUsername=self._first(params, "mqtt_username").strip(),
                mqttPassword=(
                    current.mqttPassword
                    if self._first(params, "mqtt_password") == "********"
                    else self._first(params, "mqtt_password")
                ),
                mqttRootTopic=self._first(params, "mqtt_rootTopic").strip(),
                jarvisUsers=self._first(params, "jarvis_users").strip(),
                notifyType=self._choice(params, "notify_type", {"off", "ntfy", "webhook"}, current.notifyType),
                notifyUrl=(
                    self._first(params, "notify_url").strip()
                    if valid_notify_url(self._first(params, "notify_url").strip())
                    else ""
                ),
                notifyToken=(
                    current.notifyToken
                    if self._first(params, "notify_token") == "********"
                    else self._first(params, "notify_token").strip()
                ),
                notifySnapshot=(self._first(params, "notify_snapshot") == "on"),
                publicBaseUrl=self._first(params, "public_base_url").strip().rstrip("/"),
                mediaBaseUrl=self._first(params, "media_base_url").strip().rstrip("/"),
                mediaStreamName=self._first(params, "media_stream_name", "doorbell").strip() or "doorbell",
                callTimeoutSeconds=SettingsManager._as_int(
                    self._first(params, "call_timeout"),
                    current.callTimeoutSeconds,
                    10,
                    180,
                ),
                ringCooldownSeconds=SettingsManager._as_int(
                    self._first(params, 'ring_cooldown'), current.ringCooldownSeconds, 0, 300),
                cameraIdleSeconds=SettingsManager._as_int(
                    self._first(params, "camera_idle"),
                    current.cameraIdleSeconds,
                    0,
                    300,
                ),
                cameraStandbyEnabled=(
                    self._first(params, "camera_standby_enabled") == "on"
                ),
                cameraAutoNight=(
                    self._first(params, "camera_auto_night") == "on"
                ),
                cameraNightLuxThreshold=SettingsManager._as_float(
                    self._first(params, "camera_night_lux"),
                    current.cameraNightLuxThreshold,
                    0,
                    10000,
                ),
                irLedEnablePin=SettingsManager._as_optional_pin(
                    self._first(params, "ir_led_enable_pin")
                ),
                irLedAuto=(self._first(params, "ir_led_auto") == "on"),
                irLedManualEnabled=(
                    self._first(params, "ir_led_manual_enabled") == "on"
                ),
                speakerEnablePin=SettingsManager._as_optional_pin(
                    self._first(params, "speaker_enable_pin")
                ),
                speakerEnableActiveHigh=(
                    self._first(params, "speaker_active_high") == "on"
                ),
                audioCaptureDevice=self._first(params, "audio_capture_device", current.audioCaptureDevice).strip() or current.audioCaptureDevice,
                audioCaptureChannel=SettingsManager._as_int(
                    self._first(params, "audio_capture_channel"),
                    current.audioCaptureChannel,
                    1,
                    2,
                ),
                microphoneGainPercent=SettingsManager._as_int(
                    self._first(params, "microphone_gain"),
                    current.microphoneGainPercent,
                    0,
                    4000,
                ),
                microphoneHighPassEnabled=(
                    self._first(params, "microphone_high_pass_enabled") == "on"
                ),
                microphoneHighPassCutoffHz=SettingsManager._as_int(
                    self._first(params, "microphone_high_pass_cutoff_hz"),
                    current.microphoneHighPassCutoffHz,
                    20, 500,
                ),
                audioPlaybackDevice=self._first(params, "audio_playback_device", current.audioPlaybackDevice).strip() or current.audioPlaybackDevice,
                speakerPlaybackChannel=SettingsManager._as_int(
                    self._first(params, "speaker_playback_channel"),
                    current.speakerPlaybackChannel,
                    1,
                    2,
                ),
                speakerVolumePercent=SettingsManager._as_int(
                    self._first(params, "speaker_volume"),
                    current.speakerVolumePercent,
                    0,
                    100,
                ),
                ringtoneVolumePercent=SettingsManager._as_int(
                    self._first(params, "ringtone_volume"),
                    current.ringtoneVolumePercent,
                    0,
                    100,
                ),
                ringtoneRepeatEnabled=(self._first(params, "ringtone_repeat") == "on"),
                relayAction=self._choice(params, "relay_action", {"door", "bell", "mqtt", "disabled"}, current.relayAction),
                relayPulseSeconds=SettingsManager._as_float(self._first(params, "relay_pulse_seconds"), current.relayPulseSeconds, 0.1, 10),
                bellPin=SettingsManager._as_int(self._first(params, "bell_pin"), current.bellPin, 0, 27),
                bellActiveLow=(self._first(params, "bell_active_low") == "on"),
                auxInput1Pin=SettingsManager._as_optional_pin(
                    self._first(params, "aux_input_1_pin")
                ),
                auxInput2Pin=SettingsManager._as_optional_pin(
                    self._first(params, "aux_input_2_pin")
                ),
                unknownFingerprintCallsEnabled=(self._first(params, "unknown_fingerprint_calls") == "on"),
                faceRecognitionEnabled=(self._first(params, "face_recognition_enabled") == "on"),
                faceRecognitionThreshold=SettingsManager._as_float(
                    self._first(params, "face_recognition_threshold"),
                    current.faceRecognitionThreshold,
                    0.30,
                    0.80,
                ),
                visitorUnknownRetentionDays=SettingsManager._as_int(
                    self._first(params, "visitor_unknown_retention"),
                    current.visitorUnknownRetentionDays,
                    1,
                    90,
                ),
                visitorKnownRetentionDays=SettingsManager._as_int(
                    self._first(params, "visitor_known_retention"),
                    current.visitorKnownRetentionDays,
                    1,
                    365,
                ),
                fingerprintLedReadyColor=self._choice(params, "fingerprint_led_ready_color", {"red", "blue", "purple", "green", "yellow", "cyan", "white"}, current.fingerprintLedReadyColor),
                fingerprintLedReadyPattern=self._choice(params, "fingerprint_led_ready_pattern", {"on", "off", "breathing", "flashing", "gradual_on", "gradual_off"}, current.fingerprintLedReadyPattern),
                fingerprintLedReadySpeed=SettingsManager._as_int(self._first(params, "fingerprint_led_ready_speed"), current.fingerprintLedReadySpeed, 0, 255),
                fingerprintLedScanColor=self._choice(params, "fingerprint_led_scan_color", {"red", "blue", "purple", "green", "yellow", "cyan", "white"}, current.fingerprintLedScanColor),
                fingerprintLedScanPattern=self._choice(params, "fingerprint_led_scan_pattern", {"on", "off", "breathing", "flashing", "gradual_on", "gradual_off"}, current.fingerprintLedScanPattern),
                fingerprintLedScanSpeed=SettingsManager._as_int(self._first(params, "fingerprint_led_scan_speed"), current.fingerprintLedScanSpeed, 0, 255),
                fingerprintLedSuccessColor=self._choice(params, "fingerprint_led_success_color", {"red", "blue", "purple", "green", "yellow", "cyan", "white"}, current.fingerprintLedSuccessColor),
                fingerprintLedSuccessPattern=self._choice(params, "fingerprint_led_success_pattern", {"on", "off", "breathing", "flashing", "gradual_on", "gradual_off"}, current.fingerprintLedSuccessPattern),
                fingerprintLedErrorColor=self._choice(params, "fingerprint_led_error_color", {"red", "blue", "purple", "green", "yellow", "cyan", "white"}, current.fingerprintLedErrorColor),
                fingerprintLedErrorPattern=self._choice(params, "fingerprint_led_error_pattern", {"on", "off", "breathing", "flashing", "gradual_on", "gradual_off"}, current.fingerprintLedErrorPattern),
            )
            SettingsManager.saveAppSettings(updated)
            self.app.controller.settings.jarvisUsers = updated.jarvisUsers
            for name in NOTIFY_SETTING_NAMES:
                setattr(self.app.controller.settings, name, getattr(updated, name))
            self.app.call.configure_recipients(updated.jarvisUsers)
            self.app.call.configure_ring_cooldown(updated.ringCooldownSeconds)
            self.app.controller.publish_settings_state(updated)
            self.app.speaker.apply_volume(updated.speakerVolumePercent)
            self.app.speaker.settings.ringtoneVolumePercent = updated.ringtoneVolumePercent
            self.app.speaker.settings.ringtoneRepeatEnabled = updated.ringtoneRepeatEnabled
            self.app.controller.settings.relayAction = updated.relayAction
            self.app.controller.settings.relayPulseSeconds = updated.relayPulseSeconds
            self.app.ir_leds.apply_mode(
                updated.irLedAuto and updated.cameraAutoNight,
                updated.irLedManualEnabled,
            )
            self.app.controller.apply_fingerprint_led_settings(updated)
            self.app.status.add(
                "Einstellungen gespeichert. Rufempfänger sind sofort aktiv; Neustart aktiviert Hardware- und MQTT-Änderungen.",
                "ok",
            )
            return self._redirect("/settings.html?saved=1")

        if path == "/open":
            self.app.controller.open_door("web")
            return self._redirect("/video.html")

        if path == "/call":
            if self._jarvis_session and self._first(params, "action") == "openDoor":
                return self._json({"message": "Use the separately authorized /open route."}, status=403)
            self.app.call.command(
                self._first(params, "action"),
                self._jarvis_session.username if self._jarvis_session else self._first(params, "user", "web"),
            )
            return self._redirect("/video.html")

    def _reboot(self):
        time.sleep(1)
        try:
            result = subprocess.run(
                ["systemctl", "--no-ask-password", "reboot"],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError as exc:
            self.app.status.add(f"Neustart fehlgeschlagen: {exc}", "bad")
            return
        if result.returncode:
            detail = result.stderr.strip() or str(result.returncode)
            self.app.status.add(f"Neustart fehlgeschlagen: {detail}", "bad")

    def _serve_page(self, filename: str):
        template = (BASE_DIR / filename).read_text(encoding="utf-8")
        settings = SettingsManager.getAppSettings()
        values = {
            "HOSTNAME": HOSTNAME,
            "VERSIONINFO": VERSION,
            "FINGERLIST": FingerprintManager.getFingerListAsHtmlOptionList(),
            "STATUS_MESSAGE": escape(self.app.status.latest()["message"]),
            "MQTT_SERVER": escape(settings.mqttServer, quote=True),
            "MQTT_USERNAME": escape(settings.mqttUsername, quote=True),
            "MQTT_PASSWORD": "********",
            "MQTT_ROOTTOPIC": escape(settings.mqttRootTopic, quote=True),
            "JARVIS_USERS": escape(settings.jarvisUsers, quote=True),
            "NOTIFY_TYPE": escape(settings.notifyType, quote=True),
            "NOTIFY_URL": escape(settings.notifyUrl, quote=True),
            "NOTIFY_TOKEN": "********" if settings.notifyToken else "",
            "NOTIFY_SNAPSHOT": "checked" if settings.notifySnapshot else "",
            "PUBLIC_BASE_URL": escape(settings.publicBaseUrl, quote=True),
            "MEDIA_BASE_URL": escape(settings.mediaBaseUrl, quote=True),
            "MEDIA_STREAM_NAME": escape(settings.mediaStreamName, quote=True),
            "AUDIO_CAPTURE_DEVICE": escape(settings.audioCaptureDevice, quote=True),
            "AUDIO_CAPTURE_CHANNEL": str(settings.audioCaptureChannel),
            "MICROPHONE_GAIN": str(settings.microphoneGainPercent),
            "MICROPHONE_HIGH_PASS_ENABLED": ("checked" if settings.microphoneHighPassEnabled else ""),
            "MICROPHONE_HIGH_PASS_CUTOFF_HZ": str(settings.microphoneHighPassCutoffHz),
            "AUDIO_PLAYBACK_DEVICE": escape(settings.audioPlaybackDevice, quote=True),
            "SPEAKER_PLAYBACK_CHANNEL": str(settings.speakerPlaybackChannel),
            "SPEAKER_VOLUME": str(settings.speakerVolumePercent),
            "RINGTONE_VOLUME": str(settings.ringtoneVolumePercent),
            "RINGTONE_REPEAT_CHECKED": "checked" if settings.ringtoneRepeatEnabled else "",
            "RELAY_ACTION": escape(settings.relayAction, quote=True),
            "RELAY_PULSE_SECONDS": str(settings.relayPulseSeconds),
            "BELL_PIN": str(settings.bellPin),
            "BELL_ACTIVE_LOW": ("checked" if settings.bellActiveLow else ""),
            "AUX_INPUT_1_PIN": (
                "" if settings.auxInput1Pin is None else str(settings.auxInput1Pin)
            ),
            "AUX_INPUT_2_PIN": (
                "" if settings.auxInput2Pin is None else str(settings.auxInput2Pin)
            ),
            "UNKNOWN_FINGERPRINT_CALLS": ("checked" if settings.unknownFingerprintCallsEnabled else ""),
            "FACE_RECOGNITION_ENABLED": ("checked" if settings.faceRecognitionEnabled else ""),
            "FACE_RECOGNITION_THRESHOLD": str(settings.faceRecognitionThreshold),
            "VISITOR_UNKNOWN_RETENTION": str(settings.visitorUnknownRetentionDays),
            "VISITOR_KNOWN_RETENTION": str(settings.visitorKnownRetentionDays),
            "VISITOR_COUNT": str(self.app.visitors.count_events()),
            "PERSON_COUNT": str(len(self.app.visitors.list_persons())),
            "FACE_STATE": ("Aktiv" if settings.faceRecognitionEnabled else "Aus"),
            "VISITOR_CARDS": self.app.visitors.render_event_cards(),
            "PERSON_CARDS": self.app.visitors.render_person_cards(),
            "FINGERPRINT_LED_READY_COLOR": escape(settings.fingerprintLedReadyColor, quote=True),
            "FINGERPRINT_LED_READY_PATTERN": escape(settings.fingerprintLedReadyPattern, quote=True),
            "FINGERPRINT_LED_READY_SPEED": str(settings.fingerprintLedReadySpeed),
            "FINGERPRINT_LED_SCAN_COLOR": escape(settings.fingerprintLedScanColor, quote=True),
            "FINGERPRINT_LED_SCAN_PATTERN": escape(settings.fingerprintLedScanPattern, quote=True),
            "FINGERPRINT_LED_SCAN_SPEED": str(settings.fingerprintLedScanSpeed),
            "FINGERPRINT_LED_SUCCESS_COLOR": escape(settings.fingerprintLedSuccessColor, quote=True),
            "FINGERPRINT_LED_SUCCESS_PATTERN": escape(settings.fingerprintLedSuccessPattern, quote=True),
            "FINGERPRINT_LED_ERROR_COLOR": escape(settings.fingerprintLedErrorColor, quote=True),
            "FINGERPRINT_LED_ERROR_PATTERN": escape(settings.fingerprintLedErrorPattern, quote=True),
            "WEBRTC_VIEW_URL": escape(self.app.call._webrtc_url(microphone=False), quote=True),
            "WEBRTC_CALL_URL": escape(self.app.call._webrtc_url(microphone=True), quote=True),
            "WEBRTC_TALK_URL": escape(self.app.call._talk_url(), quote=True),
            "CALL_TIMEOUT": str(settings.callTimeoutSeconds),
            "RING_COOLDOWN": str(settings.ringCooldownSeconds),
            "CAMERA_IDLE": str(settings.cameraIdleSeconds),
            "CAMERA_STANDBY_ENABLED": ("checked" if settings.cameraStandbyEnabled else ""),
            "CAMERA_AUTO_NIGHT": ("checked" if settings.cameraAutoNight else ""),
            "CAMERA_NIGHT_LUX": str(settings.cameraNightLuxThreshold),
            "IR_LED_ENABLE_PIN": (
                "" if settings.irLedEnablePin is None else str(settings.irLedEnablePin)
            ),
            "IR_LED_AUTO": ("checked" if settings.irLedAuto else ""),
            "IR_LED_MANUAL_ENABLED": (
                "checked" if settings.irLedManualEnabled else ""
            ),
            "SPEAKER_ENABLE_PIN": (
                "" if settings.speakerEnablePin is None else str(settings.speakerEnablePin)
            ),
            "SPEAKER_ACTIVE_HIGH": (
                "checked" if settings.speakerEnableActiveHigh else ""
            ),
        }
        for key, value in values.items():
            template = template.replace(f"%{key}%", value)
        csrf_token = self._auth_session.csrf_token if self._auth_session else ""
        template = template.replace(
            "</head>",
            f'<meta name="csrf-token" content="{escape(csrf_token, quote=True)}">\n</head>',
        )
        if self.app.auth.console_enabled and filename != "console.html":
            template = template.replace(
                "</nav>",
                '<a class="tab" href="/console.html">Konsole</a></nav>',
                1,
            )
        if self._auth_session and not self._bridge_session:
            logout = (
                '<form class="web-logout" action="/logout" method="post">'
                f'<input type="hidden" name="_csrf" value="{escape(csrf_token, quote=True)}">'
                f'<span>{escape(self._auth_session.username)}</span>'
                '<button class="ghost" type="submit">Abmelden</button>'
                '</form>'
            )
            template = template.replace("</header>", logout + "</header>")
        if self._jarvis_session:
            can_manage = self._jarvis_session.administrator or self._jarvis_session.policy.get("nexusManage") is True
            if not can_manage:
                template = re.sub(r'<a\b[^>]*href="/(?:index|visitors|settings|console)\.html"[^>]*>.*?</a>', '', template, flags=re.S)
                template = re.sub(r'(<strong data-status-message>).*?(</strong>)', r'\1NexusEntry bereit\2', template, flags=re.S)
            if not JarvisIdentity.permitted(self._jarvis_session, "/open", "POST"):
                template = re.sub(r'<form\b[^>]*action="/open"[^>]*>.*?</form>', '', template, flags=re.S)
        if self._bridge_session:
            template = template.replace(self.app.call._media_base_url() + "/", BRIDGE_PREFIX + "/media/")
            template = re.sub(r'((?:href|src|action|data-src)=["\'])/(?!/|jarvis-push/nexusentry/)',
                              lambda match: match[1] + BRIDGE_PREFIX + "/", template)
            template = template.replace("</head>", '<meta name="nexus-prefix" content="' + BRIDGE_PREFIX + '">\n</head>')
        self._bytes(
            template.encode("utf-8"),
            "text/html; charset=utf-8",
            cache="no-store",
        )

    def _serve_audio(self, path: Path):
        size = path.stat().st_size
        start = 0
        end = max(0, size - 1)
        status = 200
        requested = self.headers.get("Range", "")
        if requested.startswith("bytes="):
            try:
                first, last = requested[6:].split("-", 1)
                start = int(first) if first else 0
                end = min(end, int(last)) if last else end
                if start < 0 or start > end:
                    raise ValueError
                status = 206
            except ValueError:
                self.send_error(416, "Ungültiger Byte-Bereich")
                return
        length = end - start + 1 if size else 0
        self.send_response(status)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as recording:
            recording.seek(start)
            remaining = length
            while remaining > 0:
                chunk = recording.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
    def _serve_static(self, filename: str):
        content_types = {
            ".css": "text/css",
            ".js": "text/javascript",
            ".svg": "image/svg+xml",
        }
        content_type = content_types.get(Path(filename).suffix, "application/octet-stream")
        self._bytes(
            (BASE_DIR / filename).read_bytes(),
            f"{content_type}; charset=utf-8",
            cache="public, max-age=3600",
        )

    def _serve_events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        listener = self.app.events.subscribe()
        stream_deadline = time.monotonic() + 30 if self._jarvis_session else None
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while True:
                if stream_deadline is not None and time.monotonic() >= stream_deadline:
                    break
                try:
                    event, data = listener.get(timeout=min(20, max(0.1, stream_deadline - time.monotonic())) if stream_deadline else 20)
                    if self._jarvis_session and not (self._jarvis_session.administrator or self._jarvis_session.policy.get("nexusManage") is True) and event != "call":
                        continue
                    if self._bridge_session and event == "call":
                        data = json.dumps(self._bridge_value(json.loads(data)))
                    message = f"event: {event}\ndata: {data}\n\n".encode("utf-8")
                except queue.Empty:
                    message = b": heartbeat\n\n"
                self.wfile.write(message)
                self.wfile.flush()
        finally:
            self.app.events.unsubscribe(listener)

    def _serve_stream(self):
        try:
            self.app.camera.acquire()
        except Exception:
            return self.send_error(503, "Camera unavailable")
        if not self.app.camera.active:
            self.app.camera.release()
            return self.send_error(503, "Camera unavailable")
        self.send_response(200)
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header(
            "Content-Type",
            "multipart/x-mixed-replace; boundary=FRAME",
        )
        self.end_headers()
        sequence = -1
        try:
            while True:
                sequence, frame = self.app.camera.output.wait_for_frame(sequence)
                if frame is None:
                    continue
                self.wfile.write(b"--FRAME\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode())
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
        finally:
            self.app.camera.release()



    def _json(self, value, status=200):
        if getattr(self, "_bridge_session", None):
            value = self._bridge_value(value)
        self._bytes(
            json.dumps(value, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            status=status,
            cache="no-store",
        )

    def _frame_sources(self) -> str:
        """Allowed frame origins: the configured media URL plus the mDNS name."""
        sources = ["'self'"]
        try:
            media = urlparse(str(self.app.call._media_base_url()))
            if media.scheme == "https" and media.netloc and re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", media.netloc):
                sources.append(f"https://{media.netloc}")
        except Exception:
            pass
        if MDNS_MEDIA_ORIGIN not in sources:
            sources.append(MDNS_MEDIA_ORIGIN)
        return " ".join(sources)

    def _bytes(self, content: bytes, content_type: str, status=200, cache="no-cache"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        embedded = bool(getattr(self, "_bridge_session", None))
        self.send_header("X-Frame-Options", "SAMEORIGIN" if embedded else "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(self), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; "
            "media-src 'self' blob:; connect-src 'self' https: wss:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-src " + self._frame_sources() + "; frame-ancestors " + ("'self'" if embedded else "'none'"),
        )
        self.end_headers()
        self.wfile.write(content)

    def _empty(self, status: int = 204):
        self._bytes(b"", "text/plain; charset=utf-8", status=status, cache="no-store")

    def _redirect(self, location: str, headers: dict | None = None):
        if getattr(self, "_bridge_session", None) and location.startswith("/") and not location.startswith("//"):
            location = BRIDGE_PREFIX + location
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def _bridge_value(self, value):
        if isinstance(value, dict):
            return {key: self._bridge_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._bridge_value(item) for item in value]
        if isinstance(value, str):
            for origin, prefix in ((self.app.call._media_base_url(), BRIDGE_PREFIX + "/media"),
                                   (self.app.call._base_url(), BRIDGE_PREFIX)):
                if value.startswith(origin + "/"):
                    return prefix + value[len(origin):]
            if value.startswith("/") and not value.startswith("//"):
                return BRIDGE_PREFIX + value
        return value

    def log_message(self, fmt, *args):
        logging.info("%s - %s", self.address_string(), fmt % args)


class StreamingServer(socketserver.ThreadingMixIn, server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def service_actions(self):
        self.monitor.tick()
        self.call.check_timeout()


class Application:
    def __init__(self, gpio):
        self.started_at = time.time()
        self.auth = AuthManager(BASE_DIR / "auth.json")
        self.jarvis_identity = JarvisIdentity(BASE_DIR / "jarvis_identity.json")
        self.console = DiagnosticConsole()
        gpio.setmode(gpio.BCM)
        SettingsManager.loadAppSettings()
        self.settings = SettingsManager.getAppSettings()
        self.events = EventHub()
        self.status = StatusLog(self.events)
        self.mqtt = MQTTService(self.settings, self.status)
        self.speaker = SpeakerController(gpio, self.settings, self.status)
        self.ir_leds = IRLedController(gpio, self.settings, self.status)
        self.camera = CameraManager(
            self.settings.cameraIdleSeconds,
            self.status,
        )
        self.visitors = VisitorRecognitionService(
            self.settings,
            self.status,
            self.events,
            self.mqtt,
            base_dir=BASE_DIR,
        )
        self.notifier = RingNotifier(self.settings, self.status, self.visitors.live_preview)
        self.call = CallManager(
            self.settings,
            self.mqtt,
            self.speaker,
            self.events,
            self.status,
            self.ir_leds,
            self.visitors,
            self.notifier,
        )
        self.controller = DoorbellController(
            gpio,
            self.settings,
            self.mqtt,
            self.speaker,
            self.call,
            self.status,
            self.events,
            self.visitors.fetch_frame,
        )
        self.httpd = None
        self.gpio = gpio
        # A parked ffmpeg (no microphone open) saves its 1.3-2.5 s start-up
        # when a call needs the microphone; see media_microphone.park_encoder.
        self._microphone_park_stop = threading.Event()
        self._microphone_park = threading.Thread(
            target=park_encoder,
            args=(self._microphone_park_stop, lambda message: self.status.add(message, "warn")),
            daemon=True,
            name="microphone-park",
        )

    @staticmethod
    def _port_open(port: int) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.35):
                return True
        except OSError:
            return False

    def diagnostics(self) -> dict:
        settings = SettingsManager.getAppSettings()

        def gpio_level(pin):
            if pin is None:
                return None
            try:
                return int(self.gpio.input(pin))
            except Exception:
                return None

        bell_level = gpio_level(self.controller._bell_pin)
        touch_level = gpio_level(TOUCH_RING_PIN)
        with self.speaker._state_lock:
            amplifier_active = (
                self.speaker._ringtone_active or self.speaker._media_senders
            )
        auxiliary = {}
        for name, pin in self.controller._aux_inputs.items():
            level = gpio_level(pin)
            auxiliary[name] = {
                "gpio": pin,
                "level": level,
                "active": level == self.gpio.LOW if level is not None else None,
            }

        def gpio_status(pin, label):
            if pin is None:
                return {
                    "available": False,
                    "testable": False,
                    "level": "warn",
                    "message": f"{label} ist nicht konfiguriert.",
                }
            level = gpio_level(pin)
            return {
                "available": None if level is not None else False,
                "testable": level is not None,
                "level": "warn" if level is not None else "bad",
                "message": (
                    f"{label}: BCM GPIO {pin} ist initialisiert; angeschlossene Hardware ist erst im interaktiven Test prüfbar."
                    if level is not None
                    else f"{label} an BCM GPIO {pin} konnte nicht gelesen werden."
                ),
            }

        def alsa_status(command, device, label):
            try:
                result = subprocess.run(
                    [command, "-L"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                listed = result.returncode == 0 and alsa_device_is_listed(result.stdout, device)
            except (OSError, subprocess.SubprocessError):
                listed = False
            return {
                "available": listed,
                "testable": listed,
                "level": "ok" if listed else "bad",
                "message": (
                    f"{label} gemeldet: {device}"
                    if listed
                    else f"{label} nicht von ALSA gemeldet: {device}"
                ),
            }

        camera_status = probe_camera()
        fingerprint_health = self.controller.fingerprint_health.snapshot()
        fingerprint_status = {
            "available": bool(FingerprintManager.connected),
            "testable": bool(FingerprintManager.connected),
            "level": "ok" if FingerprintManager.connected else "bad",
            "message": (
                "R503 ist verbunden und antwortet."
                if FingerprintManager.connected
                else "R503 ist nicht verbunden"
                + (f": {FingerprintManager.last_error}" if FingerprintManager.last_error else ".")
            ),
        }
        if fingerprint_health["faults"]:
            fingerprint_status["level"] = "warn"
            fingerprint_status["message"] = " ".join(
                fault["message"] for fault in fingerprint_health["faults"]
            )
        hardware = {
            "camera": camera_status,
            "microphone": alsa_status("arecord", settings.audioCaptureDevice, "Aufnahmegerät"),
            "speaker": alsa_status("aplay", settings.audioPlaybackDevice, "Wiedergabegerät"),
            "ir": gpio_status(self.ir_leds._pin, "IR-Enable"),
            "button": gpio_status(self.controller._bell_pin, "Klingeltaster"),
            "fingerprint": fingerprint_status,
            "relay": gpio_status(DOOR_OPENER_PIN, "Türöffner-Relais"),
            "input1": gpio_status(self.controller._aux_inputs.get("input1"), "Eingang 1"),
            "input2": gpio_status(self.controller._aux_inputs.get("input2"), "Eingang 2"),
        }

        return {
            "product": "NexusEntry",
            "version": VERSION,
            "hostname": socket.gethostname(),
            "uptimeSeconds": max(0, int(time.time() - self.started_at)),
            "services": {
                "application": True,
                "mediaServer": self._port_open(1984),
                "mqtt": self.mqtt.connected.is_set(),
                "mqttControl": self.mqtt._control_subscribed,
                "mqttRoundTrip": self.mqtt.health.healthy(),
            },
            "camera": {
                "active": self.camera.active,
                "standbyEnabled": settings.cameraStandbyEnabled,
                "stream": settings.mediaStreamName,
                "detected": camera_status.get("available"),
                "message": camera_status.get("message"),
            },
            "fingerprint": {
                "connected": FingerprintManager.connected,
                "lastError": FingerprintManager.last_error,
                "touchGpio": TOUCH_RING_PIN,
                "touchLevel": touch_level,
                "health": fingerprint_health,
            },
            "audio": {
                "captureDevice": settings.audioCaptureDevice,
                "captureChannel": settings.audioCaptureChannel,
                "microphoneGainPercent": settings.microphoneGainPercent,
                "playbackDevice": settings.audioPlaybackDevice,
                "playbackChannel": settings.speakerPlaybackChannel,
                "volumePercent": settings.speakerVolumePercent,
                "ringtoneVolumePercent": settings.ringtoneVolumePercent,
                "amplifierGpio": self.speaker._pin,
                "amplifierActive": bool(amplifier_active),
            },
            "bell": {
                "gpio": self.controller._bell_pin,
                "level": bell_level,
                "active": (
                    bell_level == self.controller._bell_active_level
                    if bell_level is not None
                    else None
                ),
                "armed": self.controller._bell_armed,
                "activeLow": settings.bellActiveLow,
            },
            "ir": {
                "gpio": self.ir_leds._pin,
                "enabled": self.ir_leds._enabled,
                "automatic": self.ir_leds._automatic,
            },
            "auxiliaryInputs": auxiliary,
            "hardware": hardware,
            "call": self.call.snapshot(),
            "visitors": self.visitors.diagnostics(),
            "log": self.status.snapshot(),
        }

    def start(self):
        self.controller.setup()
        self.mqtt.message_handler = self.controller.mqtt_message
        self.mqtt.connected_handler = self.controller.mqtt_connected
        self.mqtt.start()
        DoorbellHTTPHandler.app = self
        self.httpd = StreamingServer(("127.0.0.1", HTTP_PORT), DoorbellHTTPHandler)
        from connection_health import ServiceMonitor
        self.httpd.monitor = ServiceMonitor(self.mqtt, self.status)
        self.httpd.call = self.call
        self.controller.fingerprint_health.start()
        self._microphone_park.start()
        self.status.add(f"Weboberfläche läuft auf Port {HTTP_PORT}.", "ok")
        self.httpd.serve_forever(poll_interval=0.5)

    def stop(self):
        self._microphone_park_stop.set()
        self.controller.fingerprint_health.stop()
        self.controller.cleanup_microphone_test()
        self.call.end("shutdown")
        self.visitors.stop()
        self.speaker.mute()
        self.ir_leds.close()
        self.camera.close()
        self.mqtt.stop()
        FingerprintManager.close()
        try:
            self.gpio.cleanup()
        except Exception:
            pass


def main():
    import RPi.GPIO as GPIO

    application = Application(GPIO)

    def request_shutdown(_signum, _frame):
        if application.httpd:
            threading.Thread(
                target=application.httpd.shutdown,
                daemon=True,
            ).start()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)
    try:
        application.start()
    finally:
        application.stop()


if __name__ == "__main__":
    main()
