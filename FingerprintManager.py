from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from html import escape
import json
import os
from pathlib import Path
import threading
import time
from typing import Callable


FINGERPRINT_LED_FLASHING = 2
FINGERPRINT_LED_BREATHING = 1
FINGERPRINT_LED_ON = 3
FINGERPRINT_LED_RED = 1
FINGERPRINT_LED_BLUE = 2
FINGERPRINT_LED_PURPLE = 3
FINGERPRINT_LED_GREEN = 4
FINGERPRINT_LED_YELLOW = 5
FINGERPRINT_LED_CYAN = 6
FINGERPRINT_LED_WHITE = 7
FINGERPRINT_LED_OFF = 4
FINGERPRINT_LED_GRADUAL_ON = 5
FINGERPRINT_LED_GRADUAL_OFF = 6


class EnrollResult(Enum):
    ok = 1
    error = 2


class ScanResult(Enum):
    noFinger = 1
    matchFound = 2
    noMatchFound = 3
    error = 4


@dataclass(frozen=True)
class FingerMatch:
    scanResult: ScanResult = ScanResult.error
    matchId: int = 0
    matchName: str = "unknown"
    matchConfidence: int = 0
    returnCode: int = 0


class FingerprintStore:
    def __init__(self, filename: str = "fingerList.json"):
        self.path = Path(filename)

    def _target(self) -> Path:
        # Deployments use a symlink into /opt/fingerprint-doorbell/shared.
        # Resolving it before os.replace keeps that symlink intact.
        return self.path.resolve(strict=False)

    def load(self) -> list[dict]:
        target = self._target()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []

        result = []
        for item in data.get("Fingerprints", []):
            try:
                finger_id = int(item["ID"])
            except (KeyError, TypeError, ValueError):
                continue
            if 1 <= finger_id <= 200:
                result.append(
                    {
                        "ID": finger_id,
                        "Name": str(item.get("Name") or f"Finger {finger_id}"),
                        "Saved": float(item.get("Saved") or time.time()),
                        "LastUsed": float(item.get("LastUsed", item.get("LastUse", 0)) or 0),
                    }
                )
        return sorted(result, key=lambda item: item["ID"])

    def save(self, entries: list[dict]) -> None:
        target = self._target()
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.tmp")
        payload = {"Fingerprints": sorted(entries, key=lambda item: int(item["ID"]))}
        with temporary.open("w", encoding="utf-8", newline="\n") as file:
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, target)


