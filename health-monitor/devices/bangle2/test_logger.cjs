// Synthetic Espruino surface only: no device, Bluetooth or real readings.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");
const source = fs.readFileSync(__dirname + "/healthmon.boot.js", "utf8");
const HOST = "AA:BB:CC:DD:EE:01";
const AUTH = {connected:true, encrypted:true, mitm_protected:true, bonded:true,
              connected_addr:HOST.toLowerCase() + " public"};
const CFG = {backlog:true, trustedHost:HOST, allowTimeSync:true};
const oldName = "hmon-0000000000000001.log";

function crc32(value) {
  let crc = -1;
  for (const byte of Buffer.from(value, "binary")) {
    crc ^= byte;
    for (let n = 0; n < 8; n++) crc = (crc & 1) ? 0xEDB88320 ^ (crc >>> 1) : crc >>> 1;
  }
  return (crc ^ -1) >>> 0;
}
function requireWatchRegex(pattern) {
  let inClass = false;
  for (let at = 0; at < pattern.length; at++) {
    const ch = pattern[at];
    if (ch === "\\") {
      assert.notEqual(pattern[++at], "u", "Espruino 2v29 lacks RegExp Unicode escapes");
      continue;
    }
    if (ch === "[") inClass = true;
    else if (ch === "]") inClass = false;
    else if (!inClass) {
      assert.ok(!"?()|".includes(ch), "Use the verified simple Espruino RegExp subset");
      assert.ok(ch !== "{" || !/[0-9]/.test(pattern[at + 1] || ""),
        "Espruino 2v29 lacks counted RegExp quantifiers");
    }
  }
}
function watch(config = {}, security = {...AUTH}, options = {}) {
  const data = new Map(options.initial || []), handlers = {}, writes = [], timers = [], power = [];
  const erased = [], reads = [], listenerCounts = {}, clockChanges = [];
  const radioHandlers = {}, securityChanges = [];
  let sent = [], now = 1735689600, random = 100;
  const control = {free:1000000, eraseFails:false, writeFails:false, shortWrite:false,
                   readCutoff:Infinity, listedExtra:[], ...options.control};
  const storage = {
    readJSON: () => config,
    list: () => [...data.keys(), ...control.listedExtra],
    getFree: () => control.free,
    open: (name, mode) => {
      if (mode === "w") throw Error("No overwrite allowed");
      let cursor = 0;
      return {
        getLength: () => (data.get(name) || "").length,
        write: text => {
          assert.equal(mode, "a");
          if (control.writeFails) throw Error("Synthetic write failure");
          const appended = control.shortWrite ? text.slice(0, -1) : text;
          writes.push([name, appended]);
          data.set(name, (data.get(name) || "") + appended);
        },
        read: count => {
          assert.equal(mode, "r");
          reads.push([name, count]);
          const text = (data.get(name) || "").slice(cursor, Math.min(cursor + count, control.readCutoff));
          cursor += text.length;
          return text || undefined;
        },
        erase: () => {
          assert.equal(mode, "r");
          if (control.eraseFails) throw Error("Synthetic erase failure");
          erased.push(name);
          data.delete(name);
        }
      };
    }
  };
  const math = Object.create(Math);
  math.random = () => (++random) / 4294967296;
  const sandbox = {
    global:{}, Math:math, require:name => { assert.equal(name, "Storage"); return storage; },
    NRF:{getSecurityStatus:() => security, resolveAddress:() => options.resolvedAddress,
      on:(name, callback) => { radioHandlers[name] = callback; },
      setSecurity:value => {
        if (control.securityFails) throw Error("Synthetic security failure");
        securityChanges.push(JSON.parse(JSON.stringify(value)));
      }},
    Bluetooth:{println:line => sent.push(line)},
    Bangle:{isCharging:() => false,
      on:(name, callback) => { handlers[name] = callback; listenerCounts[name] = (listenerCounts[name] || 0) + 1; },
      setHRMPower:(enabled, app) => power.push([enabled, app])},
    E:{getBattery:() => 90}, getTime:() => now,
    setTime:value => { if (control.clockFails) throw Error("Synthetic clock failure"); clockChanges.push(value); now = value; },
    process:{env:{VERSION:"2v29", BOARD:"BANGLEJS2"}},
    setInterval:(callback, delay) => timers.push({callback, delay, interval:true}),
    setTimeout:(callback, delay) => timers.push({callback, delay, interval:false}),
    btoa:value => Buffer.from(value, "binary").toString("base64"),
    __requireWatchRegex: requireWatchRegex,
  };
  // Node accepts patterns that the real watch does not. Apply the firmware's
  // supported-syntax boundary to every regex actually exercised by the logger.
  vm.runInNewContext(`(function () {
    var execute = RegExp.prototype.exec;
    RegExp.prototype.exec = function (text) {
      __requireWatchRegex(this.source);
      return execute.call(this, text);
    };
  })();`, sandbox);
  vm.runInNewContext(source, sandbox);
  const result = {sandbox, handlers, writes, timers, power, data, erased, reads, control,
    security, listenerCounts, clockChanges, radioHandlers, securityChanges, api:sandbox.global.HMON,
    get sent() { return sent; },
    frames:() => sent.map(line => JSON.parse(line.slice(6))),
    last:() => JSON.parse(sent.at(-1).slice(6)),
    clear:() => { sent = []; },
    drain:() => {
      for (let n = 0; n < 1000; n++) {
        const at = timers.findIndex(timer => timer.delay === 0 && !timer.interval);
        if (at < 0) return;
        timers.splice(at, 1)[0].callback();
      }
      throw Error("Unbounded synthetic task queue");
    },
    info:() => { result.api.info("info"); return result.last(); },
  };
  return result;
}
function ack(w, name, bytes, id = "ack") {
  w.api.ack(id, name, bytes.length, crc32(bytes));
  w.drain();
  return w.last();
}

