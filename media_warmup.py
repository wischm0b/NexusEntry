"""Start a go2rtc producer without spawning ffmpeg.

On the Pi Zero 2 W an ffmpeg process needs 2 to 7 s just to start while a
call is being set up. This tiny RTSP client asks go2rtc for one track of a
stream (which makes go2rtc start the producer at once), then reads and
discards the interleaved data until it is stopped. It mimics the subset of
subprocess.Popen that CallManager uses: poll(), terminate(), wait(), kill().
"""
from __future__ import annotations

import re
import socket
import threading
import time


class RtspWarmup:
    def __init__(self, url: str, host: str = "127.0.0.1", port: int = 8554,
                 setup_timeout: float = 20.0):
        self.url = url
        self.host = host
        self.port = port
        self.setup_timeout = setup_timeout
        self.error = ""
        self.ready_after = None
        self._stop = threading.Event()
        self._socket = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="rtsp-warmup")
        self._started = time.monotonic()
        self._thread.start()

    # --- Popen-like interface -------------------------------------------
    def poll(self):
        return None if self._thread.is_alive() else 0

    def terminate(self) -> None:
        self._stop.set()
        sock = self._socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    kill = terminate

    def wait(self, timeout: float | None = None) -> int:
        self._thread.join(timeout)
        return 0

    # --- RTSP --------------------------------------------------------------
    def _request(self, sock, buffer: bytes, method: str, url: str, cseq: int,
                 headers: str = "") -> tuple[dict, bytes, bytes]:
        sock.sendall(f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
                     f"User-Agent: nexusentry-warmup\r\n{headers}\r\n".encode())
        while b"\r\n\r\n" not in buffer:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("connection closed")
            buffer += chunk
        head, buffer = buffer.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if " 200 " not in lines[0] + " ":
            raise ConnectionError(lines[0])
        fields = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            fields[name.strip().lower()] = value.strip()
        length = int(fields.get("content-length", "0") or 0)
        while len(buffer) < length:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("connection closed")
            buffer += chunk
        return fields, buffer[:length], buffer[length:]

    def _run(self) -> None:
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.setup_timeout)
            self._socket = sock
            if self._stop.is_set():
                return
            # DESCRIBE makes go2rtc start the producer; it answers once the
            # track exists, so the timeout must cover a slow producer start.
            fields, sdp, buffer = self._request(
                sock, b"", "DESCRIBE", self.url, 1, "Accept: application/sdp\r\n")
            base = fields.get("content-base", self.url).rstrip("/")
            control = re.search(rb"a=control:(\S+)", sdp.split(b"m=", 1)[-1])
            track = control.group(1).decode() if control else ""
            if track.startswith("rtsp://"):
                track_url = track
            elif track and track != "*":
                track_url = f"{base}/{track}"
            else:
                track_url = base
            fields, _, buffer = self._request(
                sock, buffer, "SETUP", track_url, 2,
                "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n")
            session = fields.get("session", "").split(";", 1)[0]
            _, _, buffer = self._request(sock, buffer, "PLAY", base, 3, f"Session: {session}\r\n")
            self.ready_after = time.monotonic() - self._started
            sock.settimeout(1.0)
            while not self._stop.is_set():
                try:
                    if not sock.recv(65536):
                        break
                except socket.timeout:
                    continue
        except Exception as exc:  # a failed warm-up must never affect the call
            if not self._stop.is_set():
                self.error = str(exc) or exc.__class__.__name__
        finally:
            sock = self._socket
            self._socket = None
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
