import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from jarvis_identity import COOKIE_NAME, IdentitySession, JarvisIdentity


class IdentityTests(unittest.TestCase):
    def identity(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "identity.json"
        path.write_text(json.dumps({"enabled": True, "server": "https://jarvis.local:8091"}))
        return JarvisIdentity(path)

    def test_missing_configuration_preserves_legacy_access(self):
        identity = JarvisIdentity(Path("/this/file/does/not/exist.json"))
        self.assertFalse(identity.enabled)
        self.assertIsNone(identity.session_from_cookie(""))

    def test_configuration_rejects_http_and_invalid_pin(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "identity.json"
            for config in ({"enabled": True, "server": "http://jarvis.local"},
                           {"enabled": True, "server": "https://jarvis.local", "fingerprint": "1234"}):
                path.write_text(json.dumps(config))
                with self.assertRaises(ValueError):
                    JarvisIdentity(path)

    def test_identity_and_rights_are_server_derived(self):
        identity = self.identity()
        identity._request = Mock(return_value={"device": {"application": "nexusentry"},
                                               "user": {"id": "system.user.alice", "username": "alice", "policy": {"nexusView": True}}})
        session = identity.session_from_cookie(f"{COOKIE_NAME}={'a' * 43}")
        self.assertEqual(session.username, "alice")
        self.assertTrue(identity.permitted(session, "/video.html", "GET"))
        self.assertFalse(identity.permitted(session, "/open", "POST"))
        self.assertFalse(identity.permitted(session, "/settings.html", "GET"))
        identity._request.assert_called_once_with("me", "a" * 43)

    def test_failed_or_cross_application_identity_never_falls_back(self):
        identity = self.identity()
        identity._request = Mock(side_effect=PermissionError("revoked"))
        with self.assertRaises(PermissionError):
            identity.session_from_cookie(f"{COOKIE_NAME}={'a' * 43}")
        identity._request = Mock(return_value={"device": {"application": "jarvis"}})
        with self.assertRaises(PermissionError):
            identity.session_from_cookie(f"{COOKIE_NAME}={'a' * 43}")

    def test_open_door_is_an_explicit_post_permission(self):
        session = IdentitySession("token", "alice", "system.user.alice", "csrf", False, {"nexusOpenDoor": True})
        self.assertTrue(JarvisIdentity.permitted(session, "/open", "POST"))
        self.assertFalse(JarvisIdentity.permitted(session, "/open", "GET"))
        self.assertFalse(JarvisIdentity.permitted(session, "/settings", "POST"))

    def test_pairing_requires_matching_https_origin(self):
        identity = self.identity()
        identity._request = Mock()
        handler = Mock(headers={"Origin": "https://evil.invalid", "Host": "nexusentry.local"})
        self.assertTrue(identity.handle(handler, "POST", "/account/pair", {"code": ["12345678"]}))
        handler._json.assert_called_once_with({"message": "Pairing requires the NexusEntry HTTPS origin"}, status=403)
        identity._request.assert_not_called()

    def test_pairing_cookie_is_secure_and_token_not_in_page(self):
        identity = self.identity()
        identity._request = Mock(return_value={"application": "nexusentry", "token": "a" * 43})
        handler = Mock(headers={"Origin": "https://nexusentry.local", "Host": "nexusentry.local"})
        handler._first.return_value = "1234 5678"
        identity.handle(handler, "POST", "/account/pair", {"code": ["1234 5678"]})
        cookie = handler._redirect.call_args.kwargs["headers"]["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)
        self.assertNotIn("a" * 43, identity.page().decode())

    def test_html_error_is_escaped(self):
        page = JarvisIdentity.page("<script>alert(1)</script>").decode()
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)


if __name__ == "__main__":
    unittest.main()