test("default remains live-only, preserves complete event and stays under code cap", () => {
  const w = watch();
  assert.ok(Buffer.byteLength(source) < 16384);
  assert.ok(!source.startsWith("\uFEFF"), "device source has no BOM");
  w.handlers.health({bpm:71.5, bpmConfidence:88, steps:0, movement:123, future:"\u00ff"});
  assert.equal(w.writes.length, 0);
  assert.equal(w.data.size, 0);
  const frame = w.frames()[1];
  assert.equal(frame.record.payload.steps, 0);
  assert.equal(frame.record.payload.future, "\u00ff");
  assert.equal(frame.record.seq, 1);
  assert.equal(frame.record.logger_version, "healthmon-2");
  assert.match(w.sent[1], /\\u00ff/);
  assert.deepEqual(w.power, [[true, "healthmon"]]);
  assert.ok(w.timers.some(timer => timer.delay === 600000 && timer.interval));
  assert.ok(w.timers.some(timer => timer.delay === 60000 && !timer.interval));
  assert.deepEqual(w.clockChanges, []);
});

test("watch-language gate catches patterns accepted by Node but absent from 2v29", () => {
  const w = watch();
  for (const code of [String.raw`/^[a-f]{16}$/.test("abc")`,
                     String.raw`/foo(?:bar)?/.test("foo")`,
                     String.raw`/[\u007f-\uffff]/.test("x")`]) {
    assert.throws(() => vm.runInNewContext(code, w.sandbox), /Espruino/);
  }
});

test("ASCII frames preserve Unicode code units and exact request-id bounds", () => {
  const w = watch(CFG);
  w.handlers.health({future:"\u007f\u00ff\u20ac\ud83d\ude00"});
  assert.equal(w.last().record.payload.future, "\u007f\u00ff\u20ac\ud83d\ude00");
  assert.ok(w.sent.every(line => [...line].every(ch => ch.charCodeAt(0) < 127)));
  for (const id of ["", "a".repeat(49), "a b", "a\n", "a/", "\u00ff"]) {
    const count = w.sent.length;
    w.api.info(id);
    assert.equal(w.sent.length, count);
  }
  w.api.info("a".repeat(48));
  assert.equal(w.last().request_id.length, 48);
});

test("trusted addresses retain exact syntax without optional or counted regex", () => {
  for (const suffix of ["", " public", " random", " PUBLIC", " RANDOM"]) {
    const w = watch(CFG, {...AUTH, connected_addr:HOST.toLowerCase() + suffix});
    assert.equal(w.info().trusted_host_configured, true);
    w.api.syncTime("time", 1767225600);
    assert.equal(w.last().kind, "time_sync");
  }
  for (const host of [HOST + " public extra", "0" + HOST, HOST.slice(1),
                      HOST.replace("AA", "GG"), HOST.replace(":", "-"), HOST + "\n"]) {
    const w = watch({...CFG, trustedHost:host});
    assert.equal(w.sent.length, 0);
    assert.deepEqual(w.clockChanges, []);
  }
});

