from __future__ import annotations

from pathlib import Path
import shutil
import subprocess


COMMANDS = {
    "help": "Verfügbare Diagnosebefehle anzeigen",
    "status": "Status der NexusEntry-Dienste",
    "logs": "Letzte 100 Meldungen der Hauptanwendung",
    "media-logs": "Letzte 100 Meldungen des Medienservers",
    "camera": "Vom Betriebssystem erkannte Kameras",
    "audio": "ALSA-Aufnahme- und Wiedergabegeräte",
    "disk": "Belegung des Root-Dateisystems",
    "memory": "Arbeitsspeicherbelegung",
    "temperature": "SoC-Temperatur",
    "network": "Lokale Netzwerkschnittstellen",
    "uptime": "Laufzeit und Systemlast",
}


class DiagnosticConsole:
    def __init__(self, timeout: int = 8, output_limit: int = 64 * 1024):
        self.timeout = timeout
        self.output_limit = output_limit

    @staticmethod
    def command_list() -> list[dict]:
        return [{"command": name, "description": description} for name, description in COMMANDS.items()]

    def execute(self, command: str) -> dict:
        command = str(command or "").strip().lower()
        if command not in COMMANDS:
            raise ValueError("Unbekannter Diagnosebefehl. Mit 'help' werden alle Befehle angezeigt.")
        if command == "help":
            output = "\n".join(f"{name:<12} {description}" for name, description in COMMANDS.items())
            return self._result(command, output, 0)
        if command == "temperature":
            return self._temperature()
        if command == "audio":
            return self._multiple(
                command,
                (
                    ("Aufnahmegeräte", ["arecord", "-l"]),
                    ("Wiedergabegeräte", ["aplay", "-l"]),
                ),
            )

        commands = {
            "status": ["systemctl", "--no-pager", "--full", "status", "fingerprint-doorbell", "fingerprint-doorbell-media", "caddy"],
            "logs": ["journalctl", "-u", "fingerprint-doorbell", "-n", "100", "--no-pager", "--output=short-iso"],
            "media-logs": ["journalctl", "-u", "fingerprint-doorbell-media", "-n", "100", "--no-pager", "--output=short-iso"],
            "camera": [shutil.which("rpicam-hello") or shutil.which("libcamera-hello") or "rpicam-hello", "--list-cameras"],
            "disk": ["df", "-h", "/"],
            "memory": ["free", "-h"],
            "network": ["ip", "-brief", "address"],
            "uptime": ["uptime"],
        }
        return self._run(command, commands[command])

    def _run(self, name: str, command: list[str]) -> dict:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
            output = (result.stdout + result.stderr).strip() or "(keine Ausgabe)"
            return self._result(name, output, result.returncode)
        except subprocess.TimeoutExpired:
            return self._result(name, f"Zeitüberschreitung nach {self.timeout} Sekunden.", 124)
        except OSError as exc:
            return self._result(name, f"Befehl konnte nicht gestartet werden: {exc}", 127)

    def _multiple(self, name: str, commands: tuple[tuple[str, list[str]], ...]) -> dict:
        sections = []
        exit_code = 0
        for heading, command in commands:
            result = self._run(name, command)
            sections.append(f"--- {heading} ---\n{result['output']}")
            exit_code = max(exit_code, result["exitCode"])
        return self._result(name, "\n\n".join(sections), exit_code)

    def _temperature(self) -> dict:
        thermal = Path("/sys/class/thermal/thermal_zone0/temp")
        try:
            value = float(thermal.read_text(encoding="ascii").strip()) / 1000
            return self._result("temperature", f"{value:.1f} °C", 0)
        except (OSError, ValueError):
            vcgencmd = shutil.which("vcgencmd")
            if vcgencmd:
                return self._run("temperature", [vcgencmd, "measure_temp"])
            return self._result("temperature", "Temperatursensor nicht verfügbar.", 1)

    def _result(self, command: str, output: str, exit_code: int) -> dict:
        encoded = output.encode("utf-8", errors="replace")
        truncated = len(encoded) > self.output_limit
        if truncated:
            encoded = encoded[: self.output_limit]
            output = encoded.decode("utf-8", errors="ignore") + "\n… Ausgabe gekürzt …"
        return {
            "command": command,
            "ok": exit_code == 0,
            "exitCode": exit_code,
            "output": output,
            "truncated": truncated,
        }
