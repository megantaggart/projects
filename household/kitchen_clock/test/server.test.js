import assert from 'node:assert/strict';
import test from 'node:test';
import { startServer } from '../src/server.js';

async function post(app, body, options = {}) {
  return fetch(`${app.url}/api/control`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ...options.headers }, body: JSON.stringify(body),
  });
}

test('local emulator serves the pixel UI and restores clock and brightness through its controls', async t => {
  const app = await startServer({ port: 0 });
  t.after(() => app.close());
  const html = await fetch(app.url);
  assert.equal(html.status, 200);
  assert.match(await html.text(), /id="panel"/);
  assert.match(html.headers.get('content-security-policy'), /default-src 'self'/);
  const state = () => fetch(`${app.url}/api/state`).then(response => response.json());
  const initial = await state();
  assert.equal(initial.source.state, 'demo');
  assert.equal(initial.panel.width, 96);
  assert.equal(initial.panel.height, 16);
  assert.equal((await post(app, { connected: false, lux: 0 })).status, 200);
  const disconnected = await state();
  assert.equal(disconnected.connected, false);
  assert.equal(disconnected.events[0].id, initial.events[0].id);
  assert.equal((await post(app, { scenario: 'spring' })).status, 200);
  assert.equal((await state()).local.date, '2026-03-29');
  assert.equal((await post(app, { connected: true })).status, 200);
  const reconnected = await state();
  assert.ok(reconnected.events[0].id > initial.events[0].id);
  assert.match(reconnected.panel.text, /^00:59:5[5-9]$/);
  assert.equal((await post(app, { lux: null })).status, 200);
  assert.equal((await state()).sensor.valid, false);
  assert.equal((await post(app, { scenario: 'live', lux: 100 })).status, 200);
  assert.equal((await state()).local.date, new Date().toLocaleDateString('en-CA', { timeZone: 'Europe/London' }));
});

test('emulator validates control requests and restricts static file access', async t => {
  const app = await startServer({ port: 0 });
  t.after(() => app.close());
  for (const invalid of [{ lux: -1 }, { lux: '100' }, { connected: 'yes' }, { scenario: 'unknown' }, { unexpected: 1 }, null]) {
    assert.equal((await post(app, invalid)).status, 400, JSON.stringify(invalid));
  }
  assert.equal((await post(app, { lux: 10 }, { headers: { Origin: 'http://example.invalid' } })).status, 403);
  assert.equal((await post(app, { lux: 10 }, { headers: { 'Content-Type': 'text/plain' } })).status, 403);
  assert.equal((await fetch(`${app.url}/config.local.json`)).status, 404);
  assert.equal((await fetch(`${app.url}/firmware/secrets.yaml`)).status, 404);
  assert.equal((await fetch(`${app.url}/app.js`)).status, 200);
});
