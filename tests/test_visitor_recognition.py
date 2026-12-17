import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from visitor_recognition import VisitorRecognitionService


class FakeStatus:
    def __init__(self):
        self.messages = []

    def add(self, message, level="info"):
        self.messages.append((message, level))


class VisitorRecognitionTests(unittest.TestCase):
    def test_preview_capture_does_not_wait_for_full_recognition_queue(self):
        import time
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            service = VisitorRecognitionService(self.make_settings(), FakeStatus(),
                base_dir=Path(directory), data_dir=Path(directory), frame_fetcher=lambda: b'fallback')
            try:
                service._stop.set()
                service._worker.join(timeout=2)
                service._frame_cache = Mock()
                service._frame_cache.snapshot.return_value = None
                service._frame_cache.wait_frame.return_value = b'\xff\xd8new-ring\xff\xd9'
                for _ in range(3):
                    service._queue.put_nowait(('button', 'blocked', None))
                self.assertTrue(service.capture_async('button', 'new-call'))
                deadline = time.monotonic() + 2
                while service.frame_for_call('new-call') is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(service.frame_for_call('new-call'), b'\xff\xd8new-ring\xff\xd9')
                self.assertEqual(service._queue.qsize(), 3)
            finally:
                service.stop()

    def test_call_picture_survives_service_restart_without_face_recognition(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = self.make_settings()
            settings.faceRecognitionEnabled = False
            create = lambda: VisitorRecognitionService(settings, FakeStatus(), base_dir=Path(directory),
                data_dir=Path(directory), frame_fetcher=lambda: b'\xff\xd8retained\xff\xd9')
            first = create()
            first.capture_async('button', 'call-archive')
            first._queue.join()
            first.stop()
            second = create()
            try:
                self.assertEqual(second.frame_for_call('call-archive'), b'\xff\xd8retained\xff\xd9')
                self.assertIsNone(second.frame_for_call('some-other-call'))
            finally:
                second.stop()

    def test_preview_available_even_with_full_recognition_queue(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            service = VisitorRecognitionService(self.make_settings(), FakeStatus(),
                base_dir=Path(directory), data_dir=Path(directory), frame_fetcher=lambda: b'fallback')
            try:
                service._stop.set()
                service._worker.join(timeout=2)
                service._frame_cache = Mock()
                service._frame_cache.snapshot.return_value = b'\xff\xd8fresh\xff\xd9'
                for _ in range(3):
                    service._queue.put_nowait(('button', 'old', None))
                self.assertFalse(service.capture_async('button', 'new'))
                self.assertEqual(service.frame_for_call('new'), b'\xff\xd8fresh\xff\xd9')
                self.assertIsNone(service.frame_for_call('unrelated'))
            finally:
                service.stop()

    def make_settings(self):
        return SimpleNamespace(
            faceRecognitionEnabled=True,
            faceRecognitionThreshold=0.50,
            visitorUnknownRetentionDays=14,
            visitorKnownRetentionDays=30,
            mediaStreamName="doorbell",
        )

    def test_button_capture_can_be_assigned_and_learned(self):
        with tempfile.TemporaryDirectory() as directory:
            status = FakeStatus()
            service = VisitorRecognitionService(
                self.make_settings(),
                status,
                base_dir=Path(directory),
                data_dir=Path(directory),
                frame_fetcher=lambda: b"\xff\xd8snapshot\xff\xd9",
            )
            service._recognize = lambda _image: {
                "status": "unknown",
                "faceCount": 1,
                "embedding": struct.pack("<4f", 1.0, 0.0, 0.0, 0.0),
                "personId": None,
                "personName": "",
                "confidence": None,
            }
            try:
                self.assertTrue(service.capture_async("button", "call-1"))
                service._queue.join()

                events = service.list_events()
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["status"], "unknown")
                self.assertEqual(events[0]["face_count"], 1)
                self.assertTrue(events[0]["can_learn"])
                self.assertTrue(service.image_for_event(events[0]["id"]).is_file())

                assigned = service.assign_event(events[0]["id"], name="Alex")
                self.assertEqual(assigned["personName"], "Alex")
                persons = service.list_persons()
                self.assertEqual(persons[0]["sample_count"], 1)
                self.assertEqual(service.list_events()[0]["status"], "confirmed")

                self.assertTrue(service.delete_person(persons[0]["id"]))
                self.assertEqual(service.list_persons(), [])
                self.assertTrue(service.delete_event(events[0]["id"]))
                self.assertEqual(service.list_events(), [])
                self.assertIsNone(service.frame_for_call('call-1'))
            finally:
                service.stop()

    def test_test_calls_do_not_create_visitor_images(self):
        with tempfile.TemporaryDirectory() as directory:
            service = VisitorRecognitionService(
                self.make_settings(),
                FakeStatus(),
                base_dir=Path(directory),
                data_dir=Path(directory),
                frame_fetcher=lambda: b"\xff\xd8snapshot\xff\xd9",
            )
            try:
                self.assertFalse(service.capture_async("mqtt-test", "test-call"))
                self.assertEqual(service.count_events(), 0)
            finally:
                service.stop()

    def test_call_preview_is_isolated_and_does_not_need_face_recognition(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = self.make_settings()
            settings.faceRecognitionEnabled = False
            service = VisitorRecognitionService(settings, FakeStatus(), base_dir=Path(directory), data_dir=Path(directory), frame_fetcher=lambda: b"\xff\xd8current\xff\xd9")
            try:
                self.assertIsNone(service.frame_for_call("new-call"))
                self.assertTrue(service.capture_async("button", "call-1"))
                service._queue.join()
                self.assertEqual(service.frame_for_call("call-1"), b"\xff\xd8current\xff\xd9")
                self.assertIsNone(service.frame_for_call("other-call"))
                self.assertEqual(service.count_events(), 0)
                self.assertEqual(list(service.image_dir.iterdir()), [])
            finally:
                service.stop()


if __name__ == "__main__":
    unittest.main()
