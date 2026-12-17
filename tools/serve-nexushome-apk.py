"""Temporarily serve one signed APK to a device on the home LAN.

Usage: serve-nexushome-apk.py APK
Required environment: NEXUS_APK_HOSTNAME (public TLS name), NEXUS_APK_BIND (LAN IP to
listen on), NEXUS_APK_LAN (allowed client network, e.g. 192.0.2.0/24).
Optional: NEXUS_APK_TLS_DIR (directory containing domain.crt and domain.key).
"""
import os
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
from pathlib import Path
import secrets
import shutil
import ssl
import sys
import time

apk = Path(sys.argv[1]).resolve(strict=True)
port = 18443
hostname = os.environ["NEXUS_APK_HOSTNAME"]
bind_address = os.environ["NEXUS_APK_BIND"]
tls_dir = Path(os.environ.get("NEXUS_APK_TLS_DIR", "/home/admin/jarvis-local-tls/tls"))
download_path = f"/{secrets.token_urlsafe(24)}/{apk.name}"
lan = ip_network(os.environ["NEXUS_APK_LAN"])
lifetime = timedelta(hours=24)
deadline = time.monotonic() + lifetime.total_seconds()
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.minimum_version = ssl.TLSVersion.TLSv1_2
tls.load_cert_chain(str(tls_dir / "domain.crt"), str(tls_dir / "domain.key"))


class DownloadServer(ThreadingHTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        if ip_address(address[0]) not in lan:
            connection.close()
            raise PermissionError("Home LAN required")
        connection.settimeout(8)
        try:
            return tls.wrap_socket(connection, server_side=True), address
        except (OSError, ssl.SSLError):
            connection.close()
            raise


class Download(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.send_file(False)

    def do_GET(self):
        self.send_file(True)

    def send_file(self, body):
        if (time.monotonic() >= deadline or self.path != download_path
                or self.headers.get("Host") != f"{hostname}:{port}"):
            self.send_error(404)
            return
        with apk.open("rb") as data:
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Length", str(apk.stat().st_size))
            self.send_header("Content-Disposition", f'attachment; filename="{apk.name}"')
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if body:
                shutil.copyfileobj(data, self.wfile)

    def log_message(self, *_):
        pass


with DownloadServer((bind_address, port), Download) as server:
    server.timeout = 1
    print(f"https://{hostname}:{port}{download_path}", flush=True)
    print((datetime.now(timezone.utc) + lifetime).isoformat(timespec="minutes"), flush=True)
    while time.monotonic() < deadline:
        server.handle_request()
