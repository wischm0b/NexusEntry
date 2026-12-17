"""Observation only: no resets, reconnects, LED changes or door actions."""
import threading
import time
import uuid


class FingerprintHealth:
    def __init__(self, sensor, operation_lock, hardware_test_active, mqtt, status):
        self.sensor = sensor
        self.operation_lock = operation_lock
        self.hardware_test_active = hardware_test_active
        self.mqtt = mqtt
        self.status = status
        self.stop_event = threading.Event()
        self.probing = threading.Event()
        self.thread = None
        self.faults = {}
        self.touch_since = None
        self.busy_since = None
        self.communication_failures = 0
        self.scan_failures = []
        self.lock = threading.RLock()

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="fingerprint-health")
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)

    def _run(self):
        while not self.stop_event.wait(5):
            try:
                self.tick()
            except Exception as exc:
                self.status.add(f"R503-Überwachung fehlgeschlagen: {exc}", "warn")

    def _fault(self, kind, message, active=True):
        with self.lock:
            if active and kind not in self.faults:
                self.faults[kind] = dict(id=uuid.uuid4().hex, kind=kind,
                                         message=message, detectedAt=int(time.time()))
                self.status.add(message, "warn")
            elif not active:
                self.faults.pop(kind, None)

    def snapshot(self):
        with self.lock:
            return {"faults": [dict(item) for item in self.faults.values()],
                    "checkedAt": int(time.time()), "automaticRecovery": False}

    def publish(self):
        self.mqtt.publish("health/fingerprint", self.snapshot(), retain=True)

    def observe_scan(self, result, detail=""):
        from FingerprintManager import ScanResult
        now = time.monotonic()
        with self.lock:
            self.scan_failures = [at for at in self.scan_failures if now - at < 60]
            if result.scanResult == ScanResult.error:
                self.scan_failures.append(now)
                if len(self.scan_failures) >= 3:
                    self._fault("scan-errors", "R503: Mindestens drei Scanfehler innerhalb einer Minute. "
                                + detail + " Bitte Sensor prüfen; Softreset ist in den Einstellungen verfügbar.")
            elif result.scanResult == ScanResult.matchFound:
                self.scan_failures.clear()
                self._fault("scan-errors", "", False)
        self.publish()

    def tick(self):
        now = time.monotonic()
        if self.hardware_test_active.is_set():
            self.touch_since = self.busy_since = None
            return
        if not self.operation_lock.acquire(blocking=False):
            self.touch_since = None
            if self.busy_since is None:
                self.busy_since = now
            self._fault("busy", "R503: Sensoroperation seit über 180 Sekunden beschäftigt. "
                        "Bitte Zustand prüfen; es wird kein automatischer Neustart ausgelöst.",
                        now - self.busy_since >= 180)
            self.publish()
            return
        try:
            self.probing.set()
            self.busy_since = None
            self._fault("busy", "", False)
            sensor = self.sensor
            if not sensor._lock.acquire(blocking=False):
                return
            try:
                if not sensor.connected:
                    raise RuntimeError("Sensor ist nicht verbunden")
                if sensor._sensor.read_sysparam() != sensor._code("OK"):
                    raise RuntimeError("Systemparameter nicht lesbar")
                touched = sensor.isRingTouched()
                image = sensor._sensor.get_image() if touched else None
                if touched and image not in (sensor._code("OK"), sensor._code("NOFINGER")):
                    raise RuntimeError(f"Bildabfrage liefert Code {image}")
                self.communication_failures = 0
                self._fault("communication", "", False)
                if touched and image == sensor._code("NOFINGER"):
                    if self.touch_since is None:
                        self.touch_since = now
                    self._fault("touch-without-image", "R503: Berührungsring seit mindestens 30 Sekunden aktiv, "
                                "aber kein Fingerbild erkannt. Mögliche Störung am Ring oder Sensor. "
                                "Bitte prüfen und bei Bedarf den manuellen Softreset testen.",
                                now - self.touch_since >= 30)
                else:
                    self.touch_since = None
                    self._fault("touch-without-image", "", False)
            except Exception as exc:
                self.touch_since = None
                self.communication_failures += 1
                self._fault("communication", "R503: Drei aufeinanderfolgende Sensorprüfungen fehlgeschlagen: "
                            + str(exc) + ". Bitte Sensor prüfen; kein automatischer Reset.",
                            self.communication_failures >= 3)
            finally:
                sensor._lock.release()
        finally:
            self.operation_lock.release()
            self.probing.clear()
        self.publish()
