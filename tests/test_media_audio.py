from array import array
import io
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from media_backchannel import decode_mulaw_sample, mono_to_playback_channel, mulaw_to_pcm48, play_selected_channel
from media_microphone import HighPassFilter, apply_gain


class MediaAudioRoutingTests(unittest.TestCase):
    def test_big_endian_mono_is_routed_to_left_channel(self):
        mono = b"\x01\x02\x03\x04"
        self.assertEqual(
            mono_to_playback_channel(mono, 1),
            b"\x01\x02\x00\x00\x03\x04\x00\x00",
        )

    def test_big_endian_mono_is_routed_to_right_channel(self):
        mono = b"\x01\x02\x03\x04"
        self.assertEqual(
            mono_to_playback_channel(mono, 2),
            b"\x00\x00\x01\x02\x00\x00\x03\x04",
        )


class BackchannelCodecTests(unittest.TestCase):
    def test_amplifier_requests_do_not_block_audio_and_coalesce(self):
        import threading
        from media_backchannel import AsyncAmplifier
        entered, release = threading.Event(), threading.Event()
        states = []
        def callback(active):
            states.append(active)
            if active:
                entered.set()
                release.wait(2)
        amplifier = AsyncAmplifier(callback)
        try:
            amplifier.request(True)
            self.assertTrue(entered.wait(1))
            amplifier.request(False)
            amplifier.request(True)
            self.assertEqual(states, [True])
        finally:
            release.set()
            amplifier.close()
        self.assertFalse(amplifier.worker.is_alive())
        self.assertEqual(states[-1], False)

    def test_silence_mutes_amplifier_and_speech_reopens_it(self):
        from media_backchannel import SilenceMute
        callback = Mock()
        gate = SilenceMute(callback)
        gate.process(bytes(28800))
        callback.assert_not_called()
        gate.process(b'\x01\x00' * 960)
        callback.assert_called_once_with(True)
        gate.process(bytes(28000))
        self.assertTrue(gate.active)
        gate.process(bytes(800))
        self.assertFalse(gate.active)
        self.assertEqual(callback.call_count, 2)
        callback.assert_called_with(False)
        gate.process(b'\xff\x00' * 960)
        callback.assert_called_with(True)

    def test_mulaw_reference_samples(self):
        for value, expected in ((0x00, -32124), (0x80, 32124), (0xFF, 0),
                                (0x7F, 0), (0xD5, 716), (0x55, -716)):
            with self.subTest(value=value):
                self.assertEqual(decode_mulaw_sample(value), expected)

    def test_all_mulaw_values_match_reference_decoder_when_available(self):
        try:
            import audioop
        except ImportError:
            self.skipTest("audioop reference is unavailable on Python 3.13+")
        import sys
        for value in range(256):
            expected = int.from_bytes(audioop.ulaw2lin(bytes([value]), 2), sys.byteorder, signed=True)
            self.assertEqual(decode_mulaw_sample(value), expected)

    def test_conversion_preserves_duration_and_chunk_boundaries(self):
        encoded = bytes(range(256))
        self.assertEqual(len(mulaw_to_pcm48(b'\xff' * 160)), 960 * 2)
        self.assertEqual(mulaw_to_pcm48(b'\xff\x7f'), b'\x00' * 24)
        self.assertEqual(mulaw_to_pcm48(encoded),
                         b''.join(mulaw_to_pcm48(encoded[i:i + 7]) for i in range(0, 256, 7)))

    def test_pcmu_player_routes_decoded_samples_and_closes_pipe(self):
        player = Mock()
        player.wait.return_value = 0
        with patch('media_backchannel.subprocess.Popen', return_value=player):
            result = play_selected_channel(['aplay'], 2, io.BytesIO(b'\x80\x00\xff'), 'pcmu')
        expected = mono_to_playback_channel(mulaw_to_pcm48(b'\x80\x00\xff'), 2)
        player.stdin.write.assert_called_once_with(expected)
        player.stdin.close.assert_called_once()
        self.assertEqual(result, 0)

    def test_legacy_raw_pcm_still_works(self):
        player = Mock()
        player.wait.return_value = 0
        with patch('media_backchannel.subprocess.Popen', return_value=player):
            play_selected_channel(['aplay'], 1, io.BytesIO(b'\x01\x02\x03\x04'))
        player.stdin.write.assert_called_once_with(b'\x01\x02\x00\x00\x03\x04\x00\x00')

    def test_deployment_codec_matches_player_decoder(self):
        config = (Path(__file__).resolve().parents[1] / 'deploy' / 'go2rtc.yaml').read_text()
        source = next(line for line in config.splitlines() if 'media_backchannel.py' in line)
        self.assertIn('--input-format pcmu#', source)
        self.assertIn('#audio=pcmu/8000', source)
        self.assertNotIn('#audio=s16be', source)

    def test_deployment_offers_explicit_opus_microphone_audio(self):
        config = (Path(__file__).resolve().parents[1] / 'deploy' / 'go2rtc.yaml').read_text()
        self.assertIn('doorbell_microphone:', config)
        doorbell_section = config.split('  doorbell:\n', 1)[1].split('  doorbell_talk:', 1)[0]
        self.assertIn('media_microphone.py --rtsp-output {output}', doorbell_section)
        self.assertNotIn('ffmpeg:doorbell_microphone', doorbell_section)
        self.assertIn('bin: /usr/bin/ffmpeg', config)
        self.assertIn('/usr/bin/ffmpeg]', config)
        from media_microphone import encoder_command
        from media_microphone import capture_command
        command = encoder_command("rtsp://127.0.0.1:8554/test", 2, 4000, True, 100)
        self.assertIn("libopus", command)
        self.assertEqual(command[command.index("-i") + 1], "pipe:0")
        self.assertEqual(command[command.index("-af") + 1],
                         "pan=mono|c0=c1,highpass=f=100:poles=1,volume=40,"
                         "volume=2,alimiter=limit=0.95:level=0:latency=1")
        self.assertEqual(command[-1], "rtsp://127.0.0.1:8554/test")
        plain = encoder_command("rtsp://x", 1, 100, False, 100)
        self.assertEqual(plain[plain.index("-af") + 1],
                         "pan=mono|c0=c0,volume=2,alimiter=limit=0.95:level=0:latency=1")
        capture = capture_command("/usr/bin/arecord", "plughw:1,0")
        self.assertEqual(capture[capture.index("-D") + 1], "plughw:1,0")
        self.assertEqual(capture[-1], "-")


