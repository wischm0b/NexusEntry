from array import array
import sys
import unittest
from ringback import ringback_cycle, SAMPLE_RATE


class RingbackTests(unittest.TestCase):
    def test_cadence_channel_and_peak(self):
        for channel in (1, 2):
            pcm = ringback_cycle(channel)
            samples = array("h")
            samples.frombytes(pcm)
            if sys.byteorder != "little":
                samples.byteswap()
            self.assertEqual(len(samples), SAMPLE_RATE * 5 * 2)
            selected = samples[channel - 1::2]
            other = samples[2 - channel::2]
            self.assertEqual(max(map(abs, other)), 0)
            self.assertGreater(max(selected), 4900)
            self.assertLessEqual(max(map(abs, selected)), 5000)
            self.assertEqual(max(map(abs, selected[SAMPLE_RATE:])), 0)
            self.assertEqual(selected[0], 0)
            self.assertEqual(selected[SAMPLE_RATE - 1], 0)

    def test_invalid_channel(self):
        with self.assertRaises(ValueError):
            ringback_cycle(3)
