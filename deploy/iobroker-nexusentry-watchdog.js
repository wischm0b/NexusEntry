/* Paste as ONE regular ioBroker JavaScript script. See connection-recovery.md.
 * Automatic reset authorized by the owner. Never run multiple copies.
 */
const CFG = {
    power: 'sonoff.0.Schaltschrank_Relais_Neu.POWER3',
    heartbeat: 'mqtt.0.NexusEntry.health.heartbeat',
    probe: 'mqtt.0.NexusEntry.health.probe',
    reply: 'mqtt.0.NexusEntry.health.reply',
    ringEvent: 'mqtt.0.NexusEntry.ring.event',
    url: 'https://192.0.2.10/api/health', // Adresse des NexusEntry-Pi eintragen
    // Import the Pi's public Caddy root certificate into the ioBroker host.
    caFile: '',
    caPem: "-----BEGIN CERTIFICATE-----\nMIIBpDCCAUqgAwIBAgIRAK3S9Cgat6T8bG5O0zeB29cwCgYIKoZIzj0EAwIwMDEu\nMCwGA1UEAxMlQ2FkZHkgTG9jYWwgQXV0aG9yaXR5IC0gMjAyNiBFQ0MgUm9vdDAe\nFw0yNjA4MDcxNjM2NTFaFw0zNjA2MTUxNjM2NTFaMDAxLjAsBgNVBAMTJUNhZGR5\nIExvY2FsIEF1dGhvcml0eSAtIDIwMjYgRUNDIFJvb3QwWTATBgcqhkjOPQIBBggq\nhkjOPQMBBwNCAAT+eKmuh2TQEYS5mwX86tVks6ZZFVj4kg7DsDAHquhTH5dl5V/X\nmDKylUi6bvo1737R85bDQRnFQ+09+prOHlWno0UwQzAOBgNVHQ8BAf8EBAMCAQYw\nEgYDVR0TAQH/BAgwBgEB/wIBATAdBgNVHQ4EFgQUU9IYFWTiUi/U7xOmGA9uGV1J\nKoQwCgYIKoZIzj0EAwIDSAAwRQIhAPabq+nJO0YC5lbMPuih2OB4Ip6hp1joZedd\nhxlCYy1hAiBajvUH2SBRnsKpGGwr0h7OPTcGPZBtkhYPWILaD0Ps2A==\n-----END CERTIFICATE-----\n", // PUBLIC certificate; no private key
    // Owner accepts a software-only five-second pulse; device auto-off optional.
    requireHardwareAutoOff: false,
    hardwareAutoOffVerified: false,
    // Set to the Sonoff's actual online/LWT BOOLEAN state (true = online).
    relayOnline: 'sonoff.0.Schaltschrank_Relais_Neu.alive',
    staleMs: 180000,
    failureMs: 300000,
    bootMs: 600000,
    cooldownMs: 1800000,
    pulseMs: 5000,
    recoveryMs: 600000,
    pushAdapter: 'jarvis-push.0',
    pushRecipient: 'alice', // eigenen NexusHome-Benutzer eintragen
};
const BASE = '0_userdata.0.NexusEntryRecovery.';
const https = require('node:https');
const fs = require('node:fs');
const started = Date.now();
let lastHeartbeat = 0, sequence = '', failedSince = 0, failures = 0;
let busy = false, stopping = false, timer, pulseTimer, pushBusy = false;
let pushTail = Promise.resolve();
function withPushLock(action) {
    const task = pushTail.then(action);
    pushTail = task.catch(() => {});
    return task;
}

async function enqueuePush(kind, at, title, message, criticality = 'warning', recipients = CFG.pushRecipient) {
    return withPushLock(async () => {
    const saved = await getStateAsync(BASE + 'pushQueue');
    const pending = JSON.parse(saved.val);
    if (!Array.isArray(pending)) throw new Error('Ungültige Push-Warteschlange');
    const tag = 'nexusentry-' + kind + '-' + at;
    if (!pending.some(item => item.tag === tag)) {
        pending.push({tag, title, message, criticality, to: recipients,
            display: 'drawer', ts: Date.now(), renotify: true});
        await setStateAsync(BASE + 'pushQueue', JSON.stringify(pending), true);
    }
    });
}

async function flushPush() {
    if (pushBusy || stopping) return;
    pushBusy = true;
    try {
        await withPushLock(async () => {
        if (!await stateTrue('system.adapter.' + CFG.pushAdapter + '.alive')) return;
        const saved = await getStateAsync(BASE + 'pushQueue');
        const pending = JSON.parse(saved.val);
        while (pending.length && !stopping) {
            const notification = pending[0];
            await setStateAsync(CFG.pushAdapter + '.addNotification', JSON.stringify(notification), false);
            pending.shift();
            await setStateAsync(BASE + 'pushQueue', JSON.stringify(pending), true);
            await setStateAsync(BASE + 'pushStatus', 'An Jarvis übergeben: ' + notification.title, true);
        }
        });
    } catch (error) {
        log('NexusEntry-Push: ' + error, 'error');
    } finally { pushBusy = false; }
}