test("unencrypted, unprotected and disconnected links receive no data", () => {
  for (const status of [{connected:false}, {connected:true, encrypted:false},
                         {connected:true, encrypted:true, mitm_protected:false}]) {
    const w = watch({}, status);
    w.handlers.health({bpm:72, steps:1});
    w.api.info("info"); w.api.list("list");
    assert.equal(w.sent.length, 0);
    assert.equal(w.writes.length, 0);
  }
});

test("info exposes complete security and bounded backlog metadata", () => {
  const w = watch(CFG), info = w.info();
  assert.deepEqual(info.link_security, {connected:true, encrypted:true, mitm_protected:true, bonded:true});
  assert.equal(info.max_files, 64);
  assert.equal(info.max_backlog_bytes, 262144);
  assert.equal(info.file_count, 1);
  assert.equal(info.backlog_bytes, [...w.data.values()].join("").length);
  assert.equal(info.backlog_unstored_events, 0);
  assert.equal(info.time_sync_enabled, true);
  assert.equal(info.trusted_host_configured, true);
  assert.equal(info.watch_epoch_ms, 1735689600000);
  assert.equal(info.next_seq, 1);
});

test("sealing makes old bytes immutable and creates a distinct session", () => {
  const w = watch(CFG), before = w.info();
  const saved = w.data.get(before.active_file);
  w.api.seal("seal");
  const manifest = w.last();
  assert.equal(manifest.kind, "manifest");
  assert.equal(manifest.sealed_session_id, before.session_id);
  assert.notEqual(manifest.session_id, before.session_id);
  assert.equal(manifest.files.find(file => file.name === before.active_file).active, false);
  w.handlers.health({steps:2});
  assert.equal(w.data.get(before.active_file), saved);
  assert.equal(w.info().next_seq, 2);
  assert.deepEqual(w.erased, []);
});

test("reads export exact bytes in bounded chunks without deleting files", () => {
  const bytes = "123456789\x00\xff\n", w = watch(CFG, {...AUTH}, {initial:[[oldName, bytes]]});
  w.api.read("read", oldName, 7, 5);
  assert.equal(w.last().kind, "chunk");
  assert.equal(Buffer.from(w.last().data_b64, "base64").toString("binary"), bytes.slice(7, 12));
  w.api.read("read", oldName, bytes.length + 1, 5);
  assert.equal(w.last().code, "offset_beyond_file");
  assert.ok(w.reads.every(([, count]) => count <= 256));
  assert.equal(w.data.get(oldName), bytes);
  assert.deepEqual(w.erased, []);
});

test("exact standard CRC32 permits only the named closed file and ACK retry is idempotent", () => {
  const bytes = "123456789", unrelated = "other-app", w = watch(CFG, {...AUTH},
    {initial:[[oldName, bytes], [unrelated, "untouched"]]});
  assert.equal(crc32(bytes), 0xCBF43926);
  const active = w.info().active_file;
  const response = ack(w, oldName, bytes);
  assert.equal(response.kind, "ack");
  assert.equal(response.status, "erased");
  assert.equal(response.crc32, 0xCBF43926);
  assert.deepEqual(w.erased, [oldName]);
  assert.ok(w.data.has(active));
  assert.equal(w.data.get(unrelated), "untouched");
  assert.equal(ack(w, oldName, bytes).status, "already_absent");
  assert.deepEqual(w.erased, [oldName]);
});

test("ACK refuses active logs, length mismatch and CRC mismatch without deletion", () => {
  const bytes = "synthetic sealed bytes", w = watch(CFG, {...AUTH}, {initial:[[oldName, bytes]]});
  const active = w.info().active_file;
  w.api.ack("active", active, w.data.get(active).length, crc32(w.data.get(active)));
  assert.equal(w.last().code, "active_file");
  w.api.ack("length", oldName, bytes.length - 1, crc32(bytes));
  assert.equal(w.last().code, "length_mismatch");
  w.api.ack("crc", oldName, bytes.length, 0);
  w.drain();
  assert.equal(w.last().code, "crc_mismatch");
  assert.equal(w.data.get(oldName), bytes);
  assert.deepEqual(w.erased, []);
});

