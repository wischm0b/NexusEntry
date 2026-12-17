from __future__ import annotations

from ctypes import CDLL, get_errno
from datetime import datetime
import json
from pathlib import Path
import os
import re
import math
import select
import signal
import shutil
import subprocess
import sys
import time
from typing import Optional


CONFIG_PATH = Path(__file__).resolve().with_name("config.json")
MODE_CACHE_PATH = CONFIG_PATH.resolve(strict=False).with_name("cameraModeCache.json")
NOIR_TUNING_FILE = Path("/usr/share/libcamera/ipa/rpi/vc4/ov5647_noir.json")
CACHE_MAX_AGE_SECONDS = 6 * 60 * 60
LIVE_PATH = Path("/run/nexusentry-camera/metadata.json")
CAMERA_STALL_SECONDS = 5.0


def live_lux(after: float = 0) -> Optional[float]:
    try:
        data = json.loads(LIVE_PATH.read_text())
        stamp, lux = float(data['measuredAt']), float(data['lux'])
        if time.time() - stamp < 3 and stamp >= after and math.isfinite(lux) and lux >= 0:
            return lux
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def publish_live_metadata(lux: float, night: bool) -> None:
    try:
        temporary = LIVE_PATH.with_suffix('.tmp')
        temporary.write_text(json.dumps({'lux': lux, 'measuredAt': time.time(), 'night': night}))
        os.replace(temporary, LIVE_PATH)
    except OSError:
        # Loss of optional lux metadata must never interrupt the camera feed.
        pass


def choose_night(lux: float, threshold: float, previous: bool) -> bool:
    # Avoid flipping back and forth around the threshold.
    boundary = threshold * (1.2 if previous else 0.8)
    return lux < boundary


def load_camera_settings() -> tuple[bool, float]:
    try:
        settings = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        settings = {}
    enabled = str(settings.get("Camera Auto Night", True)).strip().lower() not in {
        "0", "false", "no", "off"
    }
    try:
        threshold = float(settings.get("Camera Night Lux Threshold", 50.0))
    except (TypeError, ValueError):
        threshold = 50.0
    return enabled, max(0.0, min(10000.0, threshold))


def measure_lux(tuning_file: Path) -> Optional[float]:
    probe = shutil.which("rpicam-still") or shutil.which("libcamera-still")
    if not probe:
        return None
    command = [
        probe, "-t", "800", "--nopreview", "--metadata", "-",
        "--metadata-format", "json", "-o", "/dev/null",
    ]
    if tuning_file.is_file():
        command[1:1] = ["--tuning-file", str(tuning_file)]
    try:
        result = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=8
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    matches = re.findall(r'"Lux"\s*:\s*([0-9]+(?:\.[0-9]+)?)', result.stdout)
    return float(matches[-1]) if matches else None


def clock_fallback() -> bool:
    hour = datetime.now().hour
    return hour < 7 or hour >= 20


def cached_mode() -> tuple[bool, Optional[float], str]:
    try:
        cache = json.loads(MODE_CACHE_PATH.read_text(encoding="utf-8"))
        age = max(0.0, time.time() - float(cache.get("measuredAt", 0)))
        if age <= CACHE_MAX_AGE_SECONDS:
            return bool(cache["night"]), cache.get("lux"), "cached-lux"
    except (FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError, OSError):
        pass
    return clock_fallback(), None, "clock-fallback"


def store_mode(night: bool, lux: Optional[float], threshold: float) -> None:
    target = MODE_CACHE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(
            {
                "night": night,
                "lux": lux,
                "threshold": threshold,
                "measuredAt": time.time(),
            },
            ensure_ascii=False,
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)


def probe_mode(allow_still_capture: bool = True) -> int:
    auto_night, threshold = load_camera_settings()
    if not auto_night:
        store_mode(False, None, threshold)
        return 0
    # The stream already owns the sensor. Sample its metadata after IR was paused,
    # allowing exposure to settle; never start a competing capture in standby.
    after = time.time() + 0.8
    until = time.monotonic() + 4
    lux = None
    while time.monotonic() < until:
        lux = live_lux(after)
        if lux is not None:
            break
        time.sleep(0.1)
    if lux is None and allow_still_capture and not LIVE_PATH.exists():
        lux = measure_lux(NOIR_TUNING_FILE)
    if lux is None:
        return 1
    store_mode(choose_night(lux, threshold, cached_mode()[0]), lux, threshold)
    return 0