class MicrophoneFilterTests(unittest.TestCase):
    def test_capture_configuration_includes_filter_settings(self):
        from media_microphone import capture_configuration
        config = '{"Microphone Gain Percent": 250, "Microphone High Pass Enabled": false, "Microphone High Pass Cutoff Hz": 60}'
        with patch("media_microphone.CONFIG_PATH") as config_path:
            config_path.read_text.return_value = config
            self.assertEqual(capture_configuration()[2:], (250, False, 60))

    def test_high_pass_removes_dc_and_subsonic_offset(self):
        high_pass = HighPassFilter(sample_rate=48000, cutoff_hz=100)
        first = high_pass.process(array("h", [12000] * 2400))
        second = high_pass.process(array("h", [12000] * 2400))

        self.assertLess(max(abs(value) for value in first), 2)
        self.assertLess(max(abs(value) for value in second[-500:]), 2)

    def test_high_pass_keeps_fast_voice_band_changes(self):
        high_pass = HighPassFilter(sample_rate=48000, cutoff_hz=100)
        source = array("h", [10000, -10000] * 100)
        filtered = high_pass.process(source)

        self.assertGreater(max(filtered), 9000)
        self.assertLess(min(filtered), -9000)

    def test_microphone_gain_scales_and_clips_pcm_samples(self):
        self.assertEqual(
            apply_gain(array("h", [-10000, 0, 10000]), 200).tolist(),
            [-20000, 0, 20000],
        )
        self.assertEqual(
            apply_gain(array("h", [-20000, 20000]), 400).tolist(),
            [-32768, 32767],
        )
        self.assertEqual(
            apply_gain(array("h", [-1000, 1000]), 800).tolist(),
            [-8000, 8000],
        )
        self.assertEqual(
            apply_gain(array("h", [-1000, 1000]), 3000).tolist(),
            [-30000, 30000],
        )


class ParkedEncoderTests(unittest.TestCase):
    def test_parked_encoder_uses_the_live_filter_and_rtp(self):
        from media_microphone import (audio_filter, encoder_command, parked_encoder_command,
                                      announce_sdp, OPUS_PAYLOAD_TYPE)
        filter_string = audio_filter(1, 4000, True, 100)
        live = encoder_command("rtsp://x", 1, 4000, True, 100)
        self.assertEqual(live[live.index("-af") + 1], filter_string)
        parked = parked_encoder_command(Path("/run/nexusentry/microphone.fifo"), filter_string, 18556)
        self.assertEqual(parked[parked.index("-i") + 1], str(Path("/run/nexusentry/microphone.fifo")))
        self.assertEqual(parked[parked.index("-af") + 1], filter_string)
        self.assertEqual(parked[parked.index("-payload_type") + 1], str(OPUS_PAYLOAD_TYPE))
        self.assertTrue(parked[-1].startswith("rtp://127.0.0.1:18556"))
        self.assertIn(f"a=rtpmap:{OPUS_PAYLOAD_TYPE} opus/48000/2".encode(), announce_sdp())

    def test_publish_parked_falls_back_without_parked_encoder(self):
        import tempfile
        import media_microphone
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(media_microphone, "PARK_LOCK", Path(directory) / "lock"), \
                patch.object(media_microphone, "PARK_FILTER", Path(directory) / "filter"), \
                patch.object(media_microphone, "PARK_FIFO", Path(directory) / "fifo"):
            self.assertFalse(media_microphone.publish_parked("rtsp://127.0.0.1:1/x", "f", "arecord", "hw"))
