from __future__ import annotations

from array import array
import base64
from datetime import datetime, timedelta
from html import escape
import json
import hashlib
from pathlib import Path
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Callable, Optional
from urllib.parse import quote
from urllib.request import Request, urlopen
import uuid

from camera_diagnostics import probe_camera, snapshot_error
from preview_frames import PreviewFrames

# Low priority makes the worker slower under load; it no longer delays calls.
RECOGNITION_TIMEOUT_SECONDS = 60


YUNET_MODEL = "face_detection_yunet_2023mar.onnx"
SFACE_MODEL = "face_recognition_sface_2021dec.onnx"


class VisitorRecognitionService:
    """Event-driven visitor snapshots and local face recognition.

    Recognition results are deliberately informational. This class has no access to
    the door opener and cannot authorize entry.
    """

    def __init__(
        self,
        settings,
        status,
        events=None,
        mqtt=None,
        base_dir: Optional[Path] = None,
        data_dir: Optional[Path] = None,
        frame_fetcher: Optional[Callable[[], bytes]] = None,
    ):
        self.settings = settings
        self.status = status
        self.events = events
        self.mqtt = mqtt
        self.base_dir = Path(base_dir or Path(__file__).resolve().parent)
        if data_dir is None:
            config_target = (self.base_dir / "config.json").resolve(strict=False)
            data_dir = config_target.parent
        self.data_dir = Path(data_dir)
        self.image_dir = self.data_dir / "visitor-images"
        self.preview_dir = self.data_dir / "call-previews"
        self.db_path = self.data_dir / "visitors.sqlite3"
        self.model_dir = self.base_dir / "models"
        self._frame_fetcher = frame_fetcher or self._fetch_go2rtc_frame
        self._frame_cache = (None if frame_fetcher or not getattr(settings, 'cameraStandbyEnabled', False)
                             else PreviewFrames(settings.mediaStreamName or 'doorbell'))
        if self._frame_cache is not None and getattr(settings, 'cameraStandbyEnabled', False):
            self._frame_cache.start()
        self._queue = queue.Queue(maxsize=3)
        self._stop = threading.Event()
        self._db_lock = threading.RLock()
        self._preview_lock = threading.Lock()
        self._previews = {}
        self._live_snapshot_lock = threading.Lock()
        self._live_snapshot = (0.0, None)
        self._preview_slots = threading.BoundedSemaphore(3)
        self._last_error = ""
        self._last_inference_ms = None
        self._processing = False

        self.image_dir.mkdir(parents=True, exist_ok=True)
        self.preview_dir.mkdir(parents=True, exist_ok=True)
        self._initialize_database()
        self.cleanup()
        self._worker = threading.Thread(
            target=self._run,
            name="nexusentry-visitors",
            daemon=True,
        )
        self._worker.start()
        self.status.add(
            "Lokale Besuchererkennung ist "
            + ("aktiv." if settings.faceRecognitionEnabled else "deaktiviert."),
            "ok" if settings.faceRecognitionEnabled else "info",
        )

    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _initialize_database(self) -> None:
        with self._db_lock, self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS persons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS visitor_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT,
                    reason TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    image_name TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
                    confidence REAL,
                    face_count INTEGER NOT NULL DEFAULT 0,
                    candidate_embedding BLOB,
                    inference_ms INTEGER,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS face_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
                    event_id INTEGER REFERENCES visitor_events(id) ON DELETE SET NULL,
                    embedding BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(person_id, event_id)
                );
                CREATE INDEX IF NOT EXISTS idx_visitor_events_captured
                    ON visitor_events(captured_at DESC);
                CREATE INDEX IF NOT EXISTS idx_face_samples_person
                    ON face_samples(person_id);
                """
            )

    def capture_async(self, reason: str, call_id: str = "") -> bool:
        if reason not in {"button", "test", "unknown-fingerprint"}:
            return False
        frame = None
        if self._frame_cache is not None:
            self._frame_cache.start()
            frame = self._frame_cache.snapshot()
            if frame is not None:
                self._cache_preview(call_id, frame)
            else:
                # Capture must not wait behind face inference from an older ring.
                if not self._preview_slots.acquire(blocking=False):
                    return False
                threading.Thread(target=self._capture_preview, args=(reason, call_id),
                                 daemon=True, name='nexusentry-call-image').start()
                return True
        queued = self._queue_recognition(reason, call_id, frame)
        if not queued and frame is not None:
            self._store_preview(call_id, frame)
        return queued

    def _capture_preview(self, reason, call_id):
        try:
            frame = self._frame_cache.wait_frame(timeout=2)
            if frame is None:
                frame = self._frame_fetcher()
            self._store_preview(call_id, frame)
            self._queue_recognition(reason, call_id, frame)
        except Exception as exc:
            self.status.add(f'Klingelbild konnte nicht aufgenommen werden: {exc}', 'warn')
        finally:
            self._preview_slots.release()

    def _queue_recognition(self, reason, call_id, frame):
        try:
            self._queue.put_nowait((str(reason), str(call_id), frame))
            return True
        except queue.Full:
            self.status.add(
                "Besucherbild verworfen: Erkennungswarteschlange ist voll.",
                "warn",
            )
            return False

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                task = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._processing = True
                self._capture_and_recognize(*task)
            except Exception as exc:
                self._last_error = str(exc)
                self.status.add(f"Besuchererkennung fehlgeschlagen: {exc}", "warn")
            finally:
                self._processing = False
                self._queue.task_done()

    def _fetch_go2rtc_frame(self) -> bytes:
        stream = quote(str(self.settings.mediaStreamName or "doorbell"), safe="")
        url = f"http://127.0.0.1:1984/api/frame.jpeg?src={stream}"
        last_error = None
        last_content = b""
        last_content_type = ""
        for _attempt in range(8):
            try:
                request = Request(url, headers={"User-Agent": "NexusEntry/visitor"})
                with urlopen(request, timeout=4) as response:
                    content = response.read(5 * 1024 * 1024)
                    content_type = response.headers.get("Content-Type", "")
                if content.startswith(b"\xff\xd8") and content.endswith(b"\xff\xd9"):
                    return content
                last_content = content
                last_content_type = content_type
                last_error = RuntimeError("Kameraantwort enthält kein vollständiges JPEG.")
            except Exception as exc:
                last_error = exc
            time.sleep(0.45)
        if last_content or isinstance(last_error, RuntimeError):
            detail = snapshot_error(last_content, last_content_type, probe_camera())
            raise RuntimeError(f"Kamerabild nicht verfügbar: {detail}")
        raise RuntimeError(
            f"Kamerabild nicht verfügbar: Medienserver nicht erreichbar ({last_error})."
        )

    def fetch_frame(self) -> bytes:
        """Capture one transient camera frame without persisting it."""
        return self._frame_fetcher()

    def live_preview(self) -> bytes | None:
        frame = self._frame_cache.snapshot() if self._frame_cache is not None else None
        if frame is not None:
            return frame
        # Share the slower snapshot path when the continuous decoder is cold.
        if not self._live_snapshot_lock.acquire(blocking=False):
            return None
        try:
            captured, frame = self._live_snapshot
            if time.monotonic() - captured < 1:
                return frame
            stream = quote(str(self.settings.mediaStreamName or "doorbell"), safe="")
            url = f"http://127.0.0.1:1984/api/frame.jpeg?src={stream}"
            frame = None
            try:
                with urlopen(url, timeout=3.5) as response:
                    image = response.read(2 * 1024 * 1024)
                if image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9"):
                    frame = image
            except OSError:
                pass
            self._live_snapshot = (time.monotonic(), frame)
            return frame
        finally:
            self._live_snapshot_lock.release()

    def _cache_preview(self, call_id, image_bytes):
        with self._preview_lock:
            frame = self._previews.setdefault(call_id, image_bytes)
            while len(self._previews) > 3:
                del self._previews[next(iter(self._previews))]
            return frame

    def _store_preview(self, call_id, image_bytes):
        image_bytes = self._cache_preview(call_id, image_bytes)
        if call_id and image_bytes.startswith(b'\xff\xd8') and image_bytes.endswith(b'\xff\xd9') and len(image_bytes) <= 2 * 1024 * 1024:
            target = self._preview_path(call_id)
            if not target.exists():
                temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
                try:
                    temporary.write_bytes(image_bytes)
                    temporary.replace(target)
                except OSError as exc:
                    temporary.unlink(missing_ok=True)
                    self.status.add(f'Klingelbild bleibt nur im Arbeitsspeicher: {exc}', 'warn')
        return image_bytes

    def _preview_path(self, call_id):
        return self.preview_dir / (hashlib.sha256(call_id.encode()).hexdigest() + '.jpg')

    def _forget_preview(self, call_id):
        with self._preview_lock:
            self._previews.pop(call_id, None)
        self._preview_path(call_id).unlink(missing_ok=True)

    def _capture_and_recognize(self, reason: str, call_id: str, image_bytes=None) -> None:
        if image_bytes is None and self._frame_cache is not None:
            image_bytes = self._frame_cache.wait_frame()
        if image_bytes is None:
            image_bytes = self._frame_fetcher()
        image_bytes = self._store_preview(call_id, image_bytes)
        if not self.settings.faceRecognitionEnabled:
            self.cleanup()
            return
        captured_at = datetime.now().astimezone().isoformat(timespec="seconds")
        image_name = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}.jpg"
        image_path = self.image_dir / image_name
        temporary = image_path.with_suffix(".tmp")
        temporary.write_bytes(image_bytes)
        temporary.replace(image_path)

        with self._db_lock, self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO visitor_events
                    (call_id, reason, captured_at, image_name, status)
                VALUES (?, ?, ?, ?, 'processing')
                """,
                (call_id, reason, captured_at, image_name),
            )
            event_id = int(cursor.lastrowid)

        self.status.add(f"Besucherbild #{event_id} aufgenommen.", "ok")
        self._publish(
            {
                "eventId": event_id,
                "state": "captured",
                "callId": call_id,
                "capturedAt": captured_at,
            }
        )

        started = time.perf_counter()
        try:
            result = self._recognize(image_path)
            inference_ms = round((time.perf_counter() - started) * 1000)
            self._last_inference_ms = inference_ms
            self._store_recognition(event_id, result, inference_ms)
        except Exception as exc:
            inference_ms = round((time.perf_counter() - started) * 1000)
            self._last_error = str(exc)
            with self._db_lock, self._connect() as connection:
                connection.execute(
                    """
                    UPDATE visitor_events
                    SET status = 'error', error = ?, inference_ms = ?
                    WHERE id = ?
                    """,
                    (str(exc), inference_ms, event_id),
                )
            self.status.add(
                f"Besucherbild #{event_id} gespeichert; Erkennung fehlgeschlagen: {exc}",
                "warn",
            )
            self._publish(
                {"eventId": event_id, "state": "error", "message": str(exc)}
            )
        self.cleanup()

    def _recognize(self, image_path: Path) -> dict:
        worker = self.base_dir / "face_inference.py"
        if not worker.is_file():
            raise RuntimeError("Auswertungsprozess fehlt.")
        if not (self.model_dir / YUNET_MODEL).is_file() or not (
            self.model_dir / SFACE_MODEL
        ).is_file():
            raise RuntimeError("YuNet-/SFace-Modell fehlt.")
        # Runs while a call is being set up. Lowest CPU and idle I/O priority
        # from the very first instruction (including the OpenCV import), so
        # microphone start and WebRTC are served first on the small Pi.
        command = [sys.executable, str(worker), str(image_path), str(self.model_dir)]
        if shutil.which("ionice"):
            command = ["ionice", "-c", "3"] + command
        if shutil.which("nice"):
            command = ["nice", "-n", "19"] + command
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=RECOGNITION_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                "Gesichtsauswertung hat das Zeitlimit überschritten."
            ) from exc

        output = completed.stdout.strip().splitlines()
        if not output:
            detail = completed.stderr.strip() or f"Exit-Code {completed.returncode}"
            raise RuntimeError(f"Gesichtsauswertung ohne Ergebnis: {detail}")
        try:
            payload = json.loads(output[-1])
        except json.JSONDecodeError as exc:
            raise RuntimeError("Ung?ltige Antwort der Gesichtsauswertung.") from exc
        if completed.returncode != 0 or payload.get("error"):
            raise RuntimeError(
                str(
                    payload.get("error")
                    or completed.stderr.strip()
                    or "Unbekannter Fehler"
                )
            )
        if payload.get("status") == "no-face":
            return {"status": "no-face", "faceCount": 0}
        try:
            embedding = base64.b64decode(payload["embedding"], validate=True)
        except (KeyError, ValueError) as exc:
            raise RuntimeError("Gesichtsvektor fehlt oder ist ung?ltig.") from exc

        person_id, person_name, score = self._best_match(embedding)
        threshold = float(self.settings.faceRecognitionThreshold)
        matched = person_id is not None and score >= threshold
        return {
            "status": "recognized" if matched else "unknown",
            "faceCount": int(payload.get("faceCount", 1)),
            "embedding": embedding,
            "personId": person_id if matched else None,
            "personName": person_name if matched else "",
            "confidence": float(score) if score is not None else None,
        }

    def _best_match(self, embedding: bytes):
        best_person_id = None
        best_person_name = ""
        best_score = None
        query = array("f")
        query.frombytes(embedding)
        with self._db_lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT p.id AS person_id, p.name, s.embedding
                FROM face_samples s
                JOIN persons p ON p.id = s.person_id
                """
            ).fetchall()
        for row in rows:
            sample = array("f")
            sample.frombytes(row["embedding"])
            if len(sample) != len(query):
                continue
            score = float(sum(left * right for left, right in zip(query, sample)))
            if best_score is None or score > best_score:
                best_score = score
                best_person_id = int(row["person_id"])
                best_person_name = str(row["name"])
        return best_person_id, best_person_name, best_score

    def _store_recognition(self, event_id: int, result: dict, inference_ms: int):
        with self._db_lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE visitor_events
                SET status = ?, person_id = ?, confidence = ?, face_count = ?,
                    candidate_embedding = ?, inference_ms = ?, error = NULL
                WHERE id = ?
                """,
                (
                    result["status"],
                    result.get("personId"),
                    result.get("confidence"),
                    result.get("faceCount", 0),
                    result.get("embedding"),
                    inference_ms,
                    event_id,
                ),
            )
        state = result["status"]
        if state == "recognized":
            message = (
                f"Besucherbild #{event_id}: vermutlich {result['personName']} "
                f"({result['confidence'] * 100:.1f} %)."
            )
            level = "ok"
        elif state == "unknown":
            message = f"Besucherbild #{event_id}: unbekannte Person."
            level = "info"
        else:
            message = f"Besucherbild #{event_id}: kein Gesicht erkannt."
            level = "warn"
        self.status.add(message, level)
        self._publish(
            {
                "eventId": event_id,
                "state": state,
                "personId": result.get("personId"),
                "personName": result.get("personName", ""),
                "confidence": result.get("confidence"),
                "faceCount": result.get("faceCount", 0),
                "inferenceMs": inference_ms,
            }
        )

    def _publish(self, payload: dict) -> None:
        if self.events is not None:
            self.events.send("visitor", payload)
        if self.mqtt is not None:
            self.mqtt.publish("visitor/event", payload)

    def frame_for_call(self, call_id: str, refresh=False) -> bytes | None:
        if not call_id or len(call_id) > 96:
            return None
        with self._preview_lock:
            frame = self._previews.get(call_id)
        if frame is not None:
            return frame
        if refresh and self._frame_cache is not None:
            frame = self._frame_cache.wait_frame(timeout=0.12)
            if frame is not None:
                return self._store_preview(call_id, frame)
        archived = self._preview_path(call_id)
        try:
            if time.time() - archived.stat().st_mtime < min(30, max(1, int(self.settings.visitorUnknownRetentionDays))) * 86400:
                return archived.read_bytes()
        except OSError:
            pass
        # Also recover pre-upgrade call images from retained visitor records.
        with self._db_lock, self._connect() as connection:
            row = connection.execute('SELECT id FROM visitor_events WHERE call_id = ? ORDER BY id DESC LIMIT 1', (call_id,)).fetchone()
        image = self.image_for_event(row['id']) if row else None
        return image.read_bytes() if image is not None else None

    def list_events(self, limit: int = 100) -> list[dict]:
        with self._db_lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT e.id, e.call_id, e.reason, e.captured_at, e.image_name,
                       e.status, e.person_id, p.name AS person_name,
                       e.confidence, e.face_count, e.inference_ms, e.error,
                       e.candidate_embedding IS NOT NULL AS can_learn
                FROM visitor_events e
                LEFT JOIN persons p ON p.id = e.person_id
                ORDER BY e.id DESC
                LIMIT ?
                """,
                (max(1, min(500, int(limit))),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_persons(self) -> list[dict]:
        with self._db_lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT p.id, p.name, p.created_at, p.updated_at,
                       COUNT(s.id) AS sample_count
                FROM persons p
                LEFT JOIN face_samples s ON s.person_id = p.id
                GROUP BY p.id
                ORDER BY p.name COLLATE NOCASE
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def assign_event(
        self,
        event_id: int,
        person_id: Optional[int] = None,
        name: str = "",
    ) -> dict:
        event_id = int(event_id)
        name = " ".join(str(name).strip().split())[:80]
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._db_lock, self._connect() as connection:
            event = connection.execute(
                "SELECT candidate_embedding FROM visitor_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            if event is None:
                raise ValueError("Besucherereignis wurde nicht gefunden.")
            if event["candidate_embedding"] is None:
                raise ValueError("Dieses Bild enthält kein anlernbares Gesicht.")

            if person_id:
                person = connection.execute(
                    "SELECT id, name FROM persons WHERE id = ?",
                    (int(person_id),),
                ).fetchone()
                if person is None:
                    raise ValueError("Person wurde nicht gefunden.")
                selected_id = int(person["id"])
                selected_name = str(person["name"])
            else:
                if not name:
                    raise ValueError("Bitte einen Namen eingeben.")
                connection.execute(
                    """
                    INSERT INTO persons(name, created_at, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET updated_at = excluded.updated_at
                    """,
                    (name, now, now),
                )
                person = connection.execute(
                    "SELECT id, name FROM persons WHERE name = ? COLLATE NOCASE",
                    (name,),
                ).fetchone()
                selected_id = int(person["id"])
                selected_name = str(person["name"])

            connection.execute(
                """
                INSERT OR IGNORE INTO face_samples
                    (person_id, event_id, embedding, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    selected_id,
                    event_id,
                    event["candidate_embedding"],
                    now,
                ),
            )
            connection.execute(
                """
                UPDATE visitor_events
                SET person_id = ?, status = 'confirmed'
                WHERE id = ?
                """,
                (selected_id, event_id),
            )
            connection.execute(
                "UPDATE persons SET updated_at = ? WHERE id = ?",
                (now, selected_id),
            )
        self.status.add(
            f"Besucherbild #{event_id} wurde {selected_name} zugeordnet und angelernt.",
            "ok",
        )
        return {"personId": selected_id, "personName": selected_name}

    def delete_event(self, event_id: int) -> bool:
        event_id = int(event_id)
        with self._db_lock, self._connect() as connection:
            row = connection.execute(
                "SELECT image_name, call_id FROM visitor_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            if row is None:
                return False
            connection.execute("DELETE FROM visitor_events WHERE id = ?", (event_id,))
        try:
            (self.image_dir / row["image_name"]).unlink(missing_ok=True)
        except OSError:
            pass
        self._forget_preview(row['call_id'])
        return True

    def delete_person(self, person_id: int) -> bool:
        with self._db_lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM persons WHERE id = ?",
                (int(person_id),),
            )
        return cursor.rowcount > 0

    def image_for_event(self, event_id: int) -> Optional[Path]:
        with self._db_lock, self._connect() as connection:
            row = connection.execute(
                "SELECT image_name FROM visitor_events WHERE id = ?",
                (int(event_id),),
            ).fetchone()
        if row is None:
            return None
        path = self.image_dir / str(row["image_name"])
        return path if path.is_file() and path.parent == self.image_dir else None

    def cleanup(self) -> None:
        cutoff = time.time() - min(30, max(1, int(self.settings.visitorUnknownRetentionDays))) * 86400
        previews = sorted(self.preview_dir.glob('*.jpg'), key=lambda file: file.stat().st_mtime, reverse=True)
        for index, file in enumerate(previews):
            if index >= 512 or file.stat().st_mtime < cutoff:
                file.unlink(missing_ok=True)
        now = datetime.now().astimezone()
        unknown_days = max(1, int(self.settings.visitorUnknownRetentionDays))
        known_days = max(1, int(self.settings.visitorKnownRetentionDays))
        unknown_cutoff = (now - timedelta(days=unknown_days)).isoformat(
            timespec="seconds"
        )
        known_cutoff = (now - timedelta(days=known_days)).isoformat(
            timespec="seconds"
        )
        with self._db_lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, image_name, call_id
                FROM visitor_events
                WHERE (person_id IS NULL AND captured_at < ?)
                   OR (person_id IS NOT NULL AND captured_at < ?)
                """,
                (unknown_cutoff, known_cutoff),
            ).fetchall()
            if rows:
                connection.executemany(
                    "DELETE FROM visitor_events WHERE id = ?",
                    [(int(row["id"]),) for row in rows],
                )
        for row in rows:
            self._forget_preview(row['call_id'])
            try:
                (self.image_dir / row["image_name"]).unlink(missing_ok=True)
            except OSError:
                pass

    def render_person_options(self) -> str:
        return "".join(
            f'<option value="{person["id"]}">'
            f'{escape(person["name"])} ({person["sample_count"]} Bilder)'
            "</option>"
            for person in self.list_persons()
        )

    def render_event_cards(self) -> str:
        events = self.list_events(limit=100)
        if not events:
            return (
                '<div class="empty-state"><strong>Noch keine Klingelaufnahmen</strong>'
                "<p>Beim nächsten echten Tastendruck wird automatisch ein Bild aufgenommen.</p></div>"
            )
        options = self.render_person_options()
        labels = {
            "processing": ("Wird analysiert", "warn"),
            "recognized": ("Vermutlich erkannt", "ok"),
            "confirmed": ("Bestätigt", "ok"),
            "unknown": ("Unbekannt", "warn"),
            "no-face": ("Kein Gesicht", ""),
            "error": ("Analysefehler", "bad"),
        }
        cards = []
        for event in events:
            event_id = int(event["id"])
            label, tone = labels.get(event["status"], (event["status"], ""))
            person = escape(event.get("person_name") or "Unbekannte Person")
            confidence = event.get("confidence")
            score = (
                f"{float(confidence) * 100:.1f} % Ähnlichkeit"
                if confidence is not None
                else "Noch kein Vergleichswert"
            )
            captured = escape(
                str(event["captured_at"]).replace("T", " ")[:19]
            )
            inference = (
                f'{int(event["inference_ms"])} ms'
                if event.get("inference_ms") is not None
                else "–"
            )
            error = escape(event.get("error") or "")
            learn_controls = ""
            if event.get("can_learn"):
                learn_controls = (
                    '<form class="visitor-assign" action="/visitors/assign" method="post">'
                    f'<input type="hidden" name="event_id" value="{event_id}">'
                    '<label>Bekannter Person zuordnen'
                    '<select name="person_id"><option value="">Neue Person …</option>'
                    f"{options}</select></label>"
                    '<label>Oder neuer Name'
                    '<input name="name" maxlength="80" placeholder="Name der Person"></label>'
                    '<button class="primary" type="submit">Zuordnen & anlernen</button>'
                    "</form>"
                )
            elif error:
                learn_controls = f'<p class="visitor-error">{error}</p>'
            else:
                learn_controls = (
                    '<p class="help">Für dieses Bild steht kein anlernbarer '
                    "Gesichtsvektor zur Verfügung.</p>"
                )
            cards.append(
                '<article class="visitor-card">'
                '<div class="visitor-image-wrap">'
                f'<img src="/visitor-image/{event_id}.jpg" '
                f'alt="Klingelaufnahme vom {captured}" loading="lazy">'
                f'<span class="visitor-badge is-{tone or "neutral"}">{escape(label)}</span>'
                "</div>"
                '<div class="visitor-card-body">'
                f"<div><h3>{person}</h3><p>{captured}</p></div>"
                '<dl class="visitor-meta">'
                f"<div><dt>Vergleich</dt><dd>{escape(score)}</dd></div>"
                f'<div><dt>Gesichter</dt><dd>{int(event.get("face_count") or 0)}</dd></div>'
                f"<div><dt>Analyse</dt><dd>{escape(inference)}</dd></div>"
                "</dl>"
                f"{learn_controls}"
                '<form action="/visitors/delete" method="post">'
                f'<input type="hidden" name="event_id" value="{event_id}">'
                '<button class="danger ghost" type="submit" data-confirm-delete="Diese Aufnahme wirklich löschen?">'
                "Aufnahme löschen</button></form>"
                "</div></article>"
            )
        return "".join(cards)

    def render_person_cards(self) -> str:
        persons = self.list_persons()
        if not persons:
            return (
                '<div class="empty-state"><strong>Noch keine Personen angelernt</strong>'
                "<p>Ordne einer Klingelaufnahme einen Namen zu, um zu beginnen.</p></div>"
            )
        cards = []
        for person in persons:
            person_id = int(person["id"])
            name = escape(person["name"])
            samples = int(person["sample_count"])
            cards.append(
                '<article class="person-card"><div class="person-avatar" aria-hidden="true">'
                f"{name[:1].upper()}</div><div><h3>{name}</h3>"
                f"<p>{samples} bestätigte{'s' if samples == 1 else ''} Bild"
                f"{'' if samples == 1 else 'er'}</p></div>"
                '<form action="/persons/delete" method="post">'
                f'<input type="hidden" name="person_id" value="{person_id}">'
                f'<button class="danger ghost" type="submit" data-confirm-delete="Person {name} und alle Gesichtsvektoren löschen?">'
                "Löschen</button></form></article>"
            )
        return "".join(cards)
    def diagnostics(self) -> dict:
        events = self.list_events(limit=1)
        persons = self.list_persons()
        return {
            "enabled": bool(self.settings.faceRecognitionEnabled),
            "processing": self._processing,
            "queued": self._queue.qsize(),
            "persons": len(persons),
            "events": self.count_events(),
            "lastEvent": events[0] if events else None,
            "lastInferenceMs": self._last_inference_ms,
            "lastError": self._last_error,
            "modelsPresent": (self.model_dir / YUNET_MODEL).is_file()
            and (self.model_dir / SFACE_MODEL).is_file(),
        }

    def count_events(self) -> int:
        with self._db_lock, self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM visitor_events"
            ).fetchone()
        return int(row["count"])

    def stop(self) -> None:
        if self._frame_cache is not None:
            self._frame_cache.stop()
        self._stop.set()
