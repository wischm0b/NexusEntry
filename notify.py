"""Ring notifications without NexusHome: ntfy or a generic JSON webhook.

Both are optional and off by default. A notification runs in its own thread
so a slow or unreachable server never delays the ring, the ringtone or the
camera start. Failures only produce a status-log warning.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from typing import Callable, Optional
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

NOTIFY_TYPES = ("off", "ntfy", "webhook")
NOTIFY_SETTING_NAMES = ("notifyType", "notifyUrl", "notifyToken", "notifySnapshot")
SNAPSHOT_WAIT_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 8.0


def valid_notify_url(url: str) -> bool:
    parts = urlsplit(url or "")
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def _header_text(text: str) -> str:
    """HTTP headers are Latin-1; ntfy decodes RFC 2047 for anything else."""
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


class RingNotifier:
    def __init__(
        self,
        settings,
        status,
        frame_source: Optional[Callable[[], Optional[bytes]]] = None,
        opener=urlopen,
    ):
        self.settings = settings
        self.status = status
        self.frame_source = frame_source
        self.opener = opener

    @property
    def configured(self) -> bool:
        return (
            getattr(self.settings, "notifyType", "off") in {"ntfy", "webhook"}
            and valid_notify_url(getattr(self.settings, "notifyUrl", ""))
        )

    def send_async(self, call: dict, test: bool = False) -> Optional[threading.Thread]:
        if not self.configured:
            return None
        thread = threading.Thread(
            target=self.send, args=(dict(call), test), name="ring-notify", daemon=True
        )
        thread.start()
        return thread

    def send(self, call: dict, test: bool = False) -> bool:
        settings = self.settings
        try:
            if settings.notifyType == "ntfy":
                request = self._ntfy_request(call, test)
            else:
                request = self._webhook_request(call, test)
            with self.opener(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                response.read(4096)
        except Exception as exc:  # network, HTTP and encoding errors alike
            self.status.add(f"Klingel-Benachrichtigung fehlgeschlagen: {exc}", "warn")
            return False
        self.status.add("Klingel-Benachrichtigung gesendet.", "ok")
        return True

    def _snapshot(self) -> Optional[bytes]:
        if not self.settings.notifySnapshot or self.frame_source is None:
            return None
        deadline = time.monotonic() + SNAPSHOT_WAIT_SECONDS
        while True:
            try:
                frame = self.frame_source()
            except Exception:
                frame = None
            if frame:
                return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.25)

    def _headers(self) -> dict:
        headers = {"User-Agent": "NexusEntry"}
        token = str(getattr(self.settings, "notifyToken", "") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _ntfy_request(self, call: dict, test: bool) -> Request:
        title = "Testanruf von der Haustür" if test else "Es klingelt an der Tür"
        message = "Tippen, um Livebild und Gegensprechen zu öffnen."
        headers = self._headers()
        headers.update({
            "Title": _header_text(title),
            "Priority": "default" if test else "high",
            "Tags": "bell",
        })
        if call.get("videoUrl"):
            headers["Click"] = call["videoUrl"]
        image = self._snapshot()
        if image:
            # PUT with the JPEG as body makes ntfy attach it to the message.
            headers.update({
                "Message": _header_text(message),
                "Filename": "tuer.jpg",
                "Content-Type": "image/jpeg",
            })
            return Request(self.settings.notifyUrl, data=image, headers=headers, method="PUT")
        headers["Content-Type"] = "text/plain; charset=utf-8"
        return Request(self.settings.notifyUrl, data=message.encode("utf-8"), headers=headers, method="POST")

    def _webhook_request(self, call: dict, test: bool) -> Request:
        payload = {
            "event": "ring",
            "test": bool(test),
            "callId": call.get("callId", ""),
            "reason": call.get("reason", ""),
            "time": int(call.get("createdAt") or time.time()),
            "expiresAt": call.get("expiresAt"),
            "videoUrl": call.get("videoUrl", ""),
            "previewUrl": call.get("previewUrl", ""),
        }
        image = self._snapshot()
        if image:
            payload["snapshotJpegBase64"] = base64.b64encode(image).decode("ascii")
        headers = self._headers()
        headers["Content-Type"] = "application/json"
        return Request(
            self.settings.notifyUrl,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
