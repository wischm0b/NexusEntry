from dataclasses import asdict, dataclass, replace
import json
from typing import Optional


@dataclass
class AppSettings:
    mqttServer: str = ""
    mqttUsername: str = ""
    mqttPassword: str = ""
    mqttRootTopic: str = "fingerprintDoorbell"
    ntpServer: str = "pool.ntp.org"
    sensorPin: str = "00000000"
    sensorPairingCode: str = ""
    sensorPairingValid: bool = False
    speakerEnablePin: Optional[int] = 1
    speakerEnableActiveHigh: bool = True
    jarvisUsers: str = ""
    notifyType: str = "off"
    notifyUrl: str = ""
    notifyToken: str = ""
    notifySnapshot: bool = False
    callTimeoutSeconds: int = 45
    ringCooldownSeconds: int = 5
    cameraIdleSeconds: int = 15
    cameraStandbyEnabled: bool = False
    cameraAutoNight: bool = True
    cameraNightLuxThreshold: float = 50.0
    irLedEnablePin: Optional[int] = 26
    irLedAuto: bool = False
    irLedManualEnabled: bool = False
    publicBaseUrl: str = ""
    mediaBaseUrl: str = ""
    mediaStreamName: str = "doorbell"
    audioCaptureDevice: str = "plughw:CARD=sndrpigooglevoi,DEV=0"
    audioCaptureChannel: int = 1
    microphoneGainPercent: int = 100
    microphoneHighPassEnabled: bool = True
    microphoneHighPassCutoffHz: int = 100
    audioPlaybackDevice: str = "default"
    speakerPlaybackChannel: int = 2
    speakerVolumePercent: int = 100
    ringtoneVolumePercent: int = 100
    ringtoneRepeatEnabled: bool = False
    relayAction: str = "disabled"
    relayPulseSeconds: float = 1.0
    bellPin: int = 23
    bellActiveLow: bool = False
    auxInput1Pin: Optional[int] = 17
    auxInput2Pin: Optional[int] = 27
    unknownFingerprintCallsEnabled: bool = False
    faceRecognitionEnabled: bool = True
    faceRecognitionThreshold: float = 0.50
    visitorUnknownRetentionDays: int = 14
    visitorKnownRetentionDays: int = 30
    fingerprintLedReadyColor: str = "blue"
    fingerprintLedReadyPattern: str = "breathing"
    fingerprintLedReadySpeed: int = 250
    fingerprintLedScanColor: str = "blue"
    fingerprintLedScanPattern: str = "flashing"
    fingerprintLedScanSpeed: int = 30
    fingerprintLedSuccessColor: str = "purple"
    fingerprintLedSuccessPattern: str = "on"
    fingerprintLedErrorColor: str = "red"
    fingerprintLedErrorPattern: str = "on"


