'use strict';
// Executes the actual wall script with a tiny synthetic DOM. No browser/network.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../alarm-wall/static/app.js'), 'utf8');

function element() {
  const classes = new Set();
  return {textContent: '', dataset: {}, disabled: false, children: [], attributes: {},
    classList: {add: value => classes.add(value), remove: value => classes.delete(value), contains: value => classes.has(value)},
    append(...values) { this.children.push(...values); }, replaceChildren(...values) { this.children = values; },
    setAttribute(name, value) { this.attributes[name] = value; }, addEventListener() {}};
}

async function run() {
  let now = 1000000;
  let fail = false;
  let data = {generated_at: 1000, state: 'healthy', fresh: true,
    counts: {critical: 0, warning: 0, unknown: 0}, sources: {fresh: 1, total: 1},
    problems: [], hosts: ['synthetic-worker'], coverage_note: 'Synthetic only'};
  const nodes = new Map();
  const intervals = new Map();
  const body = element();
  const document = {body, hidden: false, getElementById(id) {if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id);},
    querySelectorAll: () => [], createElement: element, createTextNode: value => ({textContent: value}), addEventListener() {}};
  class ClockDate extends Date {static now() {return now;}}
  const context = vm.createContext({document, Date: ClockDate, Intl, AbortSignal,
    fetch: async () => {if (fail) throw new Error('synthetic offline'); return {ok: true, json: async () => data};},
    setInterval: (callback, period) => {intervals.set(period, callback);}, console});
  vm.runInContext(source, context);
  await new Promise(setImmediate);
  assert.equal(body.dataset.state, 'healthy');

  now += 16000; intervals.get(1000)();
  assert.equal(body.dataset.state, 'unknown', 'stale client must never stay green');
  assert.ok(body.classList.contains('stale'));
  assert.equal(nodes.get('source-count').textContent, '—');

  data = {...data, generated_at: now / 1000};
  await vm.runInContext('refresh()', context);
  assert.equal(body.dataset.state, 'healthy', 'fresh recovery can restore green');
  fail = true; await vm.runInContext('refresh()', context);
  assert.equal(body.dataset.state, 'unknown', 'failed fetch immediately removes green');

  fail = false; data = {...data, fresh: false};
  await vm.runInContext('refresh()', context);
  assert.equal(body.dataset.state, 'unknown', 'inconsistent backend healthy flag must not override missing freshness');

  data = {...data, fresh: true, state: 'critical', counts: {critical: 1, warning: 0, unknown: 0},
    problems: [{id: 'synthetic-critical', severity: 'critical', state: 'firing', title: 'Synthetic failure', node: 'synthetic-worker', source: 'VPN', since: 0}]};
  await vm.runInContext('refresh()', context);
  assert.equal(body.dataset.state, 'critical');
  assert.equal(nodes.get('critical-count').textContent, 1);
  console.log('Alarm wall frontend: stale, disconnect, recovery, inconsistent status and critical-state checks passed.');
}
run().catch(error => {console.error(error); process.exitCode = 1;});
