"""Real camera/HTTP check with isolated calls; no GPIO, MQTT or phone notification."""
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.request import urlopen

from main import CallManager, DoorbellHTTPHandler
from SettingsManager import AppSettings
from visitor_recognition import VisitorRecognitionService
from http.server import ThreadingHTTPServer

settings = AppSettings(cameraStandbyEnabled=True, faceRecognitionEnabled=False, jarvisUsers='test', ringCooldownSeconds=0)
with tempfile.TemporaryDirectory() as directory:
    visitors = VisitorRecognitionService(settings, Mock(), base_dir=Path(directory), data_dir=Path(directory))
    manager = None
    server = None
    try:
        if visitors._frame_cache.wait_frame(20) is None:
            raise RuntimeError('No fresh preview')
        with patch.object(CallManager, '_schedule_mode_probe'), patch.object(CallManager, '_start_prewarm'), patch.object(CallManager, '_stop_prewarm'):
            manager = CallManager(settings, Mock(), Mock(), Mock(), Mock(), visitors=visitors)
            DoorbellHTTPHandler.app = SimpleNamespace(call=manager, visitors=visitors,
                auth=SimpleNamespace(enabled=False, session_from_cookie=lambda _: None))
            server = ThreadingHTTPServer(('127.0.0.1', 0), DoorbellHTTPHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            start = time.monotonic()
            first = manager.ring('button')
            with urlopen(f'http://127.0.0.1:{server.server_port}/api/call-preview?callId=' + first['callId']) as response:
                image = response.read()
                assert response.status == 200 and image.startswith(b'\xff\xd8')
            print(json.dumps({'ringToHttpPreviewMs': (time.monotonic()-start)*1000, 'jpegBytes': len(image)}), flush=True)
            assert manager.command('answer', 'test', first['callId'])
            second = manager.ring('button')
            assert first['callId'] == second['callId'] and manager.snapshot()['state'] == 'answered'
            assert not manager.command('hangup', 'test', 'old-call')
            assert manager.command('answer', 'test', second['callId'])
            manager._deadline = time.monotonic() - 1
            manager.check_timeout()
            assert manager.snapshot() is None
            print('PASS: repeat ring preserves answered call; stale hangup rejected; duration limit frees call.', flush=True)
    finally:
        if manager is not None:
            manager.end('test')
        if server is not None:
            server.shutdown()
            server.server_close()
        visitors.stop()
