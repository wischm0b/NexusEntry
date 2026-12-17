import json
import time
from urllib.request import urlopen
from SettingsManager import SettingsManager as S
S.loadAppSettings()
s = S.appSettings
print(json.dumps({k: getattr(s, k) for k in ['cameraStandbyEnabled', 'cameraIdleSeconds', 'mediaStreamName', 'callTimeoutSeconds']}))
for _ in range(2):
    start = time.monotonic()
    with urlopen('http://127.0.0.1:1984/api/frame.jpeg?src=doorbell', timeout=30) as r:
        content = r.read()
    print(json.dumps({'frameSeconds': time.monotonic()-start, 'bytes': len(content), 'jpeg': content.startswith(b'\xff\xd8')}), flush=True)
