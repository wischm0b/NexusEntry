const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname, '../deploy/iobroker-nexusentry-watchdog.js'), 'utf8').split('onStop(callback')[0];

async function scenario(options = {}) {
    const now = Date.now();
    const writes = [], timers = [], states = new Map([
        ['0_userdata.0.NexusEntryRecovery.enabled', {val: true, ack: false}],
        ['0_userdata.0.NexusEntryRecovery.lastReset', {val: options.lastReset || 0}],
        ['0_userdata.0.NexusEntryRecovery.attempts', {val: JSON.stringify(options.history || [])}],
        ['0_userdata.0.NexusEntryRecovery.pendingReset', {val: options.pendingReset || 0}],
        ['0_userdata.0.NexusEntryRecovery.pushQueue', {val: options.queue || '[]'}],
        ['system.adapter.jarvis-push.0.alive', {val: options.pushAlive !== false, ack: true}],
        ['system.adapter.mqtt.0.alive', {val: options.broker !== false, ack: true}],
        ['system.adapter.sonoff.0.alive', {val: true, ack: true}],
        ['relay.online', {val: true, ack: true}],
        ['sonoff.0.Schaltschrank_Relais_Neu.POWER3', {val: false, ack: true}],
    ]);
    const context = vm.createContext({require, Date: class extends Date { static now() { return now; } },
        getStateAsync: async id => states.get(id), log: () => {},
        setStateAsync: async (id, val, ack) => { writes.push({id, val, ack}); states.set(id, {val, ack}); },
        setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout: () => {},
        setInterval: () => {}, clearInterval: () => {},
    });
    vm.runInContext(code.replace('const started = Date.now();', 'const started = Date.now() - 700000;'), context);
    vm.runInContext(`CFG.requireHardwareAutoOff = ${options.requireHardware !== false}; CFG.hardwareAutoOffVerified = ${options.hardware !== false}; CFG.relayOnline = 'relay.online';
        lastHeartbeat = Date.now() - 700000; failedSince = Date.now() - 400000; failures = 5;
        httpHealth = async () => ${options.web === undefined ? 'false' : options.web};`, context);
    await vm.runInContext('check()', context);
    return {writes, timers, context, states, now};
}

(async () => {
    for (const options of [{web: true}, {web: null}, {broker: false}, {hardware: false},
        {lastReset: Date.now() - 60000}, {history: [Date.now() - 3600000, Date.now() - 7200000]}]) {
        const {writes} = await scenario(options);
        assert(!writes.some(w => w.id.endsWith('POWER3')), JSON.stringify(options));
    }
    const {writes, timers} = await scenario();
    const cut = writes.findIndex(w => w.id.endsWith('POWER3') && w.val === true);
    assert(cut > writes.findIndex(w => w.id.endsWith('lastReset')));
    assert.equal(timers.length, 1);
    await timers[0]();
    assert(writes.some(w => w.id.endsWith('POWER3') && w.val === false && w.ack === false));
    const restartPush = writes.find(w => w.id === 'jarvis-push.0.addNotification');
    assert.equal(JSON.parse(restartPush.val).to, 'alice');
    assert.equal(JSON.parse(restartPush.val).title, 'NexusEntry: Neustart forciert');
    const failed = await scenario({pendingReset: Date.now() - 700000, web: true, lastReset: Date.now()});
    // HTTP alone does not prove that the MQTT control connection recovered.
    assert(failed.writes.some(w => w.id === 'jarvis-push.0.addNotification' && JSON.parse(w.val).criticality === 'error'));
    await vm.runInContext('checkRecovery(Date.now(), true); flushPush()', failed.context);
    assert.equal(failed.writes.filter(w => w.id === 'jarvis-push.0.addNotification').length, 1);
    const recovered = await scenario({pendingReset: Date.now() - 100000, web: true});
    vm.runInContext('lastHeartbeat = Date.now()', recovered.context);
    await vm.runInContext('checkRecovery(Date.now(), true)', recovered.context);
    assert.equal(recovered.states.get('0_userdata.0.NexusEntryRecovery.pendingReset').val, 0);
    assert(!recovered.writes.some(w => w.id === 'jarvis-push.0.addNotification'));
    const offline = await scenario({pushAlive: false});
    assert(!offline.writes.some(w => w.id === 'jarvis-push.0.addNotification'));
    assert.equal(JSON.parse(offline.states.get('0_userdata.0.NexusEntryRecovery.pushQueue').val).length, 1);
    offline.states.set('system.adapter.jarvis-push.0.alive', {val: true, ack: true});
    await vm.runInContext('flushPush()', offline.context);
    assert.equal(offline.writes.filter(w => w.id === 'jarvis-push.0.addNotification').length, 1);
    const softwareOnly = await scenario({requireHardware: false, hardware: false});
    assert(softwareOnly.writes.some(w => w.id.endsWith('POWER3') && w.val === true));
    await softwareOnly.timers[0]();
    assert(softwareOnly.writes.some(w => w.id.endsWith('POWER3') && w.val === false));
    const echo = await scenario({web: true});
    for (const state of [{val: 'x', ack: true, ts: echo.now},
        {val: 'a'.repeat(32), ack: false, ts: echo.now},
        {val: 'a'.repeat(32), ack: true, ts: echo.now - 70000}]) {
        echo.context.event = {state};
        await vm.runInContext('replyToProbe(event)', echo.context);
    }
    assert(!echo.writes.some(w => w.id.endsWith('health.reply')));
    echo.context.event = {state: {val: 'b'.repeat(32), ack: true, ts: echo.now}};
    await vm.runInContext('replyToProbe(event)', echo.context);
    assert(echo.writes.some(w => w.id.endsWith('health.reply') && w.val === 'b'.repeat(32) && w.ack === false));
    const ring = await scenario({web: true});
    ring.context.event = {state: {ack: true, ts: ring.now, val: JSON.stringify({
        repeat: true, sequence: 'c'.repeat(32), time: Math.floor(ring.now / 1000), targetUsers: ['alice', 'bob']})}};
    await vm.runInContext('repeatedRing(event);', ring.context);
    await vm.runInContext('repeatedRing(event);', ring.context);
    const pushes = ring.writes.filter(w => w.id === 'jarvis-push.0.addNotification');
    assert.equal(pushes.length, 1);
    assert.deepEqual(JSON.parse(pushes[0].val).to, ['alice', 'bob']);
    console.log('ioBroker watchdog: reset limits, restart/failure pushes, recovery and offline queuing passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });
