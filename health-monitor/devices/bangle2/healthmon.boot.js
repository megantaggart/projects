/* Health Monitor preparation for Bangle.js 2. Not installed automatically.
 * Default: live encrypted UART only; no new on-watch health files.
 * Optional device backlog requires hmon.config.json {"backlog":true}.
 */
(function () {
  if (global.HMON) return;
  var S = require("Storage");
  var config = S.readJSON("hmon.config.json", 1) || {};
  var backlog = config.backlog === true;
  var maxBytes = Math.min(1048576, Math.max(16384, config.maxBytes || 262144));
  var reserve = 65536;
  var schema = "bangle-health-v1";
  var version = "healthmon-1";
  var session = randomHex() + randomHex();
  var name = "hmon-" + session + ".log";
  var seq = 0, missedLive = 0, written = 0, storageStopped = false;
  var file;

  function randomHex() {
    return ("00000000" + Math.floor(Math.random() * 4294967296).toString(16)).slice(-8);
  }
  function files() {
    return S.list(/^hmon-[0-9a-f]{16}\.log/, {sf:true}).map(function (n) {
      return n.replace(/[\x00-\x1f].*$/, "");
    }).filter(function (n, i, all) { return all.indexOf(n) === i; });
  }
  // A random session must never overwrite a previous file, even if the watch
  // clock has reset. No radio address, serial number or persistent ID is used.
  while (files().indexOf(name) >= 0) {
    session = randomHex() + randomHex();
    name = "hmon-" + session + ".log";
  }
  if (backlog) {
    files().forEach(function (n) { written += S.open(n, "r").getLength(); });
  }
  function secure() {
    var status = NRF.getSecurityStatus();
    return !!(status.connected && status.encrypted && status.mitm_protected);
  }
  function asciiJSON(value) {
    return JSON.stringify(value).replace(/[\u007f-\uffff]/g, function (c) {
      return "\\u" + ("0000" + c.charCodeAt(0).toString(16)).slice(-4);
    });
  }
  function send(frame) {
    if (!secure()) return false;
    Bluetooth.println("HMON1 " + asciiJSON(frame));
    return true;
  }
  function record(type, payload) {
    var event = {schema:schema, logger_version:version, session_id:session,
      seq:seq++, type:type, device_time_ms:Math.round(getTime() * 1000),
      firmware:process.env.VERSION, hardware:process.env.BOARD,
      payload:payload, battery_pct:E.getBattery(), charging:Bangle.isCharging()};
    var frame = {kind:"event", record:event};
    var line = "HMON1 " + asciiJSON(frame) + "\n";
    if (backlog && !storageStopped) {
      if (written + line.length > maxBytes || S.getFree() < reserve + line.length) {
        storageStopped = true;
      } else {
        try {
          if (!file) file = S.open(name, "a");
          file.write(line);
          written += line.length;
        } catch (error) { storageStopped = true; }
      }
    }
    if (!send(frame)) missedLive++;
  }
  function requestId(id) { return typeof id === "string" && /^[a-zA-Z0-9_-]{1,48}$/.test(id); }
  function validName(n) { return typeof n === "string" && /^hmon-[0-9a-f]{16}\.log$/.test(n); }
  global.HMON = {
    info:function (id) {
      if (!requestId(id)) return;
      send({kind:"info", request_id:id, schema:schema, logger_version:version,
        firmware:process.env.VERSION, hardware:process.env.BOARD,
        link_security:{encrypted:!!NRF.getSecurityStatus().encrypted,
          mitm_protected:!!NRF.getSecurityStatus().mitm_protected},
        session_id:session, next_seq:seq, watch_epoch_ms:Math.round(getTime() * 1000),
        mode:backlog ? "bounded_backlog_and_live" : "live_only",
        missed_live_events:missedLive, backlog_stopped:storageStopped,
        hrm_window_seconds:60, hrm_period_seconds:600});
    },
    list:function (id) {
      if (!requestId(id)) return;
      send({kind:"manifest", request_id:id, files:files().map(function (n) {
        return {name:n, length:S.open(n, "r").getLength(), active:backlog && n === name};
      })});
    },
    read:function (id, n, offset, length) {
      if (!requestId(id) || !validName(n) || offset < 0 || offset !== Math.floor(offset) ||
          offset > 1048576 || length < 1 || length > 256 || length !== Math.floor(length)) return;
      if (files().indexOf(n) < 0) { send({kind:"error", request_id:id, code:"missing_file"}); return; }
      var reader = S.open(n, "r"), remaining = offset;
      while (remaining > 0) {
        var skipped = reader.read(Math.min(256, remaining));
        if (!skipped) { send({kind:"error", request_id:id, code:"offset_beyond_file"}); return; }
        remaining -= skipped.length;
      }
      var chunk = reader.read(length) || "";
      send({kind:"chunk", request_id:id, name:n, offset:offset, data_b64:btoa(chunk)});
    }
    // Deliberately no erase, reset, setTime, install or security-changing API.
  };
  Bangle.on("health", function (event) {
    // Snapshot before other apps can add pressure/temperature or alter fields.
    record("health", JSON.parse(JSON.stringify(event)));
  });
  function sampleHeartRate() {
    if (Bangle.isCharging()) return;
    Bangle.setHRMPower(true, "healthmon");
    setTimeout(function () { Bangle.setHRMPower(false, "healthmon"); }, 60000);
  }
  record("start", {hrm_period_seconds:600, hrm_window_seconds:60,
    summary_period_seconds:600, mode:backlog ? "bounded_backlog_and_live" : "live_only",
    hrm_source:"unverified", clock_status:"unverified"});
  sampleHeartRate();
  setInterval(sampleHeartRate, 600000);
})();
