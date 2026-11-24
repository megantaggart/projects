import assert from 'node:assert/strict';
import test from 'node:test';
import { defaults } from '../src/config.js';
import { BrightnessController, ClockController, TimeSource, clockPackets, localParts } from '../src/clock.js';

test('London clock skips forward and repeats the correct hour at both 2026 DST changes', () => {
  const cases = [
    ['2026-03-29T00:59:59Z', '00:59:59', 0],
    ['2026-03-29T01:00:00Z', '02:00:00', 60],
    ['2026-10-25T00:59:59Z', '01:59:59', 60],
    ['2026-10-25T01:00:00Z', '01:00:00', 0],
  ];
  for (const [iso, text, offsetMinutes] of cases) {
    const local = localParts(Date.parse(iso));
    assert.equal(local.text, text, iso);
    assert.equal(local.offsetMinutes, offsetMinutes, iso);
  }
});

test('local midnight advances the date and uses 00 rather than 24', () => {
  const local = localParts(Date.parse('2026-06-30T23:00:00Z'));
  assert.equal(local.text, '00:00:00');
  assert.equal(local.date, '2026-07-01');
  assert.equal(local.weekday, 3);
  assert.equal(localParts(Date.parse('2026-11-22T00:00:00Z')).weekday, 7);
});

test('clock packets encode the local wall time and ISO weekday without applying DST twice', () => {
  const parts = localParts(Date.parse('2026-03-29T01:00:00Z'));
  const [time, clock] = clockPackets(parts, { ...defaults, clockStyle: 2, showDate: true });
  assert.deepEqual(time, [8, 0, 1, 128, 2, 0, 0, 0]);
  assert.deepEqual(clock, [11, 0, 6, 1, 2, 1, 1, 26, 3, 29, 7]);
  assert.throws(() => clockPackets({ ...parts, year: 2100 }), /2000 to 2099/);
});

test('NTP mode waits for the first sample, then holds over using monotonic elapsed time', () => {
  const source = new TimeSource({ demo: false, epochMs: 0, staleAfterMs: 10_000 });
  assert.equal(source.now(100), null);
  assert.equal(source.status(100).state, 'waiting');
  source.fail(new Error('not yet reachable'));
  assert.equal(source.status(200).state, 'waiting');
  const epochMs = Date.parse('2026-11-24T17:00:00Z');
  source.accept({ epochMs, monotonicMs: 500, stratum: 1 });
  assert.equal(source.now(1500), epochMs + 1000);
  assert.equal(source.status(1500).state, 'synchronised');
  source.fail(new Error('network down'));
  assert.equal(source.status(2500).state, 'holdover');
  assert.equal(source.now(2500), epochMs + 2000);
  source.accept({ epochMs: epochMs + 3000, monotonicMs: 3500, stratum: 1 });
  assert.equal(source.status(3500).state, 'synchronised');
  assert.equal(source.status(13_501).state, 'holdover');
  assert.equal(source.status(13_501).error, null);
  assert.equal(source.now(13_501), epochMs + 13_001);
});

test('demo source remains visibly identified as demo', () => {
  const source = new TimeSource({ demo: true, epochMs: 0, monotonicMs: 100 });
  assert.equal(source.now(1100), 1000);
  assert.equal(source.status(1100).mode, 'demo');
  assert.equal(source.status(1100).state, 'demo');
});

test('dimmer stays bounded, smooths room changes and holds the last valid reading when stale', () => {
  const dimmer = new BrightnessController(defaults);
  assert.equal(dimmer.update(0, 0), defaults.minBrightness);
  const firstBright = dimmer.update(500, 1000);
  assert.ok(firstBright > defaults.minBrightness && firstBright < defaults.maxBrightness);
  let settled;
  for (let mono = 2000; mono <= 60_000; mono += 1000) settled = dimmer.update(500, mono);
  assert.equal(settled, defaults.maxBrightness);
  assert.equal(dimmer.update(1_000_000, 61_000), defaults.maxBrightness);
  const held = dimmer.update(NaN, 62_000);
  assert.equal(held, defaults.maxBrightness);
  assert.equal(dimmer.stale, false);
  assert.equal(dimmer.update(-1, 77_000), held);
  assert.equal(dimmer.stale, true);
  assert.equal(dimmer.update(Infinity, 78_000), held);
});

test('dimmer suppresses redundant writes and enforces the configured minimum interval', () => {
  const dimmer = new BrightnessController(defaults);
  dimmer.update(0, 0);
  assert.equal(dimmer.shouldSend(0), true);
  dimmer.sent(0);
  dimmer.update(500, 1000);
  assert.equal(dimmer.shouldSend(1000), false);
  dimmer.update(500, 3000);
  assert.equal(dimmer.shouldSend(3000), true);
  dimmer.sent(3000);
  dimmer.update(500, 3000);
  assert.equal(dimmer.shouldSend(6000), false);
  assert.equal(dimmer.shouldSend(3001, true), true, 'reconnect restores brightness immediately');
});

test('controller never sends a clock based on an unsynchronised startup time', () => {
  const source = new TimeSource({ demo: false });
  const controller = new ClockController(source);
  controller.tick(0);
  assert.equal(controller.state(0).panel.text, '--:--:--');
  assert.equal(controller.events.filter(event => event.kind === 'clock').length, 0);
  source.accept({ epochMs: Date.parse('2026-11-24T17:00:00Z'), monotonicMs: 1000 });
  controller.tick(1000);
  assert.equal(controller.state(1000).panel.text, '17:00:00');
  assert.equal(controller.events.filter(event => event.kind === 'clock').length, 2);
});

test('disconnect suppresses commands and reconnect restores time and brightness', () => {
  const source = new TimeSource({ epochMs: Date.parse('2026-11-24T17:00:00Z'), monotonicMs: 0 });
  const controller = new ClockController(source);
  controller.tick(0);
  const sequence = controller.sequence;
  controller.setConnected(false);
  controller.lux = 0;
  controller.tick(10_000);
  assert.equal(controller.sequence, sequence);
  controller.setConnected(true);
  controller.tick(10_001);
  const restored = controller.events.filter(event => event.id > sequence);
  assert.equal(restored.filter(event => event.kind === 'brightness').length, 1);
  assert.equal(restored.filter(event => event.kind === 'clock').length, 2);
  assert.equal(controller.state(10_001).panel.text, '17:00:10');
});

test('controller corrects immediately on a date change or DST jump, before periodic sync', () => {
  for (const [start, expected] of [
    ['2026-11-24T23:59:59Z', '00:00:00'],
    ['2026-03-29T00:59:59Z', '02:00:00'],
    ['2026-10-25T00:59:59Z', '01:00:00'],
  ]) {
    const source = new TimeSource({ epochMs: Date.parse(start), monotonicMs: 0 });
    const controller = new ClockController(source);
    controller.tick(0);
    const sequence = controller.sequence;
    controller.tick(1000);
    assert.equal(controller.state(1000).panel.text, expected, start);
    assert.equal(controller.events.filter(event => event.id > sequence && event.kind === 'clock').length, 2, start);
  }
});
