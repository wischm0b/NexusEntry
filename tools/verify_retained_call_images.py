"""Read-only archive lookup check; emits no images, identities or call IDs."""
import json
from pathlib import Path
import sqlite3
import threading
import time
from SettingsManager import SettingsManager
from visitor_recognition import VisitorRecognitionService

SettingsManager.loadAppSettings()
shared = Path('/opt/fingerprint-doorbell/shared')
service = VisitorRecognitionService.__new__(VisitorRecognitionService)
service.settings = SettingsManager.appSettings
service.image_dir = shared / 'visitor-images'
service.preview_dir = shared / 'call-previews'
service.db_path = shared / 'visitors.sqlite3'
service._previews = {}
service._preview_lock = threading.Lock()
service._db_lock = threading.RLock()
service._frame_cache = None
def connection():
    db = sqlite3.connect('file:' + str(service.db_path) + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    return db
service._connect = connection
with connection() as db:
    calls = db.execute("SELECT call_id FROM visitor_events WHERE call_id <> '' ORDER BY id DESC LIMIT 3").fetchall()
started = time.monotonic()
available = 0
for row in calls:
    frame = service.frame_for_call(row['call_id'])
    available += bool(frame and frame.startswith(b'\xff\xd8') and frame.endswith(b'\xff\xd9'))
assert available == len(calls), 'A retained visitor record has no accessible call image'
print(json.dumps({'retainedImagesChecked': len(calls), 'available': available,
                  'totalLookupMs': round((time.monotonic() - started) * 1000, 2)}))
