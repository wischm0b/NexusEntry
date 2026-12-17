"""Check live health and a stable service PID across the watchdog timeout."""
import json
import subprocess
import time
from urllib.request import urlopen

initial = None
for sample in range(11):
    pid = subprocess.check_output(
        ['systemctl', 'show', 'fingerprint-doorbell', '--value', '-p', 'MainPID'], text=True
    ).strip()
    if initial is None:
        initial = pid
    with urlopen('http://127.0.0.1:8000/api/health', timeout=5) as response:
        health = json.load(response)
    print(json.dumps({'sample': sample, 'pid': pid, 'health': health}), flush=True)
    if pid == '0' or pid != initial or health.get('mqtt') is not True:
        raise SystemExit('MQTT unhealthy or service restarted')
    if sample < 10:
        time.sleep(30)
print('PASS: MQTT healthy and service PID stable for five minutes.', flush=True)
