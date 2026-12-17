import unittest
from unittest.mock import patch
from preview_frames import PreviewFrames


class PreviewTests(unittest.TestCase):
    def test_chunked_frames_bounded_and_old_frames_rejected(self):
        cache = PreviewFrames('doorbell')
        with patch('preview_frames.time.monotonic', return_value=100) as clock:
            remaining = cache.feed(b'junk\xff', b'')
            remaining = cache.feed(b'\xd8frame\xff', remaining)
            self.assertIsNone(cache.snapshot())
            remaining = cache.feed(b'\xd9\xff\xd8new\xff\xd9', remaining)
            self.assertEqual(remaining, b'')
            self.assertEqual(cache.snapshot(), b'\xff\xd8new\xff\xd9')
            clock.return_value = 102
            self.assertIsNone(cache.snapshot())
        self.assertEqual(cache.feed(b'\xff\xd8' + b'x' * (2 * 1024 * 1024), b''), b'')
