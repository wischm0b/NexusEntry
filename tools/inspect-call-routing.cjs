// Read-only routing diagnostics. Never print FCM tokens or credentials.
const {dbConnect} = require('/opt/iobroker/node_modules/@iobroker/js-controller-cli/build/cjs/lib/setup/dbConnection.js');
(async () => {
  const {objects, states} = await new Promise(resolve => dbConnect(resolve));
  try {
    const tokenState = await states.getStateAsync('jarvis-push.0.clients.fcmTokens');
    const tokens = JSON.parse(tokenState && tokenState.val || '{}');
    console.log(JSON.stringify({devices: Object.values(tokens).map(device => ({
      recipientName: device.recipientName, deviceName: device.deviceName,
      model: device.model, appVersion: device.appVersion, registeredAt: device.ts,
    }))}, null, 2));
    for (const id of ['mqtt.0.NexusEntry.settings.state.jarvisUsers', 'mqtt.0.NexusEntry.call.event', 'mqtt.0.NexusEntry.call.command', 'jarvis-push.0.notificationAction']) {
      const state = await states.getStateAsync(id);
      console.log(JSON.stringify({id, val: state && state.val, ts: state && state.ts, ack: state && state.ack}));
    }
    const mqtt = await objects.getObjectAsync('system.adapter.mqtt.0');
    console.log(JSON.stringify({mqttNoRetain: mqtt.native.noRetain, mqttRetain: mqtt.native.retain}));
  } finally {
    await Promise.allSettled([objects.destroy(), states.destroy()]);
  }
  process.exit(0);
})().catch(error => {console.error(error); process.exit(1);});
