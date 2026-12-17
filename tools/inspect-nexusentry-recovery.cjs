// Read-only inventory for setting up the NexusEntry power-reset watchdog.
const {dbConnect} = require('/opt/iobroker/node_modules/@iobroker/js-controller-cli/build/cjs/lib/setup/dbConnection.js');
(async () => {
    const {objects, states} = await new Promise(resolve => dbConnect(resolve));
    try {
        const device = await objects.getObjectViewAsync('system', 'state', {
            startkey: 'sonoff.0.Schaltschrank_Relais_Neu.',
            endkey: 'sonoff.0.Schaltschrank_Relais_Neu.\u9999',
        });
        const ids = device.rows.filter(row => /POWER3|alive|online|connection|LWT/i.test(row.id)).map(row => row.id);
        ids.push('system.adapter.mqtt.0.alive', 'system.adapter.sonoff.0.alive',
            'system.adapter.javascript.0.alive', 'mqtt.0.NexusEntry.health.heartbeat',
            '0_userdata.0.NexusEntryRecovery.enabled', '0_userdata.0.NexusEntryRecovery.status');
        console.log(JSON.stringify(await Promise.all(ids.map(async id => ({
            id, common: (await objects.getObjectAsync(id))?.common, state: await states.getStateAsync(id),
        }))), null, 2));
        const scripts = await objects.getObjectViewAsync('script', 'javascript', {});
        console.log(JSON.stringify(scripts.rows.filter(row => /NexusEntryRecovery|Schaltschrank_Relais_Neu\.POWER3/.test(row.value.common?.source || '')).map(row => ({
            id: row.id, enabled: row.value.common.enabled, engine: row.value.common.engine,
        })), null, 2));
    } finally {
        await Promise.allSettled([objects.destroy(), states.destroy()]);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
