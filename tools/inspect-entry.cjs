const {dbConnect} = require('/opt/iobroker/node_modules/@iobroker/js-controller-cli/build/cjs/lib/setup/dbConnection.js');
(async () => {
  const {objects, states} = await new Promise(resolve => dbConnect(resolve));
  try {
    const view = await objects.getObjectViewAsync('system', 'state', {startkey: 'mqtt.0.NexusEntry.', endkey: 'mqtt.0.NexusEntry.\u9999'});
    const ids = view.rows.filter(row => /\.(doorOpener|matchId|call\.event|door\.openRequested|door\.openEvent)$/.test(row.id));
    const result = await Promise.all(ids.map(async row => ({id: row.id, common: row.value.common, state: await states.getStateAsync(row.id)})));
    console.log(JSON.stringify(result, null, 2));
    const scripts = await objects.getObjectViewAsync('script', 'javascript', {});
    console.log(JSON.stringify(scripts.rows.filter(row => /NexusEntry|doorOpener|fingerprintDoorbell/.test(row.value.common.source || '')).map(row => ({id: row.id, enabled: row.value.common.enabled, name: row.value.common.name})), null, 2));
  } finally {
    await Promise.allSettled([objects.destroy(), states.destroy()]);
  }
  process.exit(0);
})().catch(error => {console.error(error); process.exit(1);});