async function checkRecovery(now, web) {
    const saved = await getStateAsync(BASE + 'pendingReset');
    const at = saved.val;
    if (!at) return;
    if (!Number.isFinite(at) || at < 0 || at > now) throw new Error('Ungültige Wiederanlaufzeit');
    if (web === true && lastHeartbeat > at && now - lastHeartbeat < CFG.staleMs) {
        await setStateAsync(BASE + 'pendingReset', 0, true);
        return;
    }
    if (now - at >= CFG.recoveryMs) {
        await enqueuePush('failed', at, 'NexusEntry: Neustart ohne Erfolg',
            'NexusEntry ist zehn Minuten nach dem forcierten Stromreset nicht vollständig erreichbar. HTTPS und MQTT sind nicht beide wieder verfügbar. Bitte Gerät und Netzwerk prüfen.', 'error');
        await setStateAsync(BASE + 'pendingReset', 0, true);
    }
}

function resetAllowed(now, lastReset, history) {
    return now >= lastReset && now - lastReset >= CFG.cooldownMs &&
        history.filter(t => now - t < 86400000).length < 2;
}

function httpHealth() {
    return new Promise(resolve => {
        if (!CFG.caPem && !CFG.caFile) return resolve(null); // unknown cannot authorize a reset
        let ca;
        try { ca = CFG.caPem || fs.readFileSync(CFG.caFile); } catch (_) { return resolve(null); }
        let settled = false;
        const finish = result => { if (!settled) { settled = true; resolve(result); } };
        const req = https.get(CFG.url, {ca, timeout: 4000}, res => {
            let body = '';
            res.on('data', chunk => {
                body += chunk;
                if (body.length > 4096) { finish(null); req.destroy(); }
            });
            res.on('end', () => {
                if (res.statusCode >= 500) return finish(false);
                try {
                    const data = JSON.parse(body);
                    finish(res.statusCode === 200 && data.product === 'NexusEntry' && data.ok === true ? true : null);
                } catch (_) { finish(null); }
            });
            res.on('error', () => finish(null));
        });
        req.on('timeout', () => { finish(false); req.destroy(); });
        req.on('error', error => finish(['ECONNREFUSED', 'ETIMEDOUT', 'EHOSTUNREACH', 'ENETUNREACH', 'ECONNRESET'].includes(error.code) ? false : null));
    });
}

async function stateTrue(id) {
    const state = id && await getStateAsync(id);
    return !!state && state.val === true && state.ack === true;
}

async function restorePower() {
    await setStateAsync(CFG.power, false, false);
}

async function replyToProbe(event) {
    const state = event.state;
    // Explicit round trip works even when the MQTT adapter suppresses ack=true
    // client messages. Never mirror arbitrary topics or actuator commands.
    if (!state || state.ack !== true || typeof state.val !== 'string' ||
        !/^[a-f0-9]{32}$/.test(state.val) || Math.abs(Date.now() - state.ts) > 60000) return;
    await setStateAsync(CFG.reply, state.val, false);
}

async function repeatedRing(event) {
    const state = event.state;
    if (!state || state.ack !== true || Math.abs(Date.now() - state.ts) > 30000) return;
    const ring = typeof state.val === 'string' ? JSON.parse(state.val) : state.val;
    if (!ring || ring.repeat !== true || !/^[a-f0-9]{32}$/.test(ring.sequence) ||
        !Number.isFinite(ring.time) || Math.abs(Date.now() - ring.time * 1000) > 30000 || !Array.isArray(ring.targetUsers) ||
        !ring.targetUsers.length || !ring.targetUsers.every(name => typeof name === 'string' && name.trim())) return;
    const previous = await getStateAsync(BASE + 'lastRingEvent');
    if (previous && previous.val === ring.sequence) return;
    await enqueuePush('ring', ring.sequence, 'NexusEntry: Erneutes Klingeln',
        'An der Haustür wurde erneut geklingelt. Der laufende Anruf bleibt bestehen.', 'info', ring.targetUsers);
    await setStateAsync(BASE + 'lastRingEvent', ring.sequence, true);
    await flushPush();
}