test("unsafe names, integer coercions and unbounded reads cannot access Storage", () => {
  const w = watch(CFG), before = [...w.data.entries()];
  for (const name of ["hmon.config.json", "../" + oldName, oldName + "\x01", oldName + ".extra", "HMON-0000000000000001.log"]) {
    w.api.ack("bad", name, 0, 0);
    assert.equal(w.last().code, "invalid_ack");
    w.api.read("bad", name, 0, 1);
    assert.equal(w.last().code, "invalid_read");
  }
  for (const value of ["0", null, NaN, Infinity, -1, 0.5, 1048577]) {
    w.api.ack("bad", oldName, value, 0);
    assert.equal(w.last().code, "invalid_ack");
  }
  for (const value of ["0", null, NaN, -1, 0.5, 4294967296]) {
    w.api.ack("bad", oldName, 0, value);
    assert.equal(w.last().code, "invalid_ack");
  }
  w.api.read("bad", oldName, 0, 257);
  assert.equal(w.last().code, "invalid_read");
  const sent = w.sent.length;
  w.api.ack("unsafe;command", oldName, 0, 0);
  assert.equal(w.sent.length, sent);
  assert.deepEqual([...w.data.entries()], before);
  assert.deepEqual(w.erased, []);
});

test("mutations require a configured exact authenticated bonded host", () => {
  for (const [config, status] of [[{backlog:true}, {...AUTH}],
    [{...CFG, trustedHost:"invalid"}, {...AUTH}],
    [CFG, {...AUTH, bonded:false}], [CFG, {...AUTH, connected_addr:"aa:bb:cc:dd:ee:02 public"}],
    [CFG, {...AUTH, encrypted:false}], [CFG, {...AUTH, mitm_protected:false}]]) {
    const w = watch(config, status, {initial:[[oldName, "saved"]]});
    const original = [...w.data.entries()];
    w.api.seal("seal"); w.api.syncTime("time", 1767225600);
    w.api.ack("ack", oldName, 5, crc32("saved")); w.drain();
    assert.deepEqual([...w.data.entries()], original);
    assert.deepEqual(w.clockChanges, []);
    assert.deepEqual(w.erased, []);
  }
});

test("a resolvable private peer must resolve to the exact trusted identity", () => {
  const status = {...AUTH, connected_addr:"01:02:03:04:05:06 private-resolvable"};
  const good = watch(CFG, status, {resolvedAddress:HOST.toLowerCase() + " public"});
  good.api.syncTime("time", 1767225600);
  assert.equal(good.last().kind, "time_sync");
  for (const resolved of [undefined, "aa:bb:cc:dd:ee:02 public"]) {
    const w = watch(CFG, status, {resolvedAddress:resolved});
    w.api.syncTime("time", 1767225600);
    assert.deepEqual(w.clockChanges, []);
  }
});

test("large ACK streams bounded work, serializes mutations and survives interrupt without erasing", () => {
  const bytes = "synthetic".repeat(900), w = watch(CFG, {...AUTH}, {initial:[[oldName, bytes]]});
  w.api.ack("ack", oldName, bytes.length, crc32(bytes));
  assert.ok(w.data.has(oldName));
  assert.equal(w.reads.reduce((sum, [, count]) => sum + count, 0), 2048);
  w.api.seal("busy");
  assert.equal(w.last().code, "sync_busy");
  w.security.connected = false;
  w.drain();
  assert.ok(w.data.has(oldName));
  assert.deepEqual(w.erased, []);
  w.security.connected = true;
  assert.equal(ack(w, oldName, bytes).status, "erased");
  assert.ok(w.reads.every(([, count]) => count <= 256));
});

test("truncated read, file growth and failed erase retain unacknowledged bytes", () => {
  const bytes = "saved".repeat(700);
  const truncated = watch(CFG, {...AUTH}, {initial:[[oldName, bytes]], control:{readCutoff:100}});
  ack(truncated, oldName, bytes);
  assert.equal(truncated.last().code, "incomplete_file");
  assert.equal(truncated.data.get(oldName), bytes);
  const changed = watch(CFG, {...AUTH}, {initial:[[oldName, bytes]]});
  changed.api.ack("ack", oldName, bytes.length, crc32(bytes));
  changed.data.set(oldName, bytes + "later"); changed.drain();
  assert.equal(changed.last().code, "file_changed");
  assert.deepEqual(changed.erased, []);
  const failed = watch(CFG, {...AUTH}, {initial:[[oldName, bytes]], control:{eraseFails:true}});
  ack(failed, oldName, bytes);
  assert.equal(failed.last().code, "ack_failed");
  assert.equal(failed.data.get(oldName), bytes);
  failed.control.eraseFails = false;
  assert.equal(ack(failed, oldName, bytes).status, "erased");
});