class FingerprintManager:
    FingerMatch = FingerMatch
    ignoreTouchRing = False
    lastTouchState = False
    lastIgnoreTouchRing = False
    fingerList: list[dict] = []
    last_error = ""

    _touch_pin = 24
    _lock = threading.RLock()
    _sensor = None
    _gpio = None
    _adafruit = None
    _serial = None
    _store = FingerprintStore()
    _status_callback: Callable[[str], None] | None = None
    connected = False
    _led_colors = {
        "red": FINGERPRINT_LED_RED,
        "blue": FINGERPRINT_LED_BLUE,
        "purple": FINGERPRINT_LED_PURPLE,
        "green": FINGERPRINT_LED_GREEN,
        "yellow": FINGERPRINT_LED_YELLOW,
        "cyan": FINGERPRINT_LED_CYAN,
        "white": FINGERPRINT_LED_WHITE,
    }
    _led_patterns = {
        "breathing": FINGERPRINT_LED_BREATHING,
        "flashing": FINGERPRINT_LED_FLASHING,
        "on": FINGERPRINT_LED_ON,
        "off": FINGERPRINT_LED_OFF,
        "gradual_on": FINGERPRINT_LED_GRADUAL_ON,
        "gradual_off": FINGERPRINT_LED_GRADUAL_OFF,
    }
    _led_profiles = {
        "ready": (FINGERPRINT_LED_BLUE, FINGERPRINT_LED_BREATHING, 250, 0),
        "scan": (FINGERPRINT_LED_BLUE, FINGERPRINT_LED_FLASHING, 30, 0),
        "success": (FINGERPRINT_LED_PURPLE, FINGERPRINT_LED_ON, 0, 0),
        "error": (FINGERPRINT_LED_RED, FINGERPRINT_LED_ON, 0, 0),
    }

    @classmethod
    def configure(
        cls,
        touch_pin: int = 24,
        status_callback: Callable[[str], None] | None = None,
        sensor=None,
        gpio=None,
        adafruit_module=None,
        led_profiles: dict | None = None,
    ) -> None:
        cls._touch_pin = touch_pin
        cls._status_callback = status_callback
        if sensor is not None:
            cls._sensor = sensor
        if gpio is not None:
            cls._gpio = gpio
        if adafruit_module is not None:
            cls._adafruit = adafruit_module
        if led_profiles:
            cls.configure_led_profiles(led_profiles)

    @classmethod
    def configure_led_profiles(cls, profiles: dict) -> None:
        for name in {"ready", "scan", "success", "error"}:
            profile = profiles.get(name, {})
            color = cls._led_colors.get(str(profile.get("color", "")).lower())
            pattern = cls._led_patterns.get(str(profile.get("pattern", "")).lower())
            if color is None or pattern is None:
                continue
            speed = max(0, min(255, int(profile.get("speed", 0) or 0)))
            cls._led_profiles[name] = (color, pattern, speed, 0)

    @classmethod
    def _set_led_profile(cls, name: str) -> None:
        if cls._sensor:
            cls._sensor.set_led(*cls._led_profiles[name])

    @classmethod
    def _notify(cls, message: str) -> None:
        print(f"[{time.ctime()}] {message}")
        if cls._status_callback:
            cls._status_callback(message)

    @classmethod
    def connect(cls) -> bool:
        with cls._lock:
            try:
                if cls._gpio is None:
                    import RPi.GPIO as GPIO

                    cls._gpio = GPIO
                if cls._adafruit is None:
                    import adafruit_fingerprint

                    cls._adafruit = adafruit_fingerprint
                if cls._sensor is None:
                    import serial

                    cls._serial = serial.Serial("/dev/ttyS0", baudrate=57600, timeout=1)
                    cls._sensor = cls._adafruit.Adafruit_Fingerprint(cls._serial)

                cls._gpio.setmode(cls._gpio.BCM)
                cls._gpio.setup(
                    cls._touch_pin,
                    cls._gpio.IN,
                    pull_up_down=cls._gpio.PUD_UP,
                )
                cls._set_led_profile("scan")
                cls._sensor.read_templates()
                cls._sensor.read_sysparam()
                cls.connected = True
                cls.loadFingerListFromPrefs()
                cls.setLedRingReady()
                cls._notify(
                    f"Fingerprint-Sensor bereit: {len(cls._sensor.templates)} Templates."
                )
                return True
            except Exception as exc:
                cls.connected = False
                cls.last_error = f"Verbindung zum Fingerprint-Sensor fehlgeschlagen: {exc}"
                cls._notify(cls.last_error)
                return False

    @classmethod
    def close(cls) -> None:
        with cls._lock:
            cls.connected = False
            if cls._serial is not None:
                try:
                    cls._serial.close()
                except Exception:
                    pass

    @classmethod
    def softReset(cls) -> bool:
        """Manually reboot the module and verify it; never alter stored templates."""
        with cls._lock:
            try:
                if cls._sensor is None:
                    raise RuntimeError("Sensor wurde nicht initialisiert.")
                cls.connected = False
                if cls._serial is not None:
                    cls._serial.reset_input_buffer()
                cls._sensor.soft_reset()
                time.sleep(0.3)
                verified = cls._sensor.verify_password()
                # Driver releases return either a boolean or the protocol's
                # integer OK code (0). Do not interpret that successful 0 as False.
                handshake_ok = verified if isinstance(verified, bool) else verified == cls._code("OK")
                if not handshake_ok:
                    raise RuntimeError("Sensor antwortet nach dem Reset nicht korrekt.")
                if cls._sensor.read_sysparam() != cls._code("OK"):
                    raise RuntimeError("Systemparameter nach Reset nicht lesbar.")
                if cls._sensor.read_templates() != cls._code("OK"):
                    raise RuntimeError("Template-Liste nach Reset nicht lesbar.")
                cls.lastTouchState = False
                cls.lastIgnoreTouchRing = cls.ignoreTouchRing
                cls.setLedRingReady()
                cls.connected = True
                cls.last_error = ""
                cls._notify("R503-Softreset erfolgreich; Sensor antwortet wieder. Bitte Fingererkennung testen.")
                return True
            except Exception as exc:
                cls.last_error = f"R503-Softreset fehlgeschlagen: {exc}"
                cls._notify(cls.last_error)
                return False

    @classmethod
    def _code(cls, name: str, default: int = -999) -> int:
        return int(getattr(cls._adafruit, name, default))

    @classmethod
    def _entry_for_id(cls, finger_id: int) -> dict | None:
        return next(
            (item for item in cls.fingerList if int(item["ID"]) == int(finger_id)),
            None,
        )

    @classmethod
    def loadFingerListFromPrefs(cls) -> list[dict]:
        with cls._lock:
            cls.fingerList = cls._store.load()
            if cls._sensor is None:
                return cls.fingerList

            cls._sensor.read_templates()
            sensor_ids = {int(item) for item in cls._sensor.templates}
            known_ids = {int(item["ID"]) for item in cls.fingerList}
            missing_metadata = sorted(sensor_ids - known_ids)
            if missing_metadata:
                now = time.time()
                cls.fingerList.extend(
                    {
                        "ID": finger_id,
                        "Name": f"Finger {finger_id}",
                        "Saved": now,
                        "LastUsed": 0,
                    }
                    for finger_id in missing_metadata
                )
                cls._store.save(cls.fingerList)
                cls.fingerList.sort(key=lambda item: item["ID"])

            stale_ids = sorted(known_ids - sensor_ids)
            if stale_ids:
                cls._notify(
                    "Warnung: Metadaten ohne Sensor-Template für Slot(s) "
                    + ", ".join(map(str, stale_ids))
                )
            return cls.fingerList

    @classmethod
    def updateTouchState(cls, touched: bool) -> None:
        if (
            touched != cls.lastTouchState
            or cls.ignoreTouchRing != cls.lastIgnoreTouchRing
        ):
            if touched:
                cls._set_led_profile("scan")
            else:
                cls.setLedRingReady()
        cls.lastTouchState = touched
        cls.lastIgnoreTouchRing = cls.ignoreTouchRing

    @classmethod
    def isRingTouched(cls) -> bool:
        return cls._gpio.input(cls._touch_pin) == cls._gpio.LOW

    @classmethod
    def scanFingerprint(cls) -> FingerMatch:
        if not cls.connected:
            return FingerMatch(ScanResult.error, returnCode=-1)

        with cls._lock:
            ring_touched = cls.isRingTouched()
            if not cls.ignoreTouchRing:
                if not ring_touched and not cls.lastTouchState:
                    cls.updateTouchState(False)
                    return FingerMatch(ScanResult.noFinger)
                cls.updateTouchState(ring_touched)

            last_code = 0
            for scan_pass in range(1, 6):
                image_obtained = False
                packet_errors = 0
                for image_pass in range(15):
                    last_code = cls._sensor.get_image()
                    if last_code == cls._code("OK"):
                        image_obtained = True
                        break
                    if last_code == cls._code("PACKETRECIEVEERR"):
                        packet_errors += 1
                        if packet_errors >= 3:
                            cls.last_error = "Kommunikationsfehler beim Lesen des Sensors."
                            return FingerMatch(
                                ScanResult.error, returnCode=last_code
                            )
                    elif last_code != cls._code("NOFINGER"):
                        cls.last_error = f"Bildaufnahme fehlgeschlagen (Code {last_code})."
                        return FingerMatch(ScanResult.error, returnCode=last_code)
                    if not ring_touched:
                        cls.updateTouchState(False)
                        result = (
                            ScanResult.noMatchFound
                            if cls.ignoreTouchRing and scan_pass > 1
                            else ScanResult.noFinger
                        )
                        return FingerMatch(result, returnCode=last_code)
                    time.sleep(0.05)

                if not image_obtained:
                    cls.updateTouchState(True)
                    return FingerMatch(
                        ScanResult.noMatchFound, returnCode=last_code
                    )

                last_code = cls._sensor.image_2_tz(1)
                if last_code != cls._code("OK"):
                    if last_code == cls._code("IMAGEMESS"):
                        cls.last_error = "Fingerabdruckbild ist zu unscharf."
                    else:
                        cls.last_error = (
                            f"Merkmalsextraktion fehlgeschlagen (Code {last_code})."
                        )
                    return FingerMatch(ScanResult.error, returnCode=last_code)

                cls.updateTouchState(True)
                last_code = cls._sensor.finger_search()
                if last_code == cls._code("OK"):
                    finger_id = int(cls._sensor.finger_id)
                    confidence = int(cls._sensor.confidence)
                    entry = cls._entry_for_id(finger_id)
                    name = entry["Name"] if entry else f"Finger {finger_id}"
                    cls._mark_used(finger_id)
                    cls._set_led_profile("success")
                    return FingerMatch(
                        ScanResult.matchFound,
                        matchId=finger_id,
                        matchName=name,
                        matchConfidence=confidence,
                        returnCode=last_code,
                    )
                if last_code != cls._code("NOTFOUND"):
                    cls.last_error = f"Suche fehlgeschlagen (Code {last_code})."
                    return FingerMatch(ScanResult.error, returnCode=last_code)
                if scan_pass < 5:
                    time.sleep(0.08)

            return FingerMatch(ScanResult.noMatchFound, returnCode=last_code)

    @classmethod
    def _wait_for_image(cls, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        packet_errors = 0
        while time.monotonic() < deadline:
            result = cls._sensor.get_image()
            if result == cls._code("OK"):
                return result
            if result == cls._code("PACKETRECIEVEERR"):
                packet_errors += 1
                if packet_errors >= 3:
                    return result
            elif result != cls._code("NOFINGER"):
                return result
            time.sleep(0.1)
        return cls._code("NOFINGER")

    @classmethod
    def _wait_for_removal(cls, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = cls._sensor.get_image()
            if result == cls._code("NOFINGER"):
                return True
            if result not in (cls._code("OK"), cls._code("PACKETRECIEVEERR")):
                return False
            time.sleep(0.1)
        return False

    @classmethod
    def enrollFinger(cls, index, name) -> bool:
        if not cls.connected:
            cls.last_error = "Fingerprint-Sensor ist nicht verbunden."
            cls._notify(cls.last_error)
            return False

        requested_slot = None
        if index is not None and str(index).strip():
            try:
                requested_slot = int(index)
            except (TypeError, ValueError):
                cls.last_error = "Ungültiger Speicherplatz."
                cls._notify(cls.last_error)
                return False
            if not 1 <= requested_slot <= 200:
                cls.last_error = "Der Speicherplatz muss zwischen 1 und 200 liegen."
                cls._notify(cls.last_error)
                return False

        with cls._lock:
            slot = requested_slot
            if slot is None:
                result = cls._sensor.read_templates()
                if result != cls._code("OK"):
                    cls.last_error = "Belegte Speicherplätze konnten nicht gelesen werden."
                    cls._notify(cls.last_error)
                    return False
                occupied = {int(item) for item in cls._sensor.templates}
                slot = next((candidate for candidate in range(1, 201) if candidate not in occupied), None)
                if slot is None:
                    cls.last_error = "Der Fingerabdruckspeicher ist voll."
                    cls._notify(cls.last_error)
                    return False

            display_name = str(name or f"Finger {slot}").strip()[:80] or f"Finger {slot}"
            cls.setLedRingScan()
            try:
                for buffer_id in (1, 2):
                    cls._notify(
                        "Finger auflegen."
                        if buffer_id == 1
                        else "Denselben Finger erneut auflegen."
                    )
                    result = cls._wait_for_image(60)
                    if result != cls._code("OK"):
                        cls.last_error = (
                            "Zeitüberschreitung beim Auflegen."
                            if result == cls._code("NOFINGER")
                            else f"Bildaufnahme fehlgeschlagen (Code {result})."
                        )
                        cls._notify(cls.last_error)
                        return False

                    result = cls._sensor.image_2_tz(buffer_id)
                    if result != cls._code("OK"):
                        cls.last_error = (
                            "Fingerabdruck nicht klar genug; bitte erneut versuchen."
                        )
                        cls._notify(cls.last_error)
                        return False

                    if buffer_id == 1:
                        cls._notify("Finger vollständig entfernen.")
                        if not cls._wait_for_removal(20):
                            cls.last_error = (
                                "Finger wurde nicht rechtzeitig vom Sensor entfernt."
                            )
                            cls._notify(cls.last_error)
                            return False
                        time.sleep(0.3)

                result = cls._sensor.create_model()
                if result != cls._code("OK"):
                    cls.last_error = (
                        "Die beiden Aufnahmen stimmen nicht überein."
                        if result == cls._code("ENROLLMISMATCH")
                        else f"Template-Erstellung fehlgeschlagen (Code {result})."
                    )
                    cls._notify(cls.last_error)
                    return False

                result = cls._sensor.store_model(slot)
                if result != cls._code("OK"):
                    cls.last_error = f"Speichern im Sensor fehlgeschlagen (Code {result})."
                    cls._notify(cls.last_error)
                    return False

                cls._sensor.read_templates()
                if slot not in {int(item) for item in cls._sensor.templates}:
                    cls.last_error = (
                        "Der Sensor hat das gespeicherte Template nicht bestätigt."
                    )
                    cls._notify(cls.last_error)
                    return False

                now = time.time()
                existing = cls._entry_for_id(slot)
                if existing:
                    existing.update(Name=display_name, Saved=now)
                else:
                    cls.fingerList.append(
                        {
                            "ID": slot,
                            "Name": display_name,
                            "Saved": now,
                            "LastUsed": 0,
                        }
                    )
                cls._store.save(cls.fingerList)
                cls.fingerList.sort(key=lambda item: item["ID"])
                cls.last_error = ""
                cls._notify(
                    f"Fingerabdruck '{display_name}' wurde in Slot {slot} gespeichert."
                )
                return True
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                cls.last_error = f"Metadaten konnten nicht gespeichert werden: {exc}"
                cls._notify(cls.last_error)
                return False
            finally:
                cls.lastTouchState = True
                cls.setLedRingReady()

    @classmethod
    def _mark_used(cls, finger_id: int) -> None:
        entry = cls._entry_for_id(finger_id)
        if not entry:
            return
        entry["LastUsed"] = time.time()
        try:
            cls._store.save(cls.fingerList)
        except OSError as exc:
            cls._notify(f"Letzte Verwendung konnte nicht gespeichert werden: {exc}")

    @classmethod
    def deleteFinger(cls, index) -> bool:
        try:
            slot = int(index)
        except (TypeError, ValueError):
            return False
        if not 1 <= slot <= 200 or not cls.connected:
            return False
        with cls._lock:
            result = cls._sensor.delete_model(slot)
            if result != cls._code("OK"):
                cls._notify(
                    f"Löschen von Slot {slot} fehlgeschlagen (Code {result})."
                )
                return False
            cls.fingerList = [
                item for item in cls.fingerList if int(item["ID"]) != slot
            ]
            cls._store.save(cls.fingerList)
            cls._notify(f"Fingerabdruck in Slot {slot} wurde gelöscht.")
            return True

    @classmethod
    def renameFinger(cls, index: int, newName: str) -> bool:
        try:
            slot = int(index)
        except (TypeError, ValueError):
            return False
        name = str(newName or "").strip()[:80]
        if not name:
            return False
        with cls._lock:
            entry = cls._entry_for_id(slot)
            if not entry:
                return False
            entry["Name"] = name
            cls._store.save(cls.fingerList)
            cls._notify(f"Slot {slot} wurde in '{name}' umbenannt.")
            return True

    @classmethod
    def getFingerListAsHtmlOptionList(cls) -> str:
        options = []
        ordered = sorted(
            cls.fingerList,
            key=lambda item: (str(item["Name"]).casefold(), int(item["ID"])),
        )
        for position, item in enumerate(ordered):
            selected = " selected" if position == 0 else ""
            finger_id = int(item["ID"])
            name = escape(str(item["Name"]), quote=True)
            options.append(f'<option value="{finger_id}"{selected}>{name}</option>')
        return "".join(options)

    @classmethod
    def setIgnoreTouchRing(cls, state) -> None:
        value = bool(state)
        if cls.ignoreTouchRing != value:
            cls.ignoreTouchRing = value
            cls._notify(
                "Kapazitiver Ring wird ignoriert."
                if value
                else "Kapazitiver Ring ist aktiv."
            )

    @classmethod
    def setLedRingError(cls) -> None:
        cls._set_led_profile("error")

    @classmethod
    def setLedRingScan(cls) -> None:
        cls._set_led_profile("scan")

    @classmethod
    def setLedRingWifiConfig(cls) -> None:
        if cls._sensor:
            cls._sensor.set_led(
                FINGERPRINT_LED_RED,
                FINGERPRINT_LED_BREATHING,
                250,
            )

    @classmethod
    def setLedRingReady(cls) -> None:
        if not cls._sensor:
            return
        if cls.ignoreTouchRing:
            color, _pattern, _speed, cycles = cls._led_profiles["ready"]
            cls._sensor.set_led(color, FINGERPRINT_LED_ON, 0, cycles)
        else:
            cls._set_led_profile("ready")

    @classmethod
    def deleteAll(cls) -> bool:
        if not cls.connected:
            return False
        with cls._lock:
            result = cls._sensor.empty_library()
            if result != cls._code("OK"):
                return False
            cls.fingerList = []
            cls._store.save(cls.fingerList)
            cls._notify("Alle Fingerabdrücke wurden gelöscht.")
            return True

    @classmethod
    def getPairingCode(cls) -> str:
        return ""

    @classmethod
    def setPairingCode(cls, _code: str) -> bool:
        return False
