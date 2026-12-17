"""Non-actuating live checks. Never prints credentials, cookies or camera images."""
from pathlib import Path
import ssl
from urllib.error import HTTPError
from urllib.request import urlopen
import json

from jarvis_identity import JarvisIdentity

context = ssl.create_default_context(cafile='/opt/fingerprint-doorbell/shared/caddy-root.crt')
# Base URLs come from the installed configuration (run from the release directory).
settings = json.loads(Path('config.json').read_text(encoding='utf-8'))
web = (settings.get('Public Base URL') or 'https://nexusentry.local').rstrip('/')
media = (settings.get('Media Base URL') or 'https://nexusentry.local:8443').rstrip('/')
for route, expected in [(web + '/api/status', 401),
                        (media + '/api/ws?src=doorbell', 401),
                        (media + '/api/streams', 401)]:
    try:
        with urlopen(route, context=context, timeout=8) as response:
            status = response.status
    except HTTPError as error:
        status = error.code
    assert status == expected, (route, status)
    print('PASS anonymous request denied: ' + route.split('://', 1)[1].split('/', 1)[1])
with urlopen(web + '/api/health', context=context, timeout=8) as response:
    health = json.load(response)
assert health['ok'] and health['mqtt']
print('PASS application and MQTT health')
identity = JarvisIdentity(Path('jarvis_identity.json'))
try:
    identity.session_from_grant('g' * 43, 'GET', '/api/status')
except PermissionError as error:
    print('PASS invalid bridge grant denied by pinned Jarvis backend: ' + str(error))
else:
    raise AssertionError('Dummy grant unexpectedly accepted')
