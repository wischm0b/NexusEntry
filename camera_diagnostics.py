from __future__ import annotations

import shutil
import subprocess


CAMERA_CHECK_HINT = (
    "Bitte CSI-Flachbandkabel, Steckverriegelung, Kontaktrichtung und "
    "Stromversorgung prüfen."
)


def probe_camera(timeout: float = 4.0) -> dict:
    """Return an inexpensive, user-facing libcamera sensor status."""
    command = shutil.which("rpicam-hello") or shutil.which("libcamera-hello")
    if not command:
        return {
            "available": False,
            "testable": False,
            "level": "bad",
            "code": "tools_missing",
            "message": "Kamera-Werkzeuge sind nicht installiert; ein Sensor kann nicht geprüft werden.",
        }

    try:
        result = subprocess.run(
            [command, "--list-cameras"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": None,
            "testable": True,
            "level": "warn",
            "code": "probe_failed",
            "message": f"Kameraerkennung konnte nicht ausgeführt werden: {exc}",
        }

    output = "\n".join(
        part.strip() for part in (result.stdout, result.stderr) if part.strip()
    )
    lowered = output.lower()
    if "no cameras available" in lowered or "keine kameras verfügbar" in lowered:
        return {
            "available": False,
            "testable": False,
            "level": "bad",
            "code": "not_detected",
            "message": f"Kein Kamerasensor vom Betriebssystem erkannt. {CAMERA_CHECK_HINT}",
        }

    if result.returncode == 0 and output:
        sensor = ""
        for line in output.splitlines():
            stripped = line.strip()
            if stripped[:1].isdigit() and ":" in stripped:
                sensor = stripped.split(":", 1)[1].strip().split(" ", 1)[0]
                break
        suffix = f" ({sensor})" if sensor else ""
        return {
            "available": True,
            "testable": True,
            "level": "ok",
            "code": "detected",
            "message": f"Kamerasensor erkannt{suffix}.",
        }

    detail = output.splitlines()[-1] if output else f"Rückgabecode {result.returncode}"
    return {
        "available": None,
        "testable": True,
        "level": "warn",
        "code": "unknown",
        "message": f"Kamerastatus ist unklar: {detail}",
    }


def snapshot_error(
    content: bytes,
    content_type: str = "",
    camera_status: dict | None = None,
) -> str | None:
    """Explain why a camera response is not a complete JPEG."""
    if content.startswith(b"\xff\xd8") and content.endswith(b"\xff\xd9"):
        return None

    status = camera_status or probe_camera()
    if status.get("available") is False:
        return status["message"]
    if not content:
        return (
            "Der Kamerasensor wurde erkannt, aber der Medienserver lieferte keine Bilddaten. "
            "Bitte Kamerastream und go2rtc-Protokoll prüfen."
        )
    if content.startswith(b"\xff\xd8"):
        return f"Das JPEG wurde nach {len(content)} Bytes abgeschnitten."

    mime = (
        content_type.split(";", 1)[0].strip()
        if content_type
        else "unbekannter Inhaltstyp"
    )
    return f"Der Medienserver lieferte kein JPEG ({mime}, {len(content)} Bytes)."