def camera_arguments(executable: str, night: bool) -> list[str]:
    arguments = [
        executable, "-t", "0", "--nopreview", "--inline", "--flush", "--low-latency",
        "--buffer-count", "2", "--intra", "2", "--width", "1280", "--height", "720",
        "--framerate", "15", "--codec", "h264", "--profile", "baseline", "--bitrate", "1500000",
        "--denoise", "cdn_fast", "--awb", "auto", "--saturation", "0" if night else "1", "-o", "-",
    ]
    if NOIR_TUNING_FILE.is_file():
        arguments[1:1] = ["--tuning-file", str(NOIR_TUNING_FILE)]
    return arguments


def main() -> None:
    if "--probe" in sys.argv:
        raise SystemExit(probe_mode(allow_still_capture="--standby" not in sys.argv))

    executable = shutil.which("rpicam-vid") or shutil.which("libcamera-vid")
    if not executable:
        print("Neither rpicam-vid nor libcamera-vid is installed.", file=sys.stderr, flush=True)
        raise SystemExit(127)

    auto_night, threshold = load_camera_settings()
    if auto_night:
        night, lux, source = cached_mode()
    else:
        night, lux, source = False, None, "disabled"
    mode = "night-mono" if night else "day-colour"
    print(
        f"Camera mode: {mode}, source={source}, lux={lux!r}, threshold={threshold}",
        file=sys.stderr,
        flush=True,
    )

    stopping = False
    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    # The wrapper is single-threaded. Arm Linux's parent-death signal before
    # exec so even a forced go2rtc cancellation cannot leave the sensor locked.
    parent_pid = os.getpid()
    prctl = CDLL(None, use_errno=True).prctl

    def stop_with_parent():
        if prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
            error = get_errno()
            raise OSError(error, os.strerror(error))
        if os.getppid() != parent_pid:
            os._exit(1)

    while not stopping:
        read_fd, write_fd = os.pipe()
        arguments = camera_arguments(executable, night)
        arguments += ['--metadata', f'/proc/self/fd/{write_fd}', '--metadata-format', 'txt']
        camera = converter = None
        try:
            camera = subprocess.Popen(arguments, stdout=subprocess.PIPE, pass_fds=(write_fd,),
                                      preexec_fn=stop_with_parent)
            os.close(write_fd)
            write_fd = None
            # libcamera produces Rec709 at 1280x720, but the hardware encoder
            # omitted VUI colour information. Add it without decoding/re-encoding.
            converter = subprocess.Popen(['ffmpeg', '-hide_banner', '-loglevel', 'error',
                '-analyzeduration', '1', '-probesize', '4096', '-fpsprobesize', '0',
                '-f', 'h264', '-i', 'pipe:0',
                '-c:v', 'copy', '-bsf:v', 'h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1:video_full_range_flag=0',
                '-flush_packets', '1', '-f', 'h264', 'pipe:1'], stdin=camera.stdout,
                preexec_fn=stop_with_parent)
            camera.stdout.close()
            buffer, saved = b'', 0.0
            last_metadata = time.monotonic()
            next_mode_check = last_metadata + 1
            while not stopping and camera.poll() is None and converter.poll() is None:
                if select.select([read_fd], [], [], 0.5)[0]:
                    chunk = os.read(read_fd, 65536)
                    if not chunk:
                        if stopping:
                            break
                        raise RuntimeError('Camera stopped supplying metadata')
                    last_metadata = time.monotonic()
                    buffer += chunk
                    lines = buffer.split(b'\n')
                    buffer = lines.pop()[-4096:]
                    for line in lines:
                        if line.startswith(b'Lux=') and time.monotonic() - saved >= 0.5:
                            lux = float(line[4:])
                            if math.isfinite(lux) and lux >= 0:
                                publish_live_metadata(lux, night)
                                saved = time.monotonic()
                now = time.monotonic()
                if now - last_metadata >= CAMERA_STALL_SECONDS:
                    raise RuntimeError('Camera metadata stalled')
                if now < next_mode_check:
                    continue
                next_mode_check = now + 1
                auto_night, _threshold = load_camera_settings()
                wanted = cached_mode()[0] if auto_night else False
                if wanted != night:
                    night = wanted
                    print(f'Camera mode changed: {"night-mono" if night else "day-colour"}', file=sys.stderr, flush=True)
                    break
            else:
                if not stopping:
                    raise RuntimeError('Camera or colour metadata pipeline stopped')
        finally:
            for process in (camera, converter):
                if process is not None:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)


if __name__ == "__main__":
    main()
