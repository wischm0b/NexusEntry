"""Bounded, transient JPEG cache from the already shared RTSP camera."""
import os
import select
import subprocess
import threading
import time


class PreviewFrames:
    FRAME_TIMEOUT_SECONDS = 5

    def __init__(self, stream):
        self.stream = stream
        self._condition = threading.Condition()
        self._stop = threading.Event()
        self._thread = None
        self._process = None
        self._frame = None
        self._captured = 0

    def start(self):
        with self._condition:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, daemon=True, name='camera-preview')
            self._thread.start()

    def snapshot(self, max_age=1.5):
        with self._condition:
            if self._frame is not None and time.monotonic() - self._captured <= max_age:
                return self._frame
            return None

    def wait_frame(self, timeout=1):
        until = time.monotonic() + timeout
        with self._condition:
            while self.snapshot() is None and not self._stop.is_set():
                remaining = until - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            return self.snapshot()

    def feed(self, chunk, buffer):
        buffer += chunk
        while True:
            start = buffer.find(b'\xff\xd8')
            if start < 0:
                return buffer[-1:]
            end = buffer.find(b'\xff\xd9', start + 2)
            if end < 0:
                return buffer[start:] if len(buffer) < 2 * 1024 * 1024 else b''
            frame, buffer = buffer[start:end + 2], buffer[end + 2:]
            with self._condition:
                self._frame = frame
                self._captured = time.monotonic()
                self._condition.notify_all()

    def _run(self):
        while not self._stop.is_set():
            process = None
            try:
                process = subprocess.Popen([
                    'ffmpeg', '-hide_banner', '-loglevel', 'error',
                    '-analyzeduration', '1', '-probesize', '4096',
                    '-threads', '1', '-skip_frame', 'nokey', '-rtsp_transport', 'tcp', '-timeout', '3000000',
                    '-i', f'rtsp://127.0.0.1:8554/{self.stream}?video',
                    # Keep every fourth keyframe (about 2 fps) without the fps
                    # filter's look-ahead, at 640 px: face inference scales to
                    # 640 anyway. Halves this always-on decoder's CPU (62% -> 34%).
                    '-an', '-vf', r'select=not(mod(n\,4)),scale=640:-2', '-fps_mode', 'passthrough',
                    '-c:v', 'mjpeg', '-q:v', '5',
                    '-threads', '1', '-f', 'image2pipe', 'pipe:1',
                ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                with self._condition:
                    self._process = process
                    if self._stop.is_set():
                        process.terminate()
                buffer = b''
                started = time.monotonic()
                fd = process.stdout.fileno()
                while not self._stop.is_set():
                    deadline = max(started, self._captured) + self.FRAME_TIMEOUT_SECONDS
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                        break
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    buffer = self.feed(chunk, buffer)
            except OSError:
                pass
            finally:
                if process is not None:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                    process.stdout.close()
                with self._condition:
                    self._process = None
            self._stop.wait(0.5)

    def stop(self):
        self._stop.set()
        with self._condition:
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=3)
