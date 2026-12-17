import json
from http.server import ThreadingHTTPServer
from http.client import HTTPConnection
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from jarvis_identity import BRIDGE_HEADER, BRIDGE_PREFIX, IdentitySession, JarvisIdentity
from web_auth import AuthManager
from SettingsManager import AppSettings
from main import DoorbellHTTPHandler


class BridgeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        config = root / 'identity.json'
        config.write_text(json.dumps({'enabled': True, 'server': 'https://jarvis.local:8091'}))
        self.identity = JarvisIdentity(config)
        self.user = {'id': 'system.user.family', 'username': 'family', 'policy': {'nexusView': True}}
        self.identity._request = Mock(return_value={'user': self.user, 'csrfToken': 'c' * 64})
        self.app = SimpleNamespace(auth=AuthManager(root / 'auth.json'), jarvis_identity=self.identity,
            call=Mock(settings=AppSettings()), mqtt=Mock(), camera=Mock(active=True),
            controller=Mock(), status=Mock(), visitors=Mock())
        self.app.call._media_base_url.return_value = 'https://192.0.2.10:8443'
        self.app.call._base_url.return_value = 'https://192.0.2.10'
        self.app.call._webrtc_url.return_value = 'https://192.0.2.10:8443/webrtc.html?src=doorbell&media=video'
        self.app.call._talk_url.return_value = 'https://192.0.2.10:8443/webrtc.html?src=doorbell_talk&media=microphone'
        self.app.call.snapshot.return_value = {'state': 'answered', 'previewUrl': 'https://192.0.2.10/api/call-preview?callId=test',
                                               'mediaUrl': 'https://192.0.2.10:8443/webrtc.html?src=doorbell'}
        self.app.status.latest.return_value = {'message': 'Private diagnostic'}
        self.app.visitors.list_persons.return_value = []
        self.app.visitors.list_events.return_value = []
        self.app.visitors.render_event_cards.return_value = ''
        self.app.visitors.render_person_cards.return_value = ''
        self.app.mqtt.health.healthy.return_value = True
        class Handler(DoorbellHTTPHandler):
            app = self.app
            def log_message(self, *_):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method='GET', body='', headers=None, grant=True):
        values = dict(headers or {})
        if grant:
            values[BRIDGE_HEADER] = 'g' * 43
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        connection.request(method, path, body=body, headers=values)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_consume_binds_exact_query_and_method_and_accepts_hmac_csrf(self):
        session = self.identity.session_from_grant('g' * 43, 'POST', '/open?a=1&a=2')
        self.assertTrue(session.bridge)
        self.assertEqual(session.csrf_token, 'c' * 64)
        self.identity._request.assert_called_once_with('nexus-bridge/consume', body={'grant': 'g' * 43, 'method': 'POST', 'path': '/open?a=1&a=2'})

    def test_test_call_requires_configuration_permission_and_csrf(self):
        path = '/api/test-call'
        body = '_csrf=' + 'c' * 64
        self.assertEqual(self.request(path, 'POST', body, grant=False)[0], 401)
        self.assertEqual(self.request(path, 'POST', body)[0], 403)
        self.user['policy']['nexusManage'] = True
        self.assertEqual(self.request(path, 'POST')[0], 403)
        self.app.call.ring.assert_not_called()
        self.assertEqual(self.request(path, 'POST', body)[0], 201)
        self.app.call.ring.assert_called_once_with('test')

    def test_ended_call_image_is_still_authenticated_and_available(self):
        self.app.call.accepts.return_value = False
        self.app.visitors.frame_for_call.return_value = b'\xff\xd8saved\xff\xd9'
        status, _, body = self.request('/api/call-preview?callId=old')
        self.assertEqual(status, 200)
        self.assertEqual(body, b'\xff\xd8saved\xff\xd9')
        self.app.visitors.frame_for_call.assert_called_once_with('old', refresh=False)
        self.assertEqual(self.request('/api/call-preview?callId=old', grant=False)[0], 401)
        self.app.visitors.frame_for_call.return_value = None
        self.assertEqual(self.request('/api/call-preview?callId=missing')[0], 404)

    def test_live_frame_requires_an_authenticated_camera_viewer_and_the_configured_source(self):
        frame_path = '/api/frame.jpeg?src=doorbell'
        self.app.visitors.live_preview.return_value = b'\xff\xd8live\xff\xd9'
        self.assertEqual(self.request(frame_path, grant=False)[0], 401)
        self.assertEqual(self.request('/api/frame.jpeg?src=doorbell_talk')[0], 403)
        self.assertEqual(self.request(frame_path + '&media=video')[0], 403)
        self.app.visitors.live_preview.assert_not_called()
        status, headers, body = self.request(frame_path)
        self.assertEqual((status, headers['Content-Type'], headers['Cache-Control'], body),
                         (200, 'image/jpeg', 'no-store', b'\xff\xd8live\xff\xd9'))
        self.app.visitors.live_preview.return_value = None
        self.assertEqual(self.request(frame_path)[0], 204)
        self.user['policy'] = {'nexusManage': True}
        self.assertEqual(self.request(frame_path)[0], 403)

    def test_invalid_replayed_expired_and_backend_failure_fail_closed(self):
        self.identity._request.side_effect = PermissionError('expired/replayed')
        self.assertEqual(self.request('/api/status')[0], 401)
        self.app.call.snapshot.assert_not_called()
        self.identity._request.reset_mock()
        with self.assertRaises(PermissionError):
            self.identity.session_from_grant('bad', 'GET', '/api/status')
        self.identity._request.assert_not_called()

    def test_direct_access_requires_login_even_when_legacy_auth_disabled(self):
        self.assertEqual(self.request('/api/status', grant=False)[0], 401)
        self.assertEqual(self.request('/api/auth/verify', grant=False)[0], 401)
        self.assertEqual(self.request('/settings', 'POST', grant=False)[0], 303)
        self.assertEqual(self.request('/open', 'POST', grant=False)[0], 303)
        self.app.controller.open_door.assert_not_called()
        self.assertEqual(self.request('/api/health', grant=False)[0], 200)

    def test_view_only_root_redirect_and_prefix_urls(self):
        status, headers, _ = self.request('/index.html')
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], BRIDGE_PREFIX + '/video.html')
        status, headers, body = self.request('/api/status')
        self.assertEqual(status, 200)
        self.assertEqual(headers['X-Frame-Options'], 'SAMEORIGIN')
        call = json.loads(body)['call']
        self.assertTrue(call['mediaUrl'].startswith(BRIDGE_PREFIX + '/media/'))
        self.assertTrue(call['previewUrl'].startswith(BRIDGE_PREFIX + '/api/'))

    def test_view_page_has_scoped_assets_and_no_management_or_door_controls(self):
        with patch('main.FingerprintManager.getFingerListAsHtmlOptionList', return_value=''), patch('main.SettingsManager.getAppSettings', return_value=AppSettings()):
            status, _, body = self.request('/video.html')
        self.assertEqual(status, 200)
        html = body.decode()
        self.assertIn('content="' + BRIDGE_PREFIX + '"', html)
        self.assertIn('href="' + BRIDGE_PREFIX + '/app.css', html)
        self.assertIn(BRIDGE_PREFIX + '/media/webrtc.html', html)
        self.assertNotIn('/settings.html', html)
        self.assertNotIn('action="/open"', html)
        self.assertNotIn('Private diagnostic', html)

    def test_view_and_manage_do_not_imply_door_permission(self):
        for policy in ({'nexusView': True}, {'nexusManage': True}):
            self.user['policy'] = policy
            self.assertEqual(self.request('/open', 'POST', '_csrf=' + 'c' * 64)[0], 403)
        self.app.controller.open_door.assert_not_called()
        self.assertEqual(self.request('/api/visitors')[0], 200 if self.user['policy'].get('nexusManage') else 403)

    def test_door_permission_still_requires_csrf_and_get_cannot_open(self):
        self.user['policy']['nexusOpenDoor'] = True
        self.assertEqual(self.request('/open', 'POST')[0], 403)
        self.assertEqual(self.request('/open')[0], 403)
        status, headers, _ = self.request('/open', 'POST', '_csrf=' + 'c' * 64)
        self.assertEqual(status, 303)
        self.app.controller.open_door.assert_called_once()
        self.assertEqual(headers['Location'], BRIDGE_PREFIX + '/video.html')

    def test_call_cannot_spoof_user_or_open_door(self):
        self.assertEqual(self.request('/call', 'POST', 'action=openDoor&_csrf=' + 'c' * 64)[0], 403)
        self.assertEqual(self.request('/call', 'POST', 'action=answer&user=admin&_csrf=' + 'c' * 64)[0], 303)
        self.app.call.command.assert_called_once_with('answer', 'family')

    def test_media_auth_consumes_original_target_and_denies_go2rtc_admin_sources(self):
        headers = {'X-Nexus-Media-Auth': '1', 'X-Forwarded-Uri': '/api/ws?src=doorbell&media=video', 'X-Forwarded-Method': 'GET'}
        self.assertEqual(self.request('/api/auth/verify', headers=headers)[0], 204)
        self.identity._request.assert_called_with('nexus-bridge/consume', body={'grant': 'g' * 43, 'method': 'GET', 'path': headers['X-Forwarded-Uri']})
        for target in ['/api/streams?src=doorbell', '/api/ws?src=exec:evil', '/api/ws?src=doorbell&src=doorbell_talk',
                       '/api/ws?src=doorbell&dst=exec:evil', '/api/ws?src=doorbell&media=display']:
            headers['X-Forwarded-Uri'] = target
            self.assertEqual(self.request('/api/auth/verify', headers=headers)[0], 403)

    def test_media_requires_view_and_no_authentication_pages_in_bridge(self):
        session = IdentitySession('', 'family', 'system.user.family', 'c' * 64, False, {'nexusManage': True}, True)
        self.assertFalse(self.identity.media_permitted(session, '/api/ws?src=doorbell', 'GET', 'doorbell'))
        self.assertFalse(self.identity.permitted(session, '/account/pair', 'POST'))
        self.assertFalse(self.identity.permitted(session, '/login', 'POST'))

    def test_relay_hardware_test_cannot_bypass_separate_door_permission(self):
        self.user['policy'] = {'nexusManage': True}
        self.assertEqual(self.request('/api/hardware-test', 'POST', 'device=relay&_csrf=' + 'c' * 64)[0], 403)
        self.app.controller.run_hardware_test.assert_not_called()


if __name__ == '__main__':
    unittest.main()
