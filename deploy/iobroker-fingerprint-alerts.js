/* Observation only. No reset, shutdown, relay or door commands. */
const FP = {
    source: 'mqtt.0.NexusEntry.health.fingerprint',
    base: '0_userdata.0.NexusEntryFingerprint.',
    adapter: 'jarvis-push.0',
    recipient: 'alice', // eigenen NexusHome-Benutzer eintragen
    cooldownMs: 30 * 60 * 1000,
};
let fingerprintAlertBusy = false;
const fingerprintAlertPending = [];

async function fingerprintAlertsCheck(update) {
    if (typeof update === 'string') fingerprintAlertPending.push(update);
    if (fingerprintAlertBusy) return;
    fingerprintAlertBusy = true;
    try {
        const saved = await getStateAsync(FP.base + 'delivery');
        const delivery = JSON.parse(saved.val);
        const source = await getStateAsync(FP.source);
        if (source && typeof source.val === 'string') fingerprintAlertPending.push(source.val);
        while (fingerprintAlertPending.length) {
            const health = JSON.parse(fingerprintAlertPending.shift());
            if (!Array.isArray(health.faults)) throw Error('Ungültiger Sensorstatus');
            for (const fault of health.faults) {
                if (!fault || typeof fault.id !== 'string' || typeof fault.kind !== 'string'
                    || typeof fault.message !== 'string') continue;
                if (delivery.seen.includes(fault.id)) continue;
                delivery.seen.push(fault.id);
                const last = delivery.last[fault.kind] || 0;
                if (Date.now() - last < FP.cooldownMs) continue;
                delivery.last[fault.kind] = Date.now();
                delivery.queue.push({
                    tag: 'nexusentry-fingerprint-' + fault.id,
                    title: 'NexusEntry: Fingerabdrucksensor prüfen',
                    message: fault.message + ' Es wurde keine automatische Gegenmaßnahme ausgelöst.',
                    criticality: 'warning', to: FP.recipient, display: 'drawer',
                    ts: Date.now(), renotify: true,
                });
            }
            delivery.seen = delivery.seen.slice(-200);
            await setStateAsync(FP.base + 'status', health.faults.length
                ? health.faults.map(item => item.message).join('\n')
                : 'Keine Sensorstörung gemeldet', true);
        }
        // Persist the queue before handing notifications to the adapter.
        await setStateAsync(FP.base + 'delivery', JSON.stringify(delivery), true);
        const alive = await getStateAsync('system.adapter.' + FP.adapter + '.alive');
        if (alive && alive.val === true) {
            while (delivery.queue.length) {
                await setStateAsync(FP.adapter + '.addNotification', JSON.stringify(delivery.queue[0]), false);
                delivery.queue.shift();
                await setStateAsync(FP.base + 'delivery', JSON.stringify(delivery), true);
                await setStateAsync(FP.base + 'lastPush', Date.now(), true);
            }
        }
    } catch (error) {
        log('NexusEntry-Sensormeldung: ' + error, 'warn');
    } finally {
        fingerprintAlertBusy = false;
    }
}

async function fingerprintAlertsInit() {
    for (const [name, initial, type] of [
        ['delivery', JSON.stringify({seen: [], last: {}, queue: []}), 'string'],
        ['status', 'Warte auf Sensorstatus', 'string'], ['lastPush', 0, 'number'],
    ]) {
        await createStateAsync(FP.base + name, initial, false,
            {name: 'NexusEntry R503 · ' + name, type, read: true, write: false});
    }
    await fingerprintAlertsCheck();
    on({id: FP.source, change: 'ne'}, event => fingerprintAlertsCheck(event.state.val));
    setInterval(fingerprintAlertsCheck, 10000);
}
fingerprintAlertsInit().catch(error => log('NexusEntry-Sensormeldungen Start: ' + error, 'error'));
