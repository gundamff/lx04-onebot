# -*- coding: utf-8 -*-
import math
import struct
import unittest

from lx04_onebot.realtime import host_session as hs


def tone(seconds: float, amp: int, freq: float = 440.0, sr: int = 16000) -> bytes:
    out = bytearray()
    for i in range(int(sr * seconds)):
        v = int(amp * math.sin(2 * math.pi * freq * i / sr))
        out += struct.pack("<h", max(-32767, min(32767, v)))
    return bytes(out)


class SoftGainTests(unittest.TestCase):
    def test_threshold_lowered(self):
        self.assertEqual(hs._MIC_SPEECH_PEAK_REARM, 350)

    def test_quiet_tone_gained_and_marks_speech(self):
        pcm = tone(0.05, amp=200)
        peak = hs._pcm16_abs_peak(pcm)
        self.assertLess(peak, 350)
        gained, new_peak, applied = hs._pcm16_soft_gain(pcm, peak=peak)
        self.assertTrue(applied)
        self.assertGreaterEqual(new_peak, 350)
        self.assertNotEqual(gained, pcm)

    def test_silence_untouched(self):
        pcm = b"\x00\x00" * 320
        gained, new_peak, applied = hs._pcm16_soft_gain(pcm, peak=0)
        self.assertFalse(applied)
        self.assertEqual(new_peak, 0)
        self.assertIs(gained, pcm)

    def test_loud_untouched(self):
        pcm = tone(0.05, amp=5000)
        peak = hs._pcm16_abs_peak(pcm)
        self.assertGreaterEqual(peak, 350)
        gained, new_peak, applied = hs._pcm16_soft_gain(pcm, peak=peak)
        self.assertFalse(applied)
        self.assertEqual(new_peak, peak)


if __name__ == "__main__":
    unittest.main()
