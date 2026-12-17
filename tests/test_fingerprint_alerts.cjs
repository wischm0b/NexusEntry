const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('deploy/iobroker-fingerprint-alerts.js', 'utf8');
const B = '0_userdata.0.NexusEntryFingerprint.';
async function fixture() {
    const states = new Map(), sent = [];
    let interval;
    const context = vm.createContext({
        Date, JSON, log: () => {},
        on: () => {},
        createStateAsync: async (id, val) => {if (!states.has(id)) states.set(id, {val});},
        getStateAsync: async id => states.get(id),
        setStateAsync: async (id, val, ack) => {
            states.set(id, {val, ack});
            if (id === 'jarvis-push.0.addNotification') sent.push(JSON.parse(val));
            assert.ok(!/POWER3|manualRestart|hardPower|doorOpener/.test(id));
        },
        setInterval: fn => { interval = fn; },
    });
    vm.runInContext(source, context);
    for (let i = 0; i < 30 && !interval; i++) await new Promise(r => setImmediate(r));
    assert.ok(interval);
    const fault = (id = 'one', kind = 'communication') => ({id, kind, message: 'UART timeout'});
    const health = faults => states.set('mqtt.0.NexusEntry.health.fingerprint', {val: JSON.stringify({faults})});
    const alive = val => states.set('system.adapter.jarvis-push.0.alive', {val});
    return {states, sent, check: interval, fault, health, alive};
}
test('fault pushes once; duplicates and rapid recurrences are suppressed', async () => {
    const f = await fixture(); f.alive(true); f.health([f.fault()]);
    await f.check(); await f.check();
    assert.equal(f.sent.length, 1);
    assert.equal(f.sent[0].to, 'alice');
    f.health([]); await f.check();
    f.health([f.fault('two')]); await f.check();
    assert.equal(f.sent.length, 1);
    f.health([f.fault('three', 'touch-without-image')]); await f.check();
    assert.equal(f.sent.length, 2);
});
test('push adapter outage queues persistently and delivers after recovery', async () => {
    const f = await fixture(); f.alive(false); f.health([f.fault()]);
    await f.check();
    assert.equal(f.sent.length, 0);
    assert.equal(JSON.parse(f.states.get(B + 'delivery').val).queue.length, 1);
    f.health([]); f.alive(true); await f.check(); await f.check();
    assert.equal(f.sent.length, 1);
    assert.equal(JSON.parse(f.states.get(B + 'delivery').val).queue.length, 0);
});
test('normal status produces no notification', async () => {
    const f = await fixture(); f.alive(true); f.health([]); await f.check();
    assert.equal(f.sent.length, 0);
});
test('a fault event is delivered even if the current status has already recovered', async () => {
    const f = await fixture(); f.alive(true); f.health([]);
    await f.check(JSON.stringify({faults: [f.fault()]}));
    assert.equal(f.sent.length, 1);
});
