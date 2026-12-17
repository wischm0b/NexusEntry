from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest, new as hmac_new
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
from html import escape
import json
from pathlib import Path
import re
import secrets
import ssl
from urllib.parse import urlparse, parse_qs

COOKIE_NAME = "__Host-NexusJarvisAccount"
TOKEN_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{43}$")
BRIDGE_PREFIX = "/jarvis-push/nexusentry"
BRIDGE_HEADER = "X-Jarvis-Bridge-Grant"


@dataclass(frozen=True)
class IdentitySession:
    token: str
    username: str
    user_id: str
    csrf_token: str
    administrator: bool
    policy: dict
    bridge: bool = False


class JarvisIdentity:
    def __init__(self, path: Path):
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            config = {}
        self.enabled = config.get("enabled") is True
        self.server = str(config.get("server", ""))
        self.fingerprint = str(config.get("fingerprint", "")).replace(":", "").upper()
        self._csrf_key = secrets.token_bytes(32)
        if self.enabled:
            parsed = urlparse(self.server)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
                raise ValueError("Jarvis identity requires an HTTPS server origin")
            if self.fingerprint and not re.fullmatch(r"[A-F0-9]{64}", self.fingerprint):
                raise ValueError("Invalid Jarvis certificate fingerprint")
            self._host = parsed.hostname
            self._port = parsed.port or 443
            self._tls_context = ssl.create_default_context()
            self._tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
            if self.fingerprint:
                self._tls_context.check_hostname = False
                self._tls_context.verify_mode = ssl.CERT_NONE

    def session_from_grant(self, grant: str, method: str, path: str) -> IdentitySession:
        if not self.enabled or not TOKEN_PATTERN.fullmatch(grant):
            raise PermissionError("Invalid bridge grant")
        if method not in {"GET", "POST"} or not path.startswith("/") or path.startswith("//") or len(path) > 8192:
            raise PermissionError("Invalid bridge target")
        result = self._request("nexus-bridge/consume", body={"grant": grant, "method": method, "path": path})
        user = result.get("user", {})
        csrf = result.get("csrfToken", "")
        if not isinstance(user, dict) or not isinstance(user.get("id"), str) or not user["id"].startswith("system.user."):
            raise PermissionError("Invalid bridge identity")
        if not isinstance(user.get("username"), str) or not user["username"] or not isinstance(user.get("policy", {}), dict):
            raise PermissionError("Invalid bridge policy")
        if not isinstance(csrf, str) or not (TOKEN_PATTERN.fullmatch(csrf) or re.fullmatch(r"[a-fA-F0-9]{64}", csrf)):
            raise PermissionError("Invalid bridge CSRF token")
        return IdentitySession("", user["username"], user["id"], csrf,
                               user.get("administrator") is True, user.get("policy", {}), True)

    @staticmethod
    def media_permitted(session: IdentitySession, target: str, method: str, stream_name: str) -> bool:
        if not (session.administrator or session.policy.get("nexusView") is True):
            return False
        parsed = urlparse(target)
        if parsed.scheme or parsed.netloc:
            return False
        assets = {"/webrtc.html", "/video-stream.js", "/video-rtc.js"}
        if parsed.path in assets:
            return method == "GET"
        if parsed.path not in {"/api/ws", "/api/webrtc", "/api/frame.jpeg"}:
            return False
        query = parse_qs(parsed.query, keep_blank_values=True)
        if set(query) - {"src", "media"}:
            return False
        if "media" in query:
            if len(query["media"]) != 1 or not query["media"][0]:
                return False
            if set(re.split(r"[+,\s]+", query["media"][0])) - {"video", "audio", "microphone"}:
                return False
        allowed_streams = {stream_name, stream_name + "_talk"}
        if query.get("src") not in [[name] for name in allowed_streams]:
            return False
        return method == "GET" or (method == "POST" and parsed.path == "/api/webrtc")

    def _request(self, route: str, token: str = "", body: dict | None = None) -> dict:
        if not self.enabled:
            raise PermissionError("Jarvis accounts are not configured")
        connection = HTTPSConnection(self._host, self._port, timeout=8, context=self._tls_context)
        try:
            connection.connect()
            if self.fingerprint:
                actual = sha256(connection.sock.getpeercert(binary_form=True)).hexdigest().upper()
                if not compare_digest(actual, self.fingerprint):
                    raise PermissionError("Jarvis server certificate has changed")
            headers = {"Content-Type": "application/json"}
            if token:
                if not TOKEN_PATTERN.fullmatch(token):
                    raise PermissionError("Invalid account credential")
                headers["Authorization"] = "Bearer " + token
            connection.request("POST" if body is not None else "GET", "/api/accounts/" + route,
                               body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            payload = response.read(65537)
            if len(payload) > 65536:
                raise PermissionError("Jarvis account response too large")
            result = json.loads(payload)
            if response.status != 200:
                raise PermissionError(result.get("err", {}).get("message", "Account request failed"))
            return result
        finally:
            connection.close()

    def session_from_cookie(self, header: str) -> IdentitySession | None:
        if not self.enabled:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(header)
        except Exception as exc:
            raise PermissionError("Invalid account cookie") from exc
        if COOKIE_NAME not in cookie:
            return None
        token = cookie[COOKIE_NAME].value
        result = self._request("me", token)
        if result.get("device", {}).get("application") != "nexusentry":
            raise PermissionError("This device is not paired to NexusEntry")
        user = result["user"]
        csrf = hmac_new(self._csrf_key, token.encode("ascii"), sha256).hexdigest()
        return IdentitySession(token, user["username"], user["id"], csrf, user.get("administrator") is True, user.get("policy", {}))

    @staticmethod
    def permitted(session: IdentitySession, path: str, method: str) -> bool:
        if session.bridge and path in {"/login", "/login.html", "/logout", "/account.html", "/account/pair"}:
            return False
        if path == "/logout":
            return method == "POST" and not session.bridge
        if path == "/open":
            return method == "POST" and (session.administrator or session.policy.get("nexusOpenDoor") is True)
        if path == "/call":
            return method == "POST" and (session.administrator or session.policy.get("nexusView") is True)
        if method == "GET" and path in {"/", "/video.html", "/api/status", "/api/auth/verify", "/api/call-preview", "/stream.mjpg", "/events", "/app.css", "/app.js", "/favicon.svg"}:
            return session.administrator or session.policy.get("nexusView") is True
        return session.administrator or session.policy.get("nexusManage") is True

    @staticmethod
    def expired_cookie() -> str:
        return f"{COOKIE_NAME}=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0"

    @staticmethod
    def page(error: str = "") -> bytes:
        return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<meta name='color-scheme' content='dark light'><title>NexusEntry Account</title>"
                "<style>body{font:16px system-ui;margin:0;padding:28px;background:Canvas;color:CanvasText}main{max-width:420px;margin:60px auto}"
                "h1{font-size:25px}label{display:block;margin:24px 0 8px}input,button{font:inherit;padding:12px;border:1px solid GrayText;border-radius:6px;box-sizing:border-box}input{width:100%}button{margin-top:20px}small{color:GrayText}p{color:#c53c51}</style></head>"
                "<body><main><h1>NexusEntry Account</h1><small>Mit einem NexusEntry-Pairingcode aus Jarvis Accounts anmelden.</small>"
                f"<p role='alert'>{escape(error)}</p><form action='/account/pair' method='post'>"
                "<label for='code'>Pairing code</label><input id='code' name='code' inputmode='numeric' pattern='[0-9 ]{8,12}' autocomplete='off' required>"
                "<button>Pair this browser</button></form></main></body></html>").encode("utf-8")

    def handle(self, handler, method: str, path: str, params: dict) -> bool:
        if path == "/account.html" and method == "GET":
            handler._bytes(self.page("" if self.enabled else "Jarvis accounts are not configured"), "text/html; charset=utf-8", cache="no-store")
            return True
        if path != "/account/pair" or method != "POST":
            return False
        origin = urlparse(handler.headers.get("Origin", ""))
        if origin.scheme != "https" or origin.netloc != handler.headers.get("Host"):
            handler._json({"message": "Pairing requires the NexusEntry HTTPS origin"}, status=403)
            return True
        try:
            result = self._request("pair", body={"code": handler._first(params, "code").replace(" ", ""), "appInstanceId": "nexus-browser-" + secrets.token_hex(12)})
            if result.get("application") != "nexusentry" or not TOKEN_PATTERN.fullmatch(result.get("token", "")):
                raise PermissionError("Create a NexusEntry pairing code in Jarvis Accounts")
            cookie = f"{COOKIE_NAME}={result['token']}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=31536000"
            handler._redirect("/index.html", headers={"Set-Cookie": cookie})
        except Exception as exc:
            handler._bytes(self.page(str(exc)), "text/html; charset=utf-8", cache="no-store", status=400)
        return True
