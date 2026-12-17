// Signaling-only regression probe: no microphone, camera, or RTP audio is sent.
// Usage: node tools/probe-backchannel.cjs ws://127.0.0.1:19845/api/ws?src=doorbell_talk
const assert = require('node:assert/strict');
const endpoint = process.argv[2];
if (!endpoint) throw new Error('A WebSocket endpoint is required');
const socket = new WebSocket(endpoint);
let answered = false;
const deadline = setTimeout(() => finish(new Error('No SDP answer within 15 seconds')), 15000);
const sdp = [
  'v=0', 'o=- 123456789 2 IN IP4 127.0.0.1', 's=-', 't=0 0',
  'a=group:BUNDLE 0', 'a=msid-semantic: WMS probe',
  'm=audio 9 UDP/TLS/RTP/SAVPF 111 0 8', 'c=IN IP4 0.0.0.0',
  'a=rtcp:9 IN IP4 0.0.0.0', 'a=ice-ufrag:probe',
  'a=ice-pwd:probe-password-for-negotiation-only', 'a=ice-options:trickle',
  'a=fingerprint:sha-256 ' + Array(32).fill('00').join(':'),
  'a=setup:actpass', 'a=mid:0', 'a=sendonly', 'a=msid:probe audio', 'a=rtcp-mux',
  'a=rtpmap:111 opus/48000/2', 'a=fmtp:111 minptime=10;useinbandfec=1',
  'a=rtpmap:0 PCMU/8000', 'a=rtpmap:8 PCMA/8000',
  'a=ssrc:12345678 cname:probe', ''
].join('\r\n');
function finish(error) {
  clearTimeout(deadline);
  socket.close();
  if (error) { console.error(error.message); process.exitCode = 1; }
}
socket.addEventListener('open', () => socket.send(JSON.stringify({type: 'webrtc/offer', value: sdp})));
socket.addEventListener('error', () => finish(new Error('WebSocket connection failed')));
socket.addEventListener('message', event => {
  try {
    const message = JSON.parse(event.data);
    if (message.type === 'error') throw new Error(message.value);
    if (message.type !== 'webrtc/answer') return;
    assert.match(message.value, /a=rtpmap:0 PCMU\/8000/);
    assert.match(message.value, /a=recvonly/);
    answered = true;
    console.log('PASS: Pi accepted browser-like sendonly offer and negotiated PCMU/8000 recvonly.');
    finish();
  } catch (error) { finish(error); }
});
socket.addEventListener('close', () => {
  clearTimeout(deadline);
  if (!answered && process.exitCode !== 1) {
    console.error('Signaling closed without a matching answer');
    process.exitCode = 1;
  }
});
