from __future__ import annotations

from dataclasses import dataclass
import base64
from http.cookies import SimpleCookie
import hashlib
import json
from pathlib import Path
import re
import secrets
import threading
import time


COOKIE_NAME = "__Host-NexusEntrySession"
PASSWORD_SCHEME = "scrypt"
PASSWORD_N = 1 << 14
PASSWORD_R = 8
PASSWORD_P = 1
PASSWORD_LENGTH = 32
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


@dataclass(frozen=True)
class AuthConfig:
    enabled: bool = False
    username: str = "admin"
    password_hash: str = ""
    console_enabled: bool = False
    idle_timeout_minutes: int = 30
    absolute_timeout_hours: int = 8


@dataclass
class AuthSession:
    token: str
    username: str
    csrf_token: str
    created_at: float
    last_seen: float


def hash_password(password: str) -> str:
    if not 15 <= len(password) <= 256:
        raise ValueError("Das Passwort muss zwischen 15 und 256 Zeichen lang sein.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=PASSWORD_N,
        r=PASSWORD_R,
        p=PASSWORD_P,
        dklen=PASSWORD_LENGTH,
    )
    return "$".join(
        (
            PASSWORD_SCHEME,
            str(PASSWORD_N),
            str(PASSWORD_R),
            str(PASSWORD_P),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(derived).decode("ascii"),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_text, expected_text = encoded.split("$", 5)
        if scheme != PASSWORD_SCHEME:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = base64.urlsafe_b64decode(expected_text.encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
        return secrets.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def load_auth_config(path: Path) -> AuthConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return AuthConfig()
    return AuthConfig(
        enabled=bool(raw.get("enabled", False)),
        username=str(raw.get("username", "admin") or "admin"),
        password_hash=str(raw.get("passwordHash", "") or ""),
        console_enabled=bool(raw.get("consoleEnabled", False)),
        idle_timeout_minutes=max(5, min(240, int(raw.get("idleTimeoutMinutes", 30)))),
        absolute_timeout_hours=max(1, min(24, int(raw.get("absoluteTimeoutHours", 8)))),
    )


def save_auth_config(path: Path, config: AuthConfig) -> None:
    if not USERNAME_PATTERN.fullmatch(config.username):
        raise ValueError("Der Benutzername darf nur Buchstaben, Zahlen, Punkt, Minus und Unterstrich enthalten.")
    payload = {
        "enabled": config.enabled,
        "username": config.username,
        "passwordHash": config.password_hash,
        "consoleEnabled": config.console_enabled,
        "idleTimeoutMinutes": config.idle_timeout_minutes,
        "absoluteTimeoutHours": config.absolute_timeout_hours,
    }
    # Deployments link current/auth.json into the persistent shared directory.
    # Replacing the link itself would silently make the configuration
    # release-local, so write atomically to the link target instead.
    target = path.resolve(strict=False) if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        temporary.chmod(0o600)
    except OSError:
        pass
    temporary.replace(target)


class AuthManager:
    def __init__(self, path: Path):
        self.path = path
        self.config = load_auth_config(path)
        self._sessions: dict[str, AuthSession] = {}
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.RLock()

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def console_enabled(self) -> bool:
        return self.config.enabled and self.config.console_enabled

    def _prune(self, now: float) -> None:
        idle = self.config.idle_timeout_minutes * 60
        absolute = self.config.absolute_timeout_hours * 3600
        expired = [
            token
            for token, session in self._sessions.items()
            if now - session.last_seen > idle or now - session.created_at > absolute
        ]
        for token in expired:
            self._sessions.pop(token, None)
        for address, failures in list(self._failures.items()):
            recent = [stamp for stamp in failures if now - stamp < 300]
            if recent:
                self._failures[address] = recent
            else:
                self._failures.pop(address, None)

    def login(self, username: str, password: str, address: str) -> tuple[AuthSession | None, str]:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            failures = self._failures.get(address, [])
            if len(failures) >= 5:
                return None, "Zu viele fehlgeschlagene Anmeldungen. Bitte fünf Minuten warten."
            valid_user = secrets.compare_digest(str(username), self.config.username)
            valid_password = bool(self.config.password_hash) and verify_password(
                str(password), self.config.password_hash
            )
            if not (self.enabled and valid_user and valid_password):
                self._failures.setdefault(address, []).append(now)
                return None, "Benutzername oder Passwort ist falsch."
            self._failures.pop(address, None)
            session = AuthSession(
                token=secrets.token_urlsafe(32),
                username=self.config.username,
                csrf_token=secrets.token_urlsafe(32),
                created_at=now,
                last_seen=now,
            )
            self._sessions[session.token] = session
            return session, ""

    def session_from_cookie(self, cookie_header: str) -> AuthSession | None:
        if not self.enabled or not cookie_header:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header)
            token = cookie[COOKIE_NAME].value
        except (KeyError, AttributeError):
            return None
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            session = self._sessions.get(token)
            if session:
                session.last_seen = now
            return session

    def logout(self, session: AuthSession | None) -> None:
        if not session:
            return
        with self._lock:
            self._sessions.pop(session.token, None)

    @staticmethod
    def csrf_valid(session: AuthSession | None, supplied: str) -> bool:
        return bool(session and supplied and secrets.compare_digest(session.csrf_token, supplied))

    @staticmethod
    def session_cookie(session: AuthSession) -> str:
        return (
            f"{COOKIE_NAME}={session.token}; Path=/; Secure; HttpOnly; "
            "SameSite=Strict"
        )

    @staticmethod
    def expired_cookie() -> str:
        return (
            f"{COOKIE_NAME}=; Path=/; Secure; HttpOnly; SameSite=Strict; "
            "Max-Age=0"
        )
