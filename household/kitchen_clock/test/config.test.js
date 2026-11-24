import assert from 'node:assert/strict';
import test from 'node:test';
import { defaults, validateConfig } from '../src/config.js';

test('configuration defaults target the local GPS server and UK local time', () => {
  const config = validateConfig({});
  assert.equal(config.ntpHost, 'pi-gps.home.arpa');
  assert.equal(config.ntpPort, 123);
  assert.equal(config.timeZone, 'Europe/London');
  assert.deepEqual(config, defaults);
  assert.notEqual(config, defaults);
});

test('configuration rejects unsafe ranges, misspellings and invalid timezones', () => {
  for (const input of [
    null, [], { ntpHostname: 'example.invalid' }, { ntpHost: ' ' }, { ntpPort: 0 },
    { port: 1.5 }, { ntpIntervalMs: 100 }, { smoothingSeconds: 0 },
    { minBrightness: 90, maxBrightness: 10 }, { brightnessDeadband: NaN },
    { clockStyle: 8 }, { showDate: 'false' }, { timeZone: 'Kitchen/London' },
  ]) assert.throws(() => validateConfig(input), undefined, JSON.stringify(input));
});
