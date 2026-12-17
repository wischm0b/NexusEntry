from __future__ import annotations

import json
import argparse
import signal
from array import array
import math
import subprocess
from pathlib import Path
import shutil
import struct
import sys
import os
import time


CONFIG_PATH = Path(__file__).resolve().with_name("config.json")
# Start-up timing for call diagnostics (RAM only, bounded). go2rtc does not
# surface exec stderr at the default log level.
TIMING_LOG = Path("/run/nexusentry-camera/microphone-timing.log")
TIMING_LOG_MAX_BYTES = 64 * 1024
_STARTED = time.monotonic()


def timing(event: str) -> None:
    try:
        if TIMING_LOG.exists() and TIMING_LOG.stat().st_size > TIMING_LOG_MAX_BYTES:
            TIMING_LOG.write_text("")
        with TIMING_LOG.open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} "
                      f"pid={os.getpid()} +{(time.monotonic() - _STARTED) * 1000:.0f}ms {event}\n")
    except OSError:
        pass


class HighPassFilter:
    """Small stateful DC/subsonic blocker for the live microphone stream."""

    def __init__(self, sample_rate: int = 48000, cutoff_hz: float = 100.0):
        time_constant = 1.0 / (2.0 * math.pi * cutoff_hz)
        sample_period = 1.0 / sample_rate
        self.alpha = time_constant / (time_constant + sample_period)
        self.previous_input = 0
        self.previous_output = 0.0
        self.initialized = False

    def process(self, samples: array) -> array:
        filtered = array("h")
        previous_input = self.previous_input
        previous_output = self.previous_output
        alpha = self.alpha
        for sample in samples:
            if not self.initialized:
                # Prime the DC blocker from the real input level. Starting at
                # zero turns the microphone's DC offset into a false full-scale
                # transient after high digital gain.
                previous_input = sample
                previous_output = 0.0
                self.initialized = True
                filtered.append(0)
                continue
            value = alpha * (previous_output + sample - previous_input)
            previous_input = sample
            previous_output = value
            filtered.append(max(-32768, min(32767, round(value))))
        self.previous_input = previous_input
        self.previous_output = previous_output
        return filtered


def apply_gain(samples: array, gain_percent: int) -> array:
    if gain_percent == 100:
        return samples
    gain = max(0, min(4000, gain_percent)) / 100.0
    return array(
        "h", (max(-32768, min(32767, round(value * gain))) for value in samples)
    )


def capture_configuration() -> tuple[str, int, int, bool, int]:
    try:
        settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        settings = {}
    device = str(settings.get("Audio Capture Device") or "plughw:1,0")
    try:
        channel = max(1, min(2, int(settings.get("Audio Capture Channel", 1))))
    except (TypeError, ValueError):
        channel = 1
    try:
        gain = max(0, min(4000, int(settings.get("Microphone Gain Percent", 100))))
    except (TypeError, ValueError):
        gain = 100
    high_pass_enabled = str(settings.get("Microphone High Pass Enabled", True)).strip().lower() in {
        "1", "true", "yes", "on"
    }
    try:
        cutoff_hz = max(20, min(500, int(settings.get("Microphone High Pass Cutoff Hz", 100))))
    except (TypeError, ValueError):
        cutoff_hz = 100
    return device, channel, gain, high_pass_enabled, cutoff_hz


def encoder_command(output_url: str, channel: int = 1, gain_percent: int = 100,
                    high_pass_enabled: bool = True, cutoff_hz: int = 100) -> list[str]:
    """ffmpeg filters, encodes and publishes the raw stereo capture on stdin.

    Replaces the former Python sample loop (about half a CPU core). ffmpeg's
    own ALSA input busy-polls on this Pi, so arecord keeps doing the capture.
    Filters run in float, so the gain no longer hard-clips before the limiter.
    """
    return [
        "/usr/bin/ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-fflags", "nobuffer", "-analyzeduration", "0", "-probesize", "32",
        "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
        "-af", audio_filter(channel, gain_percent, high_pass_enabled, cutoff_hz),
        "-c:a", "libopus", "-application", "lowdelay", "-frame_duration", "20",
        "-ar", "48000", "-ac", "2", "-flush_packets", "1", "-muxdelay", "0",
        "-rtsp_transport", "tcp", "-f", "rtsp", output_url,
    ]


