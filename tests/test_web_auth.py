import tempfile
import unittest
from pathlib import Path

from web_auth import (
    AuthConfig,
    AuthManager,
    hash_password,
    load_auth_config,
    save_auth_config,
    verify_password,
)


class WebAuthTests(unittest.TestCase):
    def test_password_hash_round_trip(self):
        encoded = hash_password("ein-sehr-langes-testpasswort")
        self.assertTrue(verify_password("ein-sehr-langes-testpasswort", encoded))
        self.assertFalse(verify_password("falsches-passwort", encoded))
        self.assertNotIn("ein-sehr-langes-testpasswort", encoded)

    def test_auth_is_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = AuthManager(Path(directory) / "auth.json")
            self.assertFalse(manager.enabled)
            self.assertFalse(manager.console_enabled)

    def test_session_cookie_csrf_and_logout(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            save_auth_config(
                path,
                AuthConfig(
                    enabled=True,
                    username="admin",
                    password_hash=hash_password("ein-sehr-langes-testpasswort"),
                    console_enabled=True,
                ),
            )
            manager = AuthManager(path)
            session, error = manager.login(
                "admin", "ein-sehr-langes-testpasswort", "192.0.2.10"
            )
            self.assertEqual("", error)
            self.assertIsNotNone(session)
            cookie = manager.session_cookie(session)
            self.assertIn("Secure", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)
            self.assertIs(manager.session_from_cookie(cookie), session)
            self.assertTrue(manager.csrf_valid(session, session.csrf_token))
            self.assertFalse(manager.csrf_valid(session, "wrong"))
            manager.logout(session)
            self.assertIsNone(manager.session_from_cookie(cookie))

    def test_repeated_failures_are_throttled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            save_auth_config(
                path,
                AuthConfig(
                    enabled=True,
                    password_hash=hash_password("ein-sehr-langes-testpasswort"),
                ),
            )
            manager = AuthManager(path)
            for _ in range(5):
                session, _ = manager.login("admin", "wrong", "192.0.2.20")
                self.assertIsNone(session)
            session, error = manager.login(
                "admin", "ein-sehr-langes-testpasswort", "192.0.2.20"
            )
            self.assertIsNone(session)
            self.assertIn("Zu viele", error)

    def test_save_follows_persistent_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = root / "shared" / "auth.json"
            shared.parent.mkdir()
            current = root / "current"
            current.mkdir()
            link = current / "auth.json"
            try:
                link.symlink_to(shared)
            except OSError:
                self.skipTest("Symlinks stehen in dieser Windows-Sitzung nicht zur Verfügung")
            save_auth_config(link, AuthConfig(enabled=False, username="local-admin"))
            self.assertTrue(link.is_symlink())
            self.assertEqual("local-admin", load_auth_config(shared).username)


if __name__ == "__main__":
    unittest.main()