test("full byte cap never discards old logs and ACK restores recording without hiding loss", () => {
  const bytes = "x".repeat(16384), w = watch({...CFG, maxBytes:16384}, {...AUTH}, {initial:[[oldName, bytes]]});
  let info = w.info();
  assert.equal(info.backlog_stopped, true);
  assert.equal(info.backlog_unstored_events, 1);
  w.handlers.health({steps:0});
  w.api.syncTime("time", 1767225600);
  info = w.info();
  assert.equal(info.backlog_unstored_events, 3);
  assert.equal(w.data.get(oldName), bytes);
  assert.deepEqual(w.erased, []);
  assert.equal(ack(w, oldName, bytes).status, "erased");
  assert.equal(w.info().backlog_stopped, false);
  w.handlers.health({steps:1});
  info = w.info();
  assert.equal(info.backlog_unstored_events, 3);
  assert.ok(w.data.get(info.active_file).includes('"steps":1'));
  const stored = w.data.get(info.active_file).trim().split("\n").map(line => JSON.parse(line.slice(6)).record);
  assert.deepEqual(stored.map(record => record.seq), [0, 1]);
  assert.equal(stored[0].type, "start");
  assert.equal(stored[0].payload.session_reason, "capacity_recovered");
  assert.equal(stored[0].payload.clock_status, "unverified");
  assert.equal(info.next_seq, 2);
});

test("file-count cap and flash reserve protect other apps and recover only after exact ACK", () => {
  const initial = Array.from({length:64}, (_, n) => ["hmon-" + n.toString(16).padStart(16, "0") + ".log", "saved"]);
  const w = watch(CFG, {...AUTH}, {initial});
  assert.equal(w.info().backlog_stopped, true);
  assert.equal(w.info().file_count, 64);
  assert.equal(w.writes.length, 0);
  assert.equal(ack(w, initial[0][0], "saved").status, "erased");
  w.handlers.health({steps:2});
  assert.equal(w.info().file_count, 64);
  assert.equal(w.info().backlog_stopped, false);
  const low = watch(CFG, {...AUTH}, {initial:[[oldName, "saved"]], control:{free:65536}});
  assert.equal(low.info().backlog_stopped, true);
  assert.equal(ack(low, oldName, "saved").status, "erased");
  assert.equal(low.info().backlog_stopped, true);
  assert.equal(low.writes.length, 0);
});

test("partial writes stop storage and remain preserved for later export", () => {
  const w = watch(CFG, {...AUTH}, {control:{shortWrite:true}});
  const info = w.info(), saved = w.data.get(info.active_file);
  assert.equal(info.backlog_stopped, true);
  assert.equal(info.backlog_unstored_events, 1);
  w.handlers.health({steps:0});
  assert.equal(w.data.get(info.active_file), saved);
  assert.equal(w.info().backlog_unstored_events, 2);
  assert.deepEqual(w.erased, []);
});

test("clock correction seals old bytes, scopes a new session and never duplicates listeners/timers", () => {
  const w = watch(CFG), old = w.info(), oldBytes = w.data.get(old.active_file);
  w.api.syncTime("time", 1767225600.125);
  const reply = w.last();
  assert.equal(reply.kind, "time_sync");
  assert.equal(reply.previous_session_id, old.session_id);
  assert.notEqual(reply.session_id, old.session_id);
  assert.equal(reply.watch_epoch_ms, 1767225600125);
  assert.equal(reply.first_seq, 0);
  assert.equal(reply.last_seq, 0);
  assert.equal(reply.next_seq, 1);
  for (let n = 0; n < 4; n++) { w.api.seal("seal"); w.api.syncTime("time", 1767225601 + n); }
  w.handlers.health({steps:3});
  assert.equal(w.data.get(old.active_file), oldBytes);
  assert.equal(w.listenerCounts.health, 1);
  assert.equal(w.timers.filter(timer => timer.interval).length, 1);
  assert.equal(w.timers.filter(timer => timer.delay === 60000).length, 1);
  assert.equal(w.info().next_seq, 2);
  vm.runInNewContext(source, w.sandbox);
  assert.equal(w.listenerCounts.health, 1);
  assert.equal(w.timers.filter(timer => timer.interval).length, 1);
});