class SettingsManager:
    appSettings = AppSettings()
    MQTT_SETTING_NAMES = tuple(AppSettings.__dataclass_fields__)
    MQTT_SECRET_NAMES = {"mqttPassword", "sensorPairingCode", "notifyToken"}

    @staticmethod
    def _read_json(filename):
        try:
            with open(filename, encoding="utf-8") as file:
                return json.load(file)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}

    @staticmethod
    def _as_bool(value):
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def _as_int(value, default, minimum=None, maximum=None):
        try:
            result = int(value)
        except (TypeError, ValueError):
            result = default
        if minimum is not None:
            result = max(minimum, result)
        if maximum is not None:
            result = min(maximum, result)
        return result

    @staticmethod
    def _as_float(value, default, minimum=None, maximum=None):
        try:
            result = float(value)
        except (TypeError, ValueError):
            result = default
        if minimum is not None:
            result = max(minimum, result)
        if maximum is not None:
            result = min(maximum, result)
        return result

    @staticmethod
    def _as_optional_pin(value):
        if value in (None, ""):
            return None
        try:
            pin = int(value)
        except (TypeError, ValueError):
            return None
        return pin if 0 <= pin <= 27 else None

    @classmethod
    def updatedAppSettings(cls, patch):
        if not isinstance(patch, dict) or not patch:
            raise ValueError("Die Einstellungs-Nachricht muss ein nicht leeres JSON-Objekt sein.")
        unknown = sorted(set(patch) - set(cls.MQTT_SETTING_NAMES))
        if unknown:
            raise ValueError("Unbekannte Einstellung(en): " + ", ".join(unknown))

        current = cls.appSettings
        updates = {}
        bool_names = {
            "sensorPairingValid",
            "speakerEnableActiveHigh",
            "cameraStandbyEnabled",
            "cameraAutoNight",
            "irLedAuto",
            "irLedManualEnabled",
            "bellActiveLow",
            "unknownFingerprintCallsEnabled",
            "faceRecognitionEnabled",
            "microphoneHighPassEnabled",
            "ringtoneRepeatEnabled",
            "notifySnapshot",
        }
        for name, value in patch.items():
            if name in cls.MQTT_SECRET_NAMES and value == "********":
                continue
            if name in bool_names:
                updates[name] = cls._as_bool(value)
            elif name in {
                "speakerEnablePin",
                "irLedEnablePin",
                "auxInput1Pin",
                "auxInput2Pin",
            }:
                updates[name] = cls._as_optional_pin(value)
            elif name == "bellPin":
                updates[name] = cls._as_int(value, current.bellPin, 0, 27)
            elif name == "callTimeoutSeconds":
                updates[name] = cls._as_int(value, current.callTimeoutSeconds, 10, 180)
            elif name == "ringCooldownSeconds":
                updates[name] = cls._as_int(value, current.ringCooldownSeconds, 0, 300)
            elif name == "notifyType":
                text = str(value or "off").strip().lower()
                if text not in {"off", "ntfy", "webhook"}:
                    raise ValueError("Ungültige Benachrichtigungsart")
                updates[name] = text
            elif name == "notifyUrl":
                text = str(value or "").strip()
                if text and not text.startswith(("http://", "https://")):
                    raise ValueError("Die Benachrichtigungsadresse muss mit http:// oder https:// beginnen.")
                updates[name] = text
            elif name == "relayAction":
                text = str(value).strip().lower()
                if text not in {"door", "bell", "mqtt", "disabled"}:
                    raise ValueError("Ungültige Relaisaktion")
                updates[name] = text
            elif name == "relayPulseSeconds":
                updates[name] = cls._as_float(value, current.relayPulseSeconds, 0.1, 10)
            elif name in {"audioCaptureChannel", "speakerPlaybackChannel"}:
                updates[name] = cls._as_int(
                    value, getattr(current, name), 1, 2
                )
            elif name == "cameraIdleSeconds":
                updates[name] = cls._as_int(value, current.cameraIdleSeconds, 0, 300)
            elif name == "microphoneGainPercent":
                updates[name] = cls._as_int(value, current.microphoneGainPercent, 0, 4000)
            elif name == "microphoneHighPassCutoffHz":
                updates[name] = cls._as_int(value, current.microphoneHighPassCutoffHz, 20, 500)
            elif name == "cameraNightLuxThreshold":
                updates[name] = cls._as_float(value, current.cameraNightLuxThreshold, 0, 10000)
            elif name in {"speakerVolumePercent", "ringtoneVolumePercent"}:
                updates[name] = cls._as_int(value, getattr(current, name), 0, 100)
            elif name == "faceRecognitionThreshold":
                updates[name] = cls._as_float(
                    value, current.faceRecognitionThreshold, 0.30, 0.80
                )
            elif name == "visitorUnknownRetentionDays":
                updates[name] = cls._as_int(
                    value, current.visitorUnknownRetentionDays, 1, 90
                )
            elif name == "visitorKnownRetentionDays":
                updates[name] = cls._as_int(
                    value, current.visitorKnownRetentionDays, 1, 365
                )
            elif name in {"fingerprintLedReadySpeed", "fingerprintLedScanSpeed"}:
                updates[name] = cls._as_int(value, getattr(current, name), 0, 255)
            elif name.endswith("Color"):
                text = str(value or "").strip().lower()
                if text not in {"red", "blue", "purple", "green", "yellow", "cyan", "white"}:
                    raise ValueError(f"Ungültige LED-Farbe für {name}: {text}")
                updates[name] = text
            elif name.endswith("Pattern"):
                text = str(value or "").strip().lower()
                if text not in {"on", "off", "breathing", "flashing", "gradual_on", "gradual_off"}:
                    raise ValueError(f"Ungültiges LED-Muster für {name}: {text}")
                updates[name] = text
            else:
                text = str(value if value is not None else "").strip()
                if name in {"publicBaseUrl", "mediaBaseUrl"}:
                    text = text.rstrip("/")
                elif name == "mqttRootTopic":
                    text = text.strip("/") or current.mqttRootTopic
                elif name == "mediaStreamName":
                    text = text or "doorbell"
                updates[name] = text
        return replace(current, **updates)

    @classmethod
    def mqttState(cls, settings=None):
        state = asdict(settings or cls.appSettings)
        for name in cls.MQTT_SECRET_NAMES:
            configured = bool(state.pop(name, ""))
            state[f"{name}Configured"] = configured
        return state

    @classmethod
    def _fixed_pin(cls, value, default):
        pin = cls._as_optional_pin(value)
        return default if pin is None else pin

    @classmethod
    def loadAppSettings(cls):
        mqtt = cls._read_json("mqttConfig.json")
        sensor = cls._read_json("config.json")
        defaults = AppSettings()

        host = str(mqtt.get("IP", "")).strip()
        port = str(mqtt.get("Port", "")).strip()
        mqtt_server = f"{host}:{port}" if host and port else host

        cls.appSettings = AppSettings(
            mqttServer=mqtt_server,
            mqttUsername=str(mqtt.get("Name", defaults.mqttUsername) or ""),
            mqttPassword=str(mqtt.get("Password", defaults.mqttPassword) or ""),
            mqttRootTopic=str(mqtt.get("Root Topic", defaults.mqttRootTopic) or defaults.mqttRootTopic),
            ntpServer=str(mqtt.get("NTP", defaults.ntpServer) or defaults.ntpServer),
            sensorPin=str(sensor.get("Pin", sensor.get("Sensor Pin", defaults.sensorPin)) or defaults.sensorPin),
            sensorPairingCode=str(sensor.get("Pairing Code", defaults.sensorPairingCode) or ""),
            sensorPairingValid=cls._as_bool(sensor.get("Pairing Valid", defaults.sensorPairingValid)),
            speakerEnablePin=cls._fixed_pin(sensor.get("Speaker Enable Pin"), defaults.speakerEnablePin),
            speakerEnableActiveHigh=cls._as_bool(sensor.get("Speaker Enable Active High", defaults.speakerEnableActiveHigh)),
            jarvisUsers=str(sensor.get("Jarvis Users", defaults.jarvisUsers) or ""),
            notifyType=str(sensor.get("Notify Type", defaults.notifyType)) if sensor.get("Notify Type", defaults.notifyType) in {"off", "ntfy", "webhook"} else defaults.notifyType,
            notifyUrl=str(sensor.get("Notify URL", defaults.notifyUrl) or "").strip(),
            notifyToken=str(sensor.get("Notify Token", defaults.notifyToken) or ""),
            notifySnapshot=cls._as_bool(sensor.get("Notify Snapshot", defaults.notifySnapshot)),
            callTimeoutSeconds=cls._as_int(sensor.get("Call Timeout Seconds"), defaults.callTimeoutSeconds, 10, 180),
            ringCooldownSeconds=cls._as_int(sensor.get("Ring Cooldown Seconds"), defaults.ringCooldownSeconds, 0, 300),
            cameraIdleSeconds=cls._as_int(sensor.get("Camera Idle Seconds"), defaults.cameraIdleSeconds, 0, 300),
            cameraStandbyEnabled=cls._as_bool(sensor.get("Camera Standby Enabled", defaults.cameraStandbyEnabled)),
            cameraAutoNight=cls._as_bool(sensor.get("Camera Auto Night", defaults.cameraAutoNight)),
            cameraNightLuxThreshold=cls._as_float(sensor.get("Camera Night Lux Threshold"), defaults.cameraNightLuxThreshold, 0, 10000),
            irLedEnablePin=cls._fixed_pin(sensor.get("IR LED Enable Pin"), defaults.irLedEnablePin),
            irLedAuto=cls._as_bool(sensor.get("IR LED Auto", defaults.irLedAuto)),
            irLedManualEnabled=cls._as_bool(sensor.get("IR LED Manual Enabled", defaults.irLedManualEnabled)),
            publicBaseUrl=str(sensor.get("Public Base URL", defaults.publicBaseUrl) or "").rstrip("/"),
            mediaBaseUrl=str(sensor.get("Media Base URL", defaults.mediaBaseUrl) or "").rstrip("/"),
            mediaStreamName=str(sensor.get("Media Stream Name", defaults.mediaStreamName) or defaults.mediaStreamName),
            audioCaptureDevice=str(sensor.get("Audio Capture Device", defaults.audioCaptureDevice) or defaults.audioCaptureDevice),
            audioCaptureChannel=cls._as_int(sensor.get("Audio Capture Channel"), defaults.audioCaptureChannel, 1, 2),
            microphoneGainPercent=cls._as_int(sensor.get("Microphone Gain Percent"), defaults.microphoneGainPercent, 0, 4000),
            microphoneHighPassEnabled=cls._as_bool(sensor.get("Microphone High Pass Enabled", defaults.microphoneHighPassEnabled)),
            microphoneHighPassCutoffHz=cls._as_int(sensor.get("Microphone High Pass Cutoff Hz"), defaults.microphoneHighPassCutoffHz, 20, 500),
            audioPlaybackDevice=str(sensor.get("Audio Playback Device", defaults.audioPlaybackDevice) or defaults.audioPlaybackDevice),
            speakerPlaybackChannel=cls._as_int(sensor.get("Speaker Playback Channel"), defaults.speakerPlaybackChannel, 1, 2),
            speakerVolumePercent=cls._as_int(sensor.get("Speaker Volume Percent"), defaults.speakerVolumePercent, 0, 100),
            ringtoneVolumePercent=cls._as_int(sensor.get("Ringtone Volume Percent"), defaults.ringtoneVolumePercent, 0, 100),
            ringtoneRepeatEnabled=cls._as_bool(sensor.get("Ringtone Repeat Enabled", defaults.ringtoneRepeatEnabled)),
            relayAction=str(sensor.get("Relay Action", defaults.relayAction)) if sensor.get("Relay Action", defaults.relayAction) in {"door", "bell", "mqtt", "disabled"} else defaults.relayAction,
            relayPulseSeconds=cls._as_float(sensor.get("Relay Pulse Seconds"), defaults.relayPulseSeconds, 0.1, 10),
            bellPin=cls._as_int(sensor.get("Bell Pin"), defaults.bellPin, 0, 27),
            bellActiveLow=cls._as_bool(sensor.get("Bell Active Low", defaults.bellActiveLow)),
            auxInput1Pin=cls._fixed_pin(sensor.get("Aux Input 1 Pin"), defaults.auxInput1Pin),
            auxInput2Pin=cls._fixed_pin(sensor.get("Aux Input 2 Pin"), defaults.auxInput2Pin),
            unknownFingerprintCallsEnabled=cls._as_bool(sensor.get("Unknown Fingerprint Calls Enabled", defaults.unknownFingerprintCallsEnabled)),
            faceRecognitionEnabled=cls._as_bool(sensor.get("Face Recognition Enabled", defaults.faceRecognitionEnabled)),
            faceRecognitionThreshold=cls._as_float(sensor.get("Face Recognition Threshold"), defaults.faceRecognitionThreshold, 0.30, 0.80),
            visitorUnknownRetentionDays=cls._as_int(sensor.get("Visitor Unknown Retention Days"), defaults.visitorUnknownRetentionDays, 1, 90),
            visitorKnownRetentionDays=cls._as_int(sensor.get("Visitor Known Retention Days"), defaults.visitorKnownRetentionDays, 1, 365),
            fingerprintLedReadyColor=str(sensor.get("Fingerprint LED Ready Color", defaults.fingerprintLedReadyColor) or defaults.fingerprintLedReadyColor),
            fingerprintLedReadyPattern=str(sensor.get("Fingerprint LED Ready Pattern", defaults.fingerprintLedReadyPattern) or defaults.fingerprintLedReadyPattern),
            fingerprintLedReadySpeed=cls._as_int(sensor.get("Fingerprint LED Ready Speed"), defaults.fingerprintLedReadySpeed, 0, 255),
            fingerprintLedScanColor=str(sensor.get("Fingerprint LED Scan Color", defaults.fingerprintLedScanColor) or defaults.fingerprintLedScanColor),
            fingerprintLedScanPattern=str(sensor.get("Fingerprint LED Scan Pattern", defaults.fingerprintLedScanPattern) or defaults.fingerprintLedScanPattern),
            fingerprintLedScanSpeed=cls._as_int(sensor.get("Fingerprint LED Scan Speed"), defaults.fingerprintLedScanSpeed, 0, 255),
            fingerprintLedSuccessColor=str(sensor.get("Fingerprint LED Success Color", defaults.fingerprintLedSuccessColor) or defaults.fingerprintLedSuccessColor),
            fingerprintLedSuccessPattern=str(sensor.get("Fingerprint LED Success Pattern", defaults.fingerprintLedSuccessPattern) or defaults.fingerprintLedSuccessPattern),
            fingerprintLedErrorColor=str(sensor.get("Fingerprint LED Error Color", defaults.fingerprintLedErrorColor) or defaults.fingerprintLedErrorColor),
            fingerprintLedErrorPattern=str(sensor.get("Fingerprint LED Error Pattern", defaults.fingerprintLedErrorPattern) or defaults.fingerprintLedErrorPattern),
        )
        return bool(mqtt or sensor)

    @classmethod
    def saveAppSettings(cls, appSettings=None):
        if appSettings is not None:
            cls.appSettings = appSettings
        settings = cls.appSettings

        host, separator, port = settings.mqttServer.rpartition(":")
        if not separator:
            host, port = settings.mqttServer, "1883"

        mqtt_dict = {
            "IP": host,
            "Port": port,
            "Name": settings.mqttUsername,
            "Password": settings.mqttPassword,
            "Root Topic": settings.mqttRootTopic,
            "NTP": settings.ntpServer,
        }
        with open("mqttConfig.json", "w", encoding="utf-8") as file:
            json.dump(mqtt_dict, file, ensure_ascii=False, indent=4)

        config_dict = {
            "Pin": settings.sensorPin,
            "Pairing Code": settings.sensorPairingCode,
            "Pairing Valid": settings.sensorPairingValid,
            "Speaker Enable Pin": settings.speakerEnablePin,
            "Speaker Enable Active High": settings.speakerEnableActiveHigh,
            "Jarvis Users": settings.jarvisUsers,
            "Notify Type": settings.notifyType,
            "Notify URL": settings.notifyUrl,
            "Notify Token": settings.notifyToken,
            "Notify Snapshot": settings.notifySnapshot,
            "Call Timeout Seconds": settings.callTimeoutSeconds,
            "Ring Cooldown Seconds": settings.ringCooldownSeconds,
            "Camera Idle Seconds": settings.cameraIdleSeconds,
            "Camera Standby Enabled": settings.cameraStandbyEnabled,
            "Camera Auto Night": settings.cameraAutoNight,
            "Camera Night Lux Threshold": settings.cameraNightLuxThreshold,
            "IR LED Enable Pin": settings.irLedEnablePin,
            "IR LED Auto": settings.irLedAuto,
            "IR LED Manual Enabled": settings.irLedManualEnabled,
            "Public Base URL": settings.publicBaseUrl,
            "Media Base URL": settings.mediaBaseUrl,
            "Media Stream Name": settings.mediaStreamName,
            "Audio Capture Device": settings.audioCaptureDevice,
            "Audio Capture Channel": settings.audioCaptureChannel,
            "Microphone Gain Percent": settings.microphoneGainPercent,
            "Microphone High Pass Enabled": settings.microphoneHighPassEnabled,
            "Microphone High Pass Cutoff Hz": settings.microphoneHighPassCutoffHz,
            "Audio Playback Device": settings.audioPlaybackDevice,
            "Speaker Playback Channel": settings.speakerPlaybackChannel,
            "Speaker Volume Percent": settings.speakerVolumePercent,
            "Ringtone Volume Percent": settings.ringtoneVolumePercent,
            "Ringtone Repeat Enabled": settings.ringtoneRepeatEnabled,
            "Relay Action": settings.relayAction,
            "Relay Pulse Seconds": settings.relayPulseSeconds,
            "Bell Pin": settings.bellPin,
            "Bell Active Low": settings.bellActiveLow,
            "Aux Input 1 Pin": settings.auxInput1Pin,
            "Aux Input 2 Pin": settings.auxInput2Pin,
            "Unknown Fingerprint Calls Enabled": settings.unknownFingerprintCallsEnabled,
            "Face Recognition Enabled": settings.faceRecognitionEnabled,
            "Face Recognition Threshold": settings.faceRecognitionThreshold,
            "Visitor Unknown Retention Days": settings.visitorUnknownRetentionDays,
            "Visitor Known Retention Days": settings.visitorKnownRetentionDays,
            "Fingerprint LED Ready Color": settings.fingerprintLedReadyColor,
            "Fingerprint LED Ready Pattern": settings.fingerprintLedReadyPattern,
            "Fingerprint LED Ready Speed": settings.fingerprintLedReadySpeed,
            "Fingerprint LED Scan Color": settings.fingerprintLedScanColor,
            "Fingerprint LED Scan Pattern": settings.fingerprintLedScanPattern,
            "Fingerprint LED Scan Speed": settings.fingerprintLedScanSpeed,
            "Fingerprint LED Success Color": settings.fingerprintLedSuccessColor,
            "Fingerprint LED Success Pattern": settings.fingerprintLedSuccessPattern,
            "Fingerprint LED Error Color": settings.fingerprintLedErrorColor,
            "Fingerprint LED Error Pattern": settings.fingerprintLedErrorPattern,
        }
        with open("config.json", "w", encoding="utf-8") as file:
            json.dump(config_dict, file, ensure_ascii=False, indent=4)
        return True

    @classmethod
    def getAppSettings(cls):
        return cls.appSettings

    @classmethod
    def saveNewAppSettings(cls, newSettings):
        return cls.saveAppSettings(newSettings)

    @classmethod
    def deleteAppSettings(cls):
        cls.appSettings = AppSettings()
        cls.saveAppSettings()
        return True