def audio_filter(channel: int = 1, gain_percent: int = 100,
                 high_pass_enabled: bool = True, cutoff_hz: int = 100) -> str:
    filters = [f"pan=mono|c0=c{max(1, min(2, int(channel))) - 1}"]
    if high_pass_enabled:
        filters.append(f"highpass=f={max(20, min(500, int(cutoff_hz)))}:poles=1")
    gain = max(0, min(4000, int(gain_percent)))
    if gain != 100:
        filters.append(f"volume={gain / 100:g}")
    filters.append("volume=2,alimiter=limit=0.95:level=0:latency=1")
    return ",".join(filters)


# --- Parked encoder ---------------------------------------------------------
# Starting ffmpeg takes 1.3 to 2.5 s on the Pi Zero 2 W (it links 228
# libraries), more under ring-time load. NexusEntry therefore keeps one ffmpeg
# parked: it blocks opening PARK_FIFO and holds no microphone. A call opens the
# FIFO, starts arecord into it, and relays the encoder's RTP packets to go2rtc.
# Each parked encoder serves one call and exits at EOF; the service replaces it.
PARK_DIR = Path("/run/nexusentry")
PARK_FIFO = PARK_DIR / "microphone.fifo"
PARK_FILTER = PARK_DIR / "microphone.filter"
PARK_LOCK = PARK_DIR / "microphone.lock"
PARK_RTP_PORT = 18556
OPUS_PAYLOAD_TYPE = 97


def parked_encoder_command(fifo: Path, filter_string: str, port: int = PARK_RTP_PORT) -> list[str]:
    return [
        "/usr/bin/ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-fflags", "nobuffer", "-analyzeduration", "0", "-probesize", "32",
        "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", str(fifo),
        "-af", filter_string,
        "-c:a", "libopus", "-application", "lowdelay", "-frame_duration", "20",
        "-ar", "48000", "-ac", "2", "-flush_packets", "1",
        "-payload_type", str(OPUS_PAYLOAD_TYPE), "-f", "rtp",
        f"rtp://127.0.0.1:{port}?pkt_size=1200",
    ]


def announce_sdp() -> bytes:
    return ("v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=NexusEntry microphone\r\n"
            "c=IN IP4 127.0.0.1\r\nt=0 0\r\n"
            f"m=audio 0 RTP/AVP {OPUS_PAYLOAD_TYPE}\r\n"
            f"a=rtpmap:{OPUS_PAYLOAD_TYPE} opus/48000/2\r\n"
            "a=control:trackID=0\r\n").encode()


def _rtsp_request(sock, method: str, url: str, cseq: int, headers: str = "",
                  body: bytes = b"") -> dict:
    if body:
        headers += f"Content-Length: {len(body)}\r\n"
    sock.sendall(f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
                 f"User-Agent: nexusentry-microphone\r\n{headers}\r\n".encode() + body)
    buffer = b""
    while b"\r\n\r\n" not in buffer:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError(f"{method}: connection closed")
        buffer += chunk
    head, rest = buffer.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    if " 200 " not in lines[0] + " ":
        raise ConnectionError(f"{method}: {lines[0]}")
    fields = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        fields[name.strip().lower()] = value.strip()
    length = int(fields.get("content-length", "0") or 0)
    while len(rest) < length:
        chunk = sock.recv(4096)
        if not chunk:
            break
        rest += chunk
    return fields