test("clock sync requires explicit policy, finite bounds and leaves old session unchanged on refusal", () => {
  for (const value of [null, "1767225600", NaN, Infinity, 1577836799, 4102444801]) {
    const w = watch(CFG), old = w.info();
    w.api.syncTime("time", value);
    assert.equal(w.last().code, "invalid_time_sync");
    assert.equal(w.info().session_id, old.session_id);
    assert.deepEqual(w.clockChanges, []);
  }
  const w = watch({...CFG, allowTimeSync:false});
  w.api.syncTime("time", 1767225600);
  assert.equal(w.last().code, "invalid_time_sync");
  assert.deepEqual(w.clockChanges, []);
});

test("failed clock setter still ends the old session without claiming a trusted correction", () => {
  const w = watch(CFG, {...AUTH}, {control:{clockFails:true}}), old = w.info();
  const bytes = w.data.get(old.active_file);
  w.api.syncTime("time", 1767225600);
  assert.equal(w.last().code, "clock_sync_failed");
  assert.notEqual(w.info().session_id, old.session_id);
  assert.equal(w.data.get(old.active_file), bytes);
  const lastStart = w.frames().filter(frame => frame.kind === "event").at(-1);
  assert.equal(lastStart.record.payload.clock_status, "unverified");
  assert.deepEqual(w.clockChanges, []);
});

test("recognized StorageFile chunks are deduplicated; ordinary lookalikes stay untouched", () => {
  const extra = oldName + ".unrelated", w = watch(CFG, {...AUTH},
    {initial:[[oldName, "saved"], [extra, "leave"]], control:{listedExtra:[oldName + "\x01", oldName + "\x02"]}});
  w.api.list("list");
  assert.equal(w.last().files.filter(file => file.name === oldName).length, 1);
  assert.ok(!w.last().files.some(file => file.name === extra));
  ack(w, oldName, "saved");
  assert.equal(w.data.get(extra), "leave");
});

const PROOF_ID = "0123456789abcdef0123456789abcdef";
const STORED_CFG = {...CFG, securityProofMode:"stored-ltk-v1", lockPairing:true,
  securityOptions:{passkey:"123456", display:1, mitm:1, pair:false, encryptUart:true}};

test("stored-key mode requires authorization before any API storage access or live data", () => {
  const w = watch(STORED_CFG, {...AUTH, bonded:false}, {initial:[[oldName, "123456789"]]});
  assert.deepEqual(w.securityChanges, [STORED_CFG.securityOptions]);
  const initialWrites = w.writes.length, initialReads = w.reads.length;
  w.api.info("info"); w.api.list("list"); w.api.read("read", oldName, 0, 9);
  w.api.seal("seal"); w.api.ack("ack", oldName, 9, 0xCBF43926); w.api.syncTime("time", 1767225600);
  for (const id of ["short", "A".repeat(32), "g".repeat(32), "0".repeat(33), null])
    w.api.authorizeStoredKey(id);
  assert.equal(w.sent.length, 0);
  assert.equal(w.writes.length, initialWrites);
  assert.equal(w.reads.length, initialReads);
  assert.equal(w.data.get(oldName), "123456789");
  assert.deepEqual(w.clockChanges, []);
  w.handlers.health({steps:4});
  assert.equal(w.writes.length, initialWrites + 1, "Unsynced events remain buffered");
  assert.equal(w.sent.length, 0);
  w.api.authorizeStoredKey(PROOF_ID);
  assert.equal(w.last().kind, "link_authorized");
  assert.equal(w.last().request_id, PROOF_ID);
  assert.equal(w.last().link_security.bonded, false, "Original diagnostic is never fabricated");
  assert.equal(w.last().pairing_locked, true);
  assert.equal(w.info().security_proof_mode, "stored-ltk-v1");
  assert.equal(w.info().link_authorized, true);
  w.api.read("read", oldName, 0, 9);
  assert.equal(w.last().data_b64, Buffer.from("123456789").toString("base64"));
  assert.equal(ack(w, oldName, "123456789").status, "erased");
  w.api.syncTime("time", 1767225600);
  assert.equal(w.clockChanges.length, 1);
});

