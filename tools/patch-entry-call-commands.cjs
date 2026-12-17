// Add command freshness metadata without replacing other running adapter edits.
const fs = require('node:fs');
const target = '/opt/iobroker/node_modules/iobroker.jarvis-push/lib/jarvis.server.notifications.js';
let source = fs.readFileSync(target, 'utf8');
const original = 'user:String(fallback.recipientName||fallback.deviceName||"")';
const replacement = original + ',\n\t\t\t\trequestId:crypto.randomUUID(),\n\t\t\t\tissuedAt:Date.now()';
if (source.includes(replacement)) {
  console.log('Call command metadata already present');
  process.exit(0);
}
if (source.split(original).length !== 2) throw new Error('Adapter differs; no files changed');
source = source.replace(original, replacement);
new (require('node:vm').Script)(source, {filename: target});
const backup = target + '.before-call-commands-' + Date.now();
fs.copyFileSync(target, backup);
fs.writeFileSync(target, source);
console.log(JSON.stringify({updated: target, backup}));