async function check() {
    if (busy || stopping) return;
    busy = true;
    try {
        const now = Date.now();
        const web = await httpHealth();
        await checkRecovery(now, web);
        await flushPush();
        if (web !== false || now - lastHeartbeat < CFG.staleMs) {
            failedSince = 0; failures = 0;
            await setStateAsync(BASE + 'status', web === null ? 'HTTPS-Prüfung nicht eingerichtet/unklar' : 'Erreichbar', true);
            return;
        }
        if (!failedSince) failedSince = now;
        failures++;
        if (!lastHeartbeat || now - started < CFG.bootMs || failures < 3 || now - failedSince < CFG.failureMs) return;
        const enabled = await getStateAsync(BASE + 'enabled');
        if (!enabled || enabled.val !== true ||
            (CFG.requireHardwareAutoOff && !CFG.hardwareAutoOffVerified) || !CFG.relayOnline) {
            await setStateAsync(BASE + 'status', 'MQTT und HTTPS ausgefallen; Stromreset gesperrt (Beobachtung)', true);
            return;
        }
        if (!await stateTrue('system.adapter.mqtt.0.alive') ||
            !await stateTrue('system.adapter.sonoff.0.alive') || !await stateTrue(CFG.relayOnline)) return;
        const power = await getStateAsync(CFG.power);
        if (!power || power.val !== false || power.ack !== true) return;
        const saved = await getStateAsync(BASE + 'attempts');
        const history = JSON.parse(saved.val);
        if (!Array.isArray(history) || !history.every(t => Number.isFinite(t) && t > 0 && t <= now)) throw new Error('Ungültige Reset-Historie');
        const previous = await getStateAsync(BASE + 'lastReset');
        if (!resetAllowed(now, previous.val, history) || stopping) return;
        // Persist limits before the physical action; restart cannot clear the lock.
        await setStateAsync(BASE + 'attempts', JSON.stringify([...history.filter(t => now - t < 86400000), now]), true);
        await setStateAsync(BASE + 'lastReset', now, true);
        if (stopping) return;
        // Schedule restoration BEFORE the OFF command.
        pulseTimer = setTimeout(() => {
            pulseTimer = undefined;
            return restorePower().catch(async error => {
                log(String(error), 'error');
                await enqueuePush('power-failed', now, 'NexusEntry: Stromrückkehr fehlgeschlagen',
                    'Der Watchdog konnte POWER3 nicht auf false zurückschalten. Bitte die Stromversorgung von NexusEntry sofort prüfen.', 'error');
                await flushPush();
            });
        }, CFG.pulseMs);
        await setStateAsync(BASE + 'pendingReset', now, true);
        await setStateAsync(CFG.power, true, false);
        await enqueuePush('restart', now, 'NexusEntry: Neustart forciert',
            'NexusEntry war über MQTT und HTTPS nicht erreichbar. Der Watchdog hat die Stromversorgung für fünf Sekunden abgeschaltet, um einen Neustart zu forcieren. Der Wiederanlauf wird überwacht.');
        await flushPush();
        await setStateAsync(BASE + 'status', 'Stromreset ausgelöst; 30 Minuten Sperre', true);
        log('NexusEntry: fünf Sekunden Stromabschaltung, maximal zwei Versuche pro 24 Stunden.', 'warn');
    } catch (error) {
        log('NexusEntry-Watchdog: ' + error, 'error');
    } finally { busy = false; }
}

async function init() {
    for (const [name, value, type, write] of [
        ['enabled', true, 'boolean', true], ['lastReset', 0, 'number', false],
        ['attempts', '[]', 'string', false], ['status', 'Startwartezeit', 'string', false],
        ['pendingReset', 0, 'number', false], ['pushQueue', '[]', 'string', false],
        ['pushStatus', 'Noch keine Meldung', 'string', false], ['testNotification', false, 'boolean', true],
        ['lastRingEvent', '', 'string', false],
    ]) {
        await createStateAsync(BASE + name, value, false, {name: 'NexusEntry ' + name, type, read: true, write});
    }
    // The MQTT subscription creates its own reply state in mqtt.0.
    on({id: CFG.probe, change: 'any', ack: true}, event => {
        replyToProbe(event).catch(error => log('NexusEntry-Health-Antwort: ' + error, 'error'));
    });
    on({id: CFG.ringEvent, change: 'any', ack: true}, event => {
        repeatedRing(event).catch(error => log('NexusEntry-Klingelmeldung: ' + error, 'error'));
    });
    on({id: CFG.heartbeat, change: 'any'}, event => {
        try {
            const data = typeof event.state.val === 'string' ? JSON.parse(event.state.val) : event.state.val;
            if (event.state.ack && data && typeof data.sequence === 'string' && data.sequence !== sequence &&
                Math.abs(Date.now() - data.time * 1000) < 60000) {
                sequence = data.sequence; lastHeartbeat = Date.now();
            }
        } catch (_) { /* malformed heartbeat does not prove liveness */ }
    });
    on({id: BASE + 'testNotification', change: 'any', ack: false}, async event => {
        if (event.state.val !== true) return;
        try {
            await setStateAsync(BASE + 'testNotification', false, true);
            await enqueuePush('test', Date.now(), 'NexusEntry: Push-Test',
                'Testnachricht an ' + CFG.pushRecipient + ': Die Pushmeldungen des NexusEntry-Watchdogs sind eingerichtet. Dies ist nur ein Nachrichtentest; es wurde kein Neustart ausgelöst.', 'info');
            await flushPush();
        } catch (error) { log('NexusEntry-Push-Test: ' + error, 'error'); }
    });
    if (!stopping) timer = setInterval(check, 30000);
}

onStop(callback => {
    stopping = true;
    clearInterval(timer);
    if (pulseTimer) {
        clearTimeout(pulseTimer);
        restorePower().then(callback, error => { log(String(error), 'error'); callback(); });
    } else callback();
}, 5000);
init().catch(error => log('NexusEntry-Watchdog Start: ' + error, 'error'));