test("stored-key authorization is cleared on connect, disconnect, security change and link loss", () => {
  for (const name of ["connect", "disconnect", "security", "encryption-loss"] ) {
    const w = watch(STORED_CFG, {...AUTH, bonded:false});
    w.api.authorizeStoredKey(PROOF_ID); w.clear();
    if (name === "encryption-loss") {
      w.security.encrypted = false;
      w.api.info("refused");
      w.security.encrypted = true;
    } else w.radioHandlers[name]();
    const reads = w.reads.length;
    w.api.info("info"); w.api.list("list"); w.api.read("read", oldName, 0, 9);
    w.api.syncTime("time", 1767225600);
    assert.equal(w.sent.length, 0, name);
    assert.equal(w.reads.length, reads, name);
    assert.deepEqual(w.clockChanges, [], name);
    w.api.authorizeStoredKey(PROOF_ID);
    assert.equal(w.last().kind, "link_authorized");
  }
});

test("stored-key mode rejects foreign peers, missing flags and unsafe pairing options", () => {
  for (const flags of [{connected:false}, {encrypted:false}, {mitm_protected:false},
                       {connected_addr:"AA:BB:CC:DD:EE:02 public"}]) {
    const w = watch(STORED_CFG, {...AUTH, bonded:false, ...flags});
    w.api.authorizeStoredKey(PROOF_ID); w.api.info("info");
    assert.equal(w.sent.length, 0);
  }
  for (const changes of [{lockPairing:false}, {trustedHost:null}, {securityOptions:null},
                         {securityOptions:{...STORED_CFG.securityOptions, pair:true}},
                         {securityOptions:{...STORED_CFG.securityOptions, mitm:0}},
                         {securityOptions:{...STORED_CFG.securityOptions, encryptUart:false}},
                         {securityOptions:{...STORED_CFG.securityOptions, passkey:"bad"}},
                         {securityOptions:{...STORED_CFG.securityOptions, bond:false}},
                         {securityOptions:{...STORED_CFG.securityOptions, unknown:true}}]) {
    const w = watch({...STORED_CFG, ...changes}, {...AUTH, bonded:false});
    w.api.authorizeStoredKey(PROOF_ID); w.api.info("info");
    assert.equal(w.sent.length, 0);
    assert.deepEqual(w.securityChanges, []);
  }
  const failed = watch(STORED_CFG, {...AUTH, bonded:false}, {control:{securityFails:true}});
  failed.api.authorizeStoredKey(PROOF_ID);
  assert.equal(failed.sent.length, 0);
});

test("stored-key pairing lock preserves reviewed options and strict mode stays unchanged", () => {
  const options = {...STORED_CFG.securityOptions, privacy:{mode:"off"}, lesc:true, keyboard:false};
  const w = watch({...STORED_CFG, securityOptions:options}, {...AUTH, bonded:false});
  assert.deepEqual(w.securityChanges, [options]);
  assert.deepEqual(options, {...STORED_CFG.securityOptions, privacy:{mode:"off"}, lesc:true, keyboard:false});
  const strict = watch({...CFG, securityOptions:options});
  assert.deepEqual(strict.securityChanges, []);
  strict.api.authorizeStoredKey(PROOF_ID);
  assert.equal(strict.info().security_proof_mode, "bonded");
  strict.security.bonded = false; strict.clear();
  strict.api.info("info");
  assert.equal(strict.sent.length, 0);
  for (const mode of ["unknown", null, true]) {
    const invalid = watch({...CFG, securityProofMode:mode});
    invalid.api.info("info");
    assert.equal(invalid.sent.length, 0);
    assert.deepEqual(invalid.securityChanges, []);
  }
});

test("reauthorization cannot revive an old yielding ACK after a connection change", () => {
  const bytes = "A".repeat(8192);
  const w = watch(STORED_CFG, {...AUTH, bonded:false}, {initial:[[oldName, bytes]]});
  w.api.authorizeStoredKey(PROOF_ID);
  w.api.ack("old-ack", oldName, bytes.length, crc32(bytes));
  assert.ok(w.timers.some(timer => timer.delay === 0));
  w.radioHandlers.disconnect(); w.radioHandlers.connect(); w.clear();
  w.api.authorizeStoredKey(PROOF_ID);
  assert.equal(w.sent.length, 0, "Busy prior ACK prevents early reauthorization");
  w.drain();
  assert.equal(w.data.get(oldName), bytes);
  assert.deepEqual(w.erased, []);
  w.api.authorizeStoredKey(PROOF_ID);
  assert.equal(w.last().kind, "link_authorized");
  assert.equal(ack(w, oldName, bytes).status, "erased");
});
