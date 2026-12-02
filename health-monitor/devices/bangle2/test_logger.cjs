// Synthetic Espruino surface: no device, files, Bluetooth or real readings.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");
const source = fs.readFileSync(__dirname + "/healthmon.boot.js", "utf8");

function watch(config = {}, security = {connected:true, encrypted:true, mitm_protected:true}) {
  const data = new Map(), handlers = {}, writes = [], timers = [], power = [];
  let sent = [];
  const storage = {
    readJSON: () => config, list: () => [...data.keys()], getFree: () => 1000000,
    open: (name, mode) => {
      if (mode === "w") throw Error("No overwrite allowed");
      let cursor = 0;
      return {
        getLength: () => (data.get(name) || "").length,
        write: text => { writes.push(text); data.set(name, (data.get(name) || "") + text); },
        read: count => { const text = (data.get(name) || "").slice(cursor, cursor + count); cursor += text.length; return text || undefined; }
      };
    }
  };
  const sandbox = {
    global: {}, require: name => { assert.equal(name, "Storage"); return storage; },
    NRF: {getSecurityStatus: () => security},
    Bluetooth: {println: line => sent.push(line)},
    Bangle: {isCharging: () => false, on: (name, callback) => handlers[name] = callback,
             setHRMPower: (enabled, app) => power.push([enabled, app])},
    E: {getBattery: () => 90}, getTime: () => 1735689600,
    process: {env:{VERSION:"2v29", BOARD:"BANGLEJS2"}},
    setInterval: (callback, delay) => timers.push([callback, delay]),
    setTimeout: (callback, delay) => timers.push([callback, delay]),
    btoa: value => Buffer.from(value, "binary").toString("base64"),
  };
  vm.runInNewContext(source, sandbox);
  return {sandbox, handlers, writes, timers, power, data, get sent() {return sent;}};
}

test("default live mode writes no watch health files and preserves full event", () => {
  const w = watch();
  w.handlers.health({bpm:71.5, bpmConfidence:88, steps:0, movement:123, future:"\u00ff"});
  assert.equal(w.writes.length, 0);
  assert.equal(w.data.size, 0);
  const frame = JSON.parse(w.sent[1].slice(6));
  assert.equal(frame.record.payload.steps, 0);
  assert.equal(frame.record.payload.future, "\u00ff");
  assert.equal(frame.record.seq, 1);
  assert.match(w.sent[1], /\\u00ff/);
  assert.deepEqual(w.power, [[true, "healthmon"]]);
  assert.ok(w.timers.some(([, delay]) => delay === 600000));
  assert.ok(w.timers.some(([, delay]) => delay === 60000));
});

test("unencrypted or unprotected links receive no health events", () => {
  for (const security of [{connected:false}, {connected:true, encrypted:false},
                          {connected:true, encrypted:true, mitm_protected:false}]) {
    const w = watch({}, security);
    w.handlers.health({bpm:72, steps:1});
    assert.equal(w.sent.length, 0);
    assert.equal(w.writes.length, 0);
  }
});

test("explicit optional backlog stops at its bound and exports without deletion", () => {
  const w = watch({backlog:true, maxBytes:16384});
  for (let i = 0; i < 100; i++) w.handlers.health({bpm:70, steps:i, movement:i});
  assert.ok([...w.data.values()].join("").length <= 16384);
  const filesBefore = [...w.data.entries()];
  w.sandbox.global.HMON.list("manifest");
  const manifest = JSON.parse(w.sent.at(-1).slice(6));
  assert.equal(manifest.kind, "manifest");
  const name = manifest.files[0].name;
  w.sandbox.global.HMON.read("chunk", name, 0, 32);
  const chunk = JSON.parse(w.sent.at(-1).slice(6));
  assert.equal(Buffer.from(chunk.data_b64, "base64").toString(), w.data.get(name).slice(0, 32));
  assert.deepEqual([...w.data.entries()], filesBefore);
  assert.equal(w.sandbox.global.HMON.erase, undefined);
});
