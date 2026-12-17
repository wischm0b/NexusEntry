"""Activate a pretested NexusEntry release on its Pi, with private rollback backup."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen

ROOT = Path('/opt/fingerprint-doorbell')
RELEASE = ROOT / 'releases/20261013-jarvis-bridge'
BACKUP = ROOT / 'shared/jarvis-bridge-backup-20261013'

if os.geteuid() != 0:
    raise SystemExit('Run this installer with sudo on the NexusEntry Pi.')
if not (RELEASE / 'jarvis_identity.py').is_file():
    raise SystemExit('The tested release is missing.')
with urlopen('http://127.0.0.1:8000/api/status', timeout=5) as response:
    if json.load(response).get('call'):
        raise SystemExit('A call is active; install after it ends.')
previous = str((ROOT / 'current').resolve())
if BACKUP.exists():
    raise SystemExit('Backup already exists; do not overwrite it.')
BACKUP.mkdir(mode=0o700)
for source in [Path('/etc/caddy/Caddyfile'), ROOT / 'current/auth.json', ROOT / 'shared/jarvis_identity.json']:
    if source.exists():
        target = BACKUP / source.name
        shutil.copy2(source.resolve(), target)
        target.chmod(0o600)
(BACKUP / 'previous-release.txt').write_text(previous + '\n')
subprocess.run(['caddy', 'validate', '--config', '/tmp/Caddyfile', '--adapter', 'caddyfile'], check=True)
try:
    shutil.copy2('/tmp/Caddyfile', '/etc/caddy/Caddyfile')
    temporary = ROOT / 'current.jarvis-next'
    temporary.symlink_to(RELEASE)
    temporary.replace(ROOT / 'current')
    subprocess.run(['systemctl', 'restart', 'fingerprint-doorbell'], check=True)
    subprocess.run(['systemctl', 'reload', 'caddy'], check=True)
except Exception:
    temporary = ROOT / 'current.jarvis-rollback'
    temporary.symlink_to(previous)
    temporary.replace(ROOT / 'current')
    shutil.copy2(BACKUP / 'Caddyfile', '/etc/caddy/Caddyfile')
    subprocess.run(['systemctl', 'restart', 'fingerprint-doorbell'], check=False)
    subprocess.run(['systemctl', 'reload', 'caddy'], check=False)
    raise
print('Activated ' + str(RELEASE))
print('Rollback backup: ' + str(BACKUP))
