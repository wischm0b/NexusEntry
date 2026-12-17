from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from urllib import parse, request
import time
import threading


AMPLIFIER_ENDPOINT = "http://127.0.0.1:8000/api/amplifier"
CONFIG_PATH = Path(__file__).resolve().with_name("config.json")


def decode_mulaw_sample(value: int) -> int:
    """Decode one G.711 mu-law sample without the removed audioop module."""
    value = (~value) & 0xFF
    magnitude = (((value & 0x0F) << 3) + 0x84) << ((value >> 4) & 0x07)
    return 0x84 - magnitude if value & 0x80 else magnitude - 0x84


# The I2S output remains at 48 kHz; PCMU arrives at 8 kHz. A tiny lookup
# avoids another decoder process and adds no frame-buffering delay.
MULAW_48K = tuple(
    decode_mulaw_sample(value).to_bytes(2, "big", signed=True) * 6
    for value in range(256)
)


def mulaw_to_pcm48(data: bytes) -> bytes:
    return b"".join(MULAW_48K[value] for value in data)


def playback_configuration() -> tuple[str, int]:
    try:
        settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        settings = {}
    device = str(settings.get("Audio Playback Device") or "default")
    try:
        channel = max(1, min(2, int(settings.get("Speaker Playback Channel", 2))))
    except (TypeError, ValueError):
        channel = 2
    return device, channel


def set_amplifier(active: bool) -> None:
    payload = parse.urlencode({"active": "1" if active else "0", "sender": os.getpid()}).encode("ascii")
    try:
        with request.urlopen(AMPLIFIER_ENDPOINT, data=payload, timeout=2):
            pass
    except Exception as exc:
        print(f"Amplifier control failed: {exc}", file=sys.stderr, flush=True)


def mono_to_playback_channel(data: bytes, channel: int) -> bytes:
    """Expand big-endian mono samples to the selected stereo channel."""
    output = bytearray(len(data) * 2)
    offset = 0 if channel == 1 else 2
    output[offset::4] = data[0::2]
    output[offset + 1::4] = data[1::2]
    return bytes(output)


class AsyncAmplifier:
    """Keep slow GPIO HTTP requests out of the real-time audio loop.

    Only the latest requested state is retained, never a queue of old toggles.
    """

    def __init__(self, callback):
        self.callback = callback
        self.condition = threading.Condition()
        self.pending = None
        self.stopping = False
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def request(self, active):
        with self.condition:
            if not self.stopping:
                self.pending = active
                self.condition.notify()

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.pending is not None or self.stopping)
                if self.stopping:
                    break
                active, self.pending = self.pending, None
            self.callback(active)
        self.callback(False)

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify()
        self.worker.join(timeout=5)


class SilenceMute:
    """Mute the amplifier after 300 ms of near-digital silence."""

    def __init__(self, callback):
        self.callback = callback
        self.active = False
        self.silent_samples = 0

    def process(self, pcm: bytes) -> None:
        audible = any(abs(int.from_bytes(pcm[i:i + 2], "big", signed=True)) > 16
                      for i in range(0, len(pcm), 2))
        self.silent_samples = 0 if audible else self.silent_samples + len(pcm) // 2
        wanted = audible or (self.active and self.silent_samples < 14400)
        if wanted != self.active:
            self.callback(wanted)
            self.active = wanted


def play_selected_channel(command: list[str], channel: int, source=None, input_format="s16be", amplifier_callback=None) -> int:
    if input_format not in ("s16be", "pcmu"):
        raise ValueError("Unsupported backchannel input format")
    player = subprocess.Popen(command, stdin=subprocess.PIPE, bufsize=0)
    source = source or sys.stdin.buffer
    read = getattr(source, "read1", source.read)
    pending = b""
    silence_mute = SilenceMute(amplifier_callback) if amplifier_callback else None
    try:
        while chunk := read(160 if input_format == "pcmu" else 3840):
            if input_format == "pcmu":
                chunk = mulaw_to_pcm48(chunk)
            chunk = pending + chunk
            complete_length = len(chunk) & ~1
            if complete_length:
                if silence_mute:
                    silence_mute.process(chunk[:complete_length])
                assert player.stdin is not None
                player.stdin.write(mono_to_playback_channel(chunk[:complete_length], channel))
            pending = chunk[complete_length:]
    except BrokenPipeError:
        pass
    finally:
        if player.stdin is not None:
            try:
                player.stdin.close()
            except BrokenPipeError:
                pass
    return player.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description="Play the go2rtc audio backchannel")
    parser.add_argument("--input-format", choices=("s16be", "pcmu"), default="s16be")
    args = parser.parse_args()
    def stop(_signum, _frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    device, channel = playback_configuration()
    command = [
        "aplay", "-q", "-D", device, "-t", "raw",
        "-f", "S16_BE", "-r", "48000", "-c", "2",
        "--buffer-time=100000", "--period-time=20000",
    ]
    amplifier = AsyncAmplifier(set_amplifier)
    amplifier.request(False)
    try:
        return play_selected_channel(command, channel, input_format=args.input_format,
                                     amplifier_callback=amplifier.request)
    finally:
        amplifier.close()


if __name__ == "__main__":
    raise SystemExit(main())
