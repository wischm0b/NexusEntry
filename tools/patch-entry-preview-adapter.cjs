// Add only the visitor-preview field to the running adapter; preserve other edits.
const fs = require('node:fs');
const target = '/opt/iobroker/node_modules/iobroker.jarvis-push/lib/jarvis.server.notifications.js';
let source = fs.readFileSync(target, 'utf8');
if (source.includes('previewUrl:String(call.previewUrl||"")') && source.includes('previewUrl:String(notification.previewUrl||"")')) {
  console.log('Preview fields already present');
  process.exit(0);
}
const callPattern = /(\t*)mediaUrl:String\(call\.mediaUrl\|\|call\.webrtcUrl\|\|""\),/g;
const fcmPattern = /(\t*)mediaUrl:String\(notification\.mediaUrl\|\|""\),/g;
if ([...source.matchAll(callPattern)].length !== 2 || [...source.matchAll(fcmPattern)].length !== 1) {
  throw new Error('Adapter source differs; no files changed');
}
source = source.replace(callPattern, '$&\n$1previewUrl:String(call.previewUrl||""),')
  .replace(fcmPattern, '$&\n$1previewUrl:String(notification.previewUrl||""),');
new (require('node:vm').Script)(source, {filename: target});
const backup = target + '.before-entry-preview-' + Date.now();
fs.copyFileSync(target, backup);
fs.writeFileSync(target, source);
console.log(JSON.stringify({updated: target, backup}));
