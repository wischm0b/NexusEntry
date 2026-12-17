"""Measure preview availability without ringing or transferring camera images."""
import json
import time
from preview_frames import PreviewFrames

cache = PreviewFrames('doorbell')
try:
    start = time.monotonic()
    cache.start()
    frame = cache.wait_frame(20)
    print(json.dumps({'firstFrameSeconds': time.monotonic() - start, 'bytes': len(frame or b'')}), flush=True)
    if frame is None:
        raise SystemExit('No preview frame')
    times = []
    for _ in range(10):
        time.sleep(.5)
        start = time.monotonic()
        frame = cache.snapshot()
        times.append((time.monotonic() - start) * 1000)
        if frame is None:
            raise SystemExit('Cache stopped updating')
    print(json.dumps({'lookupMeanMs': sum(times)/len(times), 'lookupMaxMs': max(times), 'bytes': len(frame)}), flush=True)
finally:
    cache.stop()
