"""Low-buffer local ringback: one second of tone, four seconds of silence."""
from array import array
import argparse
import math
import signal
import subprocess
import sys


SAMPLE_RATE = 48000


def ringback_cycle(channel: int) -> bytes:
    if channel not in (1, 2):
        raise ValueError("Playback channel must be 1 or 2")
    samples = array("h", [0]) * (SAMPLE_RATE * 5 * 2)
    for frame in range(SAMPLE_RATE):
        # A short fade avoids clicks at the beginning and end of each tone.
        fade = min(1.0, frame / 480, (SAMPLE_RATE - 1 - frame) / 480)
        samples[frame * 2 + channel - 1] = round(
            5000 * fade * math.sin(2 * math.pi * 425 * frame / SAMPLE_RATE)
        )
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", default="default")
    parser.add_argument("--channel", type=int, choices=(1, 2), default=2)
    args = parser.parse_args()
    cycle = ringback_cycle(args.channel)
    player = subprocess.Popen([
        "aplay", "-q", "-D", args.device, "-t", "raw", "-f", "S16_LE",
        "-r", str(SAMPLE_RATE), "-c", "2", "--buffer-time=100000",
        "--period-time=20000",
    ], stdin=subprocess.PIPE, bufsize=0)

    def stop(_signum, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    try:
        while True:
            # 20 ms writes keep cancellation responsive; ALSA supplies pacing.
            for offset in range(0, len(cycle), 3840):
                player.stdin.write(cycle[offset:offset + 3840])
    except BrokenPipeError:
        raise SystemExit(player.wait() or 1)
    finally:
        if player.poll() is None:
            player.terminate()
        try:
            player.wait(timeout=1)
        except subprocess.TimeoutExpired:
            player.kill()
            player.wait()
        player.stdin.close()


if __name__ == "__main__":
    main()
