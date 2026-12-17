import socket
import threading
import time
import unittest

from media_warmup import RtspWarmup


class FakeRtspServer:
    """Answers DESCRIBE/SETUP/PLAY like go2rtc, then streams a few bytes."""

    def __init__(self, describe_delay=0.0):
        self.describe_delay = describe_delay
        self.requests = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        conn, _ = self.server.accept()
        buffer = b""
        sdp = b"v=0\r\nm=audio 0 RTP/AVP 96\r\na=control:trackID=0\r\n"
        try:
            while True:
                while b"\r\n\r\n" not in buffer:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    buffer += chunk
                head, buffer = buffer.split(b"\r\n\r\n", 1)
                line = head.split(b"\r\n")[0].decode()
                self.requests.append(line)
                cseq = [l for l in head.split(b"\r\n") if l.startswith(b"CSeq")][0]
                if line.startswith("DESCRIBE"):
                    time.sleep(self.describe_delay)
                    conn.sendall(b"RTSP/1.0 200 OK\r\n" + cseq + b"\r\nContent-Type: application/sdp\r\n"
                                 + f"Content-Length: {len(sdp)}\r\n\r\n".encode() + sdp)
                elif line.startswith("SETUP"):
                    conn.sendall(b"RTSP/1.0 200 OK\r\n" + cseq + b"\r\nSession: abc;timeout=60\r\n\r\n")
                elif line.startswith("PLAY"):
                    conn.sendall(b"RTSP/1.0 200 OK\r\n" + cseq + b"\r\n\r\n" + b"$\x00\x00\x04data" * 10)
        except OSError:
            pass


class RtspWarmupTests(unittest.TestCase):
    def test_full_handshake_then_terminate(self):
        server = FakeRtspServer(describe_delay=0.2)
        url = f"rtsp://127.0.0.1:{server.port}/doorbell?audio"
        warmup = RtspWarmup(url, port=server.port, setup_timeout=5)
        for _ in range(100):
            if warmup.ready_after is not None or warmup.error:
                break
            time.sleep(0.02)
        self.assertEqual(warmup.error, "")
        self.assertGreaterEqual(warmup.ready_after, 0.2)
        self.assertIsNone(warmup.poll())
        self.assertEqual([r.split()[0] for r in server.requests], ["DESCRIBE", "SETUP", "PLAY"])
        self.assertIn("/trackID=0", server.requests[1])
        warmup.terminate()
        warmup.wait(3)
        self.assertEqual(warmup.poll(), 0)

    def test_unreachable_server_records_error_without_raising(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        warmup = RtspWarmup(f"rtsp://127.0.0.1:{port}/x", port=port, setup_timeout=1)
        warmup.wait(3)
        self.assertEqual(warmup.poll(), 0)
        self.assertTrue(warmup.error)
        self.assertIsNone(warmup.ready_after)


if __name__ == "__main__":
    unittest.main()