def publish_parked(output_url: str, filter_string: str, recorder: str, device: str) -> bool:
    """Run one call through the parked encoder. False: not available, fall back."""
    try:
        import fcntl
    except ImportError:  # not on Linux
        return False
    import socket
    import urllib.parse
    try:
        lock = os.open(PARK_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    capture = None
    udp = control = None
    fifo = -1
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if PARK_FILTER.read_text(encoding="utf-8") != filter_string:
                timing("parked encoder has other settings")
                return False
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", PARK_RTP_PORT))
            # ENXIO here means no encoder is parked on the FIFO right now.
            fifo = os.open(PARK_FIFO, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            timing(f"no parked encoder: {exc}")
            return False
        os.set_blocking(fifo, True)
        capture = subprocess.Popen(capture_command(recorder, device), stdout=fifo,
                                   preexec_fn=_die_with_parent)
        os.close(fifo)
        fifo = -1
        timing("arecord spawned into parked encoder")
        target = urllib.parse.urlsplit(output_url)
        control = socket.create_connection((target.hostname or "127.0.0.1", target.port or 554), timeout=10)
        body = announce_sdp()
        _rtsp_request(control, "ANNOUNCE", output_url, 1, "Content-Type: application/sdp\r\n", body)
        fields = _rtsp_request(control, "SETUP", f"{output_url}/trackID=0", 2,
                               "Transport: RTP/AVP/TCP;unicast;interleaved=0-1;mode=record\r\n")
        session = fields.get("session", "").split(";", 1)[0]
        _rtsp_request(control, "RECORD", output_url, 3, f"Session: {session}\r\n")
        timing("published")
        control.settimeout(None)
        udp.settimeout(5)
        first = True
        while True:
            packet = udp.recv(2048)
            if first:
                timing("first rtp packet")
                first = False
            control.sendall(b"$\x00" + len(packet).to_bytes(2, "big") + packet)
    except (OSError, ConnectionError) as exc:
        timing(f"parked call ended: {exc}")
        return True
    finally:
        if fifo >= 0:
            os.close(fifo)
        for sock in (udp, control):
            if sock is not None:
                sock.close()
        if capture is not None and capture.poll() is None:
            capture.terminate()
            try:
                capture.wait(timeout=2)
            except subprocess.TimeoutExpired:
                capture.kill()
        os.close(lock)


def park_encoder(stop_event, status=None) -> None:
    """Keep one encoder parked on PARK_FIFO until stop_event is set (thread target)."""
    import fcntl
    backoff = 1.0
    process = None
    try:
        while not stop_event.is_set():
            _, channel, gain, high_pass, cutoff = capture_configuration()
            filter_string = audio_filter(channel, gain, high_pass, cutoff)
            try:
                PARK_DIR.mkdir(mode=0o700, exist_ok=True)
                if not PARK_FIFO.exists():
                    os.mkfifo(PARK_FIFO, 0o600)
                inode = PARK_FIFO.stat().st_ino
                temporary = PARK_FILTER.with_suffix(".tmp")
                temporary.write_text(filter_string, encoding="utf-8")
                temporary.replace(PARK_FILTER)
                process = subprocess.Popen(parked_encoder_command(PARK_FIFO, filter_string),
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
            except OSError as exc:
                if status is not None:
                    status(f"Mikrofon-Encoder konnte nicht geparkt werden: {exc}")
                stop_event.wait(30)
                continue
            started = time.monotonic()
            while process.poll() is None and not stop_event.wait(2):
                try:
                    current = audio_filter(*capture_configuration()[1:])
                    moved = PARK_FIFO.stat().st_ino != inode
                except OSError:
                    current, moved = filter_string, True
                if current == filter_string and not moved:
                    continue
                # Settings changed: replace the encoder unless a call uses it.
                try:
                    lock = os.open(PARK_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
                except OSError:
                    continue
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    process.terminate()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                finally:
                    os.close(lock)
            if process.poll() is None:
                continue
            # A crash right after the start must not become a busy loop.
            backoff = 1.0 if time.monotonic() - started > 5 else min(60.0, backoff * 2)
            stop_event.wait(backoff)
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def capture_command(recorder: str, device: str) -> list[str]:
    # One second of ALSA buffer absorbs ffmpeg's start-up without an overrun.
    return [recorder, "-q", "-D", device, "-t", "raw", "-f", "S16_LE",
            "-r", "48000", "-c", "2", "-B", "1000000", "-"]


def _die_with_parent() -> None:
    try:
        from ctypes import CDLL
        CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rtsp-output", default="")
    args = parser.parse_args()
    def stop(_signal, _frame):
        timing("SIGTERM")
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    timing("start " + ("rtsp" if args.rtsp_output else "stdout"))
    capture_device, capture_channel, gain_percent, high_pass_enabled, cutoff_hz = capture_configuration()
    if args.rtsp_output:
        recorder = shutil.which("arecord")
        if not recorder:
            print("arecord is required for microphone capture", file=sys.stderr)
            raise SystemExit(127)
        filter_string = audio_filter(capture_channel, gain_percent, high_pass_enabled, cutoff_hz)
        if publish_parked(args.rtsp_output, filter_string, recorder, capture_device):
            return
        capture = subprocess.Popen(capture_command(recorder, capture_device),
                                   stdout=subprocess.PIPE, preexec_fn=_die_with_parent)
        os.dup2(capture.stdout.fileno(), 0)
        command = encoder_command(args.rtsp_output, capture_channel, gain_percent,
                                  high_pass_enabled, cutoff_hz)
        timing("arecord spawned, exec ffmpeg")
        # Replace this process: go2rtc then signals ffmpeg directly, and
        # arecord is killed with its parent (PDEATHSIG) or by SIGPIPE.
        os.execv(command[0], command)
    recorder = shutil.which("arecord")
    if not recorder:
        print("arecord is required for microphone capture", file=sys.stderr)
        raise SystemExit(127)
    encoder = subprocess.Popen(encoder_command(args.rtsp_output), stdin=subprocess.PIPE, bufsize=0) if args.rtsp_output else None
    capture = subprocess.Popen(
        [
            recorder, "-q", "-D", capture_device,
            "-t", "raw", "-f", "S16_LE", "-r", "48000", "-c", "2", "-",
        ],
        stdout=subprocess.PIPE,
    )
    timing("encoder and arecord spawned")
    output = encoder.stdin if encoder is not None else sys.stdout.buffer
    if encoder is None:
        output.write(struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF", 0xFFFFFFFF, b"WAVE", b"fmt ", 16,
            1, 1, 48000, 96000, 2, 16, b"data", 0xFFFFFFFF,
        ))
        output.flush()
    pending = b""
    high_pass = HighPassFilter(cutoff_hz=cutoff_hz) if high_pass_enabled else None
    first_chunk = True
    try:
        assert capture.stdout is not None
        while incoming := capture.stdout.read(3840):
            if first_chunk:
                timing("first capture data")
                first_chunk = False
            chunk = pending + incoming
            complete = len(chunk) - (len(chunk) % 4)
            pending = chunk[complete:]
            if not complete:
                continue
            stereo = array("h")
            stereo.frombytes(chunk[:complete])
            if sys.byteorder != "little":
                stereo.byteswap()
            mono = array("h", stereo[capture_channel - 1::2])
            if high_pass is not None:
                mono = high_pass.process(mono)
            mono = apply_gain(mono, gain_percent)
            if sys.byteorder != "little":
                mono.byteswap()
            output.write(mono.tobytes())
            output.flush()
        timing(f"capture ended, arecord rc={capture.poll()}")
    except BrokenPipeError:
        timing("output closed")
    finally:
        if capture.stdout is not None:
            capture.stdout.close()
        if capture.poll() is None:
            capture.terminate()
        try:
            capture.wait(timeout=2)
        except subprocess.TimeoutExpired:
            capture.kill()
            capture.wait()
        if encoder is not None:
            try:
                output.close()
            except BrokenPipeError:
                pass
            if encoder.poll() is None:
                encoder.terminate()
            try:
                encoder.wait(timeout=2)
            except subprocess.TimeoutExpired:
                encoder.kill()
                encoder.wait()


if __name__ == "__main__":
    main()
