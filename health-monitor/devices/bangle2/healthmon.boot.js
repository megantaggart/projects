/* Health Monitor v2. Default live-only; NAS-reviewed variants may enable backlog.
 * Mutable sync pins config.trustedHost. The explicit stored-key extension also
 * requires per-connection host authorization after its independent HCI proof.
 * StorageFile writes through; sealing drops the append handle (no close API).
 */
(function () {
  if (global.HMON) return;
  var S = require("Storage");
  var config = S.readJSON("hmon.config.json", 1) || {};
  var backlog = config.backlog === true;
  var limit = config.maxBytes;
  var maxBytes = typeof limit === "number" && isFinite(limit) && limit === Math.floor(limit) ?
    Math.min(1048576, Math.max(16384, limit)) : 262144;
  var reserve = 65536, maxFiles = 64, maxFile = 1048576;
  var schema = "bangle-health-v1", version = "healthmon-2";
  var session, name, file, seq = 0, written = 0;
  var missedLive = 0, unstored = 0, storageStopped = false, sessionIncomplete = false, busy = false, crcTable;
  var pinSet = config.trustedHost !== undefined && config.trustedHost !== null;
  var trustedHost;
  var proofMode = config.securityProofMode === undefined ? "bonded" : config.securityProofMode;
  var storedKeyMode = proofMode === "stored-ltk-v1";
  var policyValid = proofMode === "bonded" || storedKeyMode;
  var linkAuthorized = false, pairingLocked = false;

  function address(value) {
    if (typeof value !== "string") return null;
    var suffix = value.slice(-7).toLowerCase();
    if (suffix === " public" || suffix === " random") value = value.slice(0, -7);
    if (value.length !== 17) return null;
    var parts = value.split(":");
    if (parts.length !== 6 || parts.some(function (part) {
      return part.length !== 2 || /[^0-9a-f]/i.test(part);
    })) return null;
    return value.toUpperCase();
  }
  function secure() {
    var status = NRF.getSecurityStatus();
    return !!(status.connected && status.encrypted && status.mitm_protected);
  }
  function hostMatches() {
    var status = NRF.getSecurityStatus(), peer = status.connected_addr;
    if (!trustedHost || !secure()) return false;
    if (typeof peer === "string" && / private-resolvable$/.test(peer)) {
      if (typeof NRF.resolveAddress !== "function") return false;
      try { peer = NRF.resolveAddress(peer); } catch (error) { return false; }
    }
    return address(peer) === trustedHost;
  }
  function trusted() {
    if (!policyValid || !hostMatches()) {
      if (storedKeyMode) linkAuthorized = false;
      return false;
    }
    return storedKeyMode ? pairingLocked && linkAuthorized : NRF.getSecurityStatus().bonded === true;
  }
  function asciiJSON(value) {
    var text = JSON.stringify(value), result = "";
    function escape(code) { return "\\u" + ("0000" + code.toString(16)).slice(-4); }
    for (var i = 0; i < text.length; i++) {
      var code = text.charCodeAt(i);
      if (code > 65535) {
        code -= 65536;
        result += escape(55296 + (code >> 10)) + escape(56320 + (code & 1023));
      } else result += code >= 127 ? escape(code) : text.charAt(i);
    }
    return result;
  }
  function send(frame) {
    if (!policyValid || (storedKeyMode && !trusted()) || !secure() || (pinSet && !trusted())) return false;
    Bluetooth.println("HMON1 " + asciiJSON(frame));
    return true;
  }
  function requestId(id) {
    return typeof id === "string" && id.length > 0 && id.length <= 48 && !/[^a-zA-Z0-9_-]/.test(id);
  }
  function integer(value, low, high) {
    return typeof value === "number" && isFinite(value) && value === Math.floor(value) &&
      value >= low && value <= high;
  }
  function validName(n) {
    return typeof n === "string" && n.length === 25 && n.slice(0, 5) === "hmon-" &&
      n.slice(21) === ".log" && !/[^0-9a-f]/.test(n.slice(5, 21));
  }
  function error(id, code) { send({kind:"error", request_id:id, code:code}); }
  function files() {
    return S.list(/^hmon-/, {sf:true}).map(function (n) {
      return n.replace(/[\x00-\x1f].*$/, "");
    }).filter(function (n, i, all) { return validName(n) && all.indexOf(n) === i; }).sort();
  }
  function length(n) {
    var size = S.open(n, "r").getLength();
    if (!integer(size, 0, maxFile)) throw new Error("Invalid log length");
    return size;
  }
  function recount() {
    written = 0;
    files().forEach(function (n) { written += length(n); });
  }
  function room(bytes) {
    var names = files();
    return written + bytes <= maxBytes && S.getFree() >= reserve + bytes &&
      (names.indexOf(name) >= 0 || names.length < maxFiles);
  }
  function randomHex() {
    return ("00000000" + Math.floor(Math.random() * 4294967296).toString(16)).slice(-8);
  }
  function nextSession() {
    var names = files();
    for (var i = 0; i < 32; i++) {
      var candidate = randomHex() + randomHex();
      if (candidate !== session && names.indexOf("hmon-" + candidate + ".log") < 0) return candidate;
    }
    throw new Error("No unused session");
  }
  function record(type, payload) {
    var event = {schema:schema, logger_version:version, session_id:session,
      seq:seq++, type:type, device_time_ms:Math.round(getTime() * 1000),
      firmware:process.env.VERSION, hardware:process.env.BOARD,
      payload:payload, battery_pct:E.getBattery(), charging:Bangle.isCharging()};
    var frame = {kind:"event", record:event};
    var line = "HMON1 " + asciiJSON(frame) + "\n";
    if (backlog) {
      try {
        if (storageStopped || !room(line.length)) throw new Error("Backlog capacity");
        if (!file) file = S.open(name, "a");
        var before = file.getLength();
        file.write(line);
        if (file.getLength() !== before + line.length) throw new Error("Incomplete write");
        written += line.length;
      } catch (failure) { storageStopped = true; sessionIncomplete = true; unstored++; }
    }
    if (!send(frame)) missedLive++;
  }
  function begin(id, reason) {
    file = undefined;
    session = id;
    name = "hmon-" + id + ".log";
    seq = 0;
    sessionIncomplete = false;
    record("start", {hrm_period_seconds:600, hrm_window_seconds:60,
      summary_period_seconds:600, mode:backlog ? "bounded_backlog_and_live" : "live_only",
      hrm_source:"unverified", clock_status:reason === "clock_sync" ? "host_corrected" : "unverified",
      session_reason:reason, backlog_unstored_events:unstored});
  }
  function manifest(id, previous) {
    var reply = {kind:"manifest", request_id:id, session_id:session, next_seq:seq,
      files:files().map(function (n) { return {name:n, length:length(n), active:backlog && n === name}; })};
    if (previous !== undefined) reply.sealed_session_id = previous;
    send(reply);
  }
  function mutable(id) {
    if (!requestId(id)) return false;
    if (!trusted()) { error(id, "trusted_host_required"); return false; }
    if (busy) { error(id, "sync_busy"); return false; }
    return true;
  }
  function crcChunk(crc, value) {
    if (!crcTable) {
      crcTable = [];
      for (var n = 0; n < 256; n++) {
        var c = n;
        for (var bit = 0; bit < 8; bit++) c = (c & 1) ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
        crcTable[n] = c;
      }
    }
    for (var i = 0; i < value.length; i++) crc = crcTable[(crc ^ value.charCodeAt(i)) & 255] ^ (crc >>> 8);
    return crc;
  }
  global.HMON = {
    authorizeStoredKey:function (id) {
      if (!storedKeyMode || busy || !pairingLocked || !hostMatches() || typeof id !== "string" ||
          id.length !== 32 || /[^0-9a-f]/.test(id)) return;
      linkAuthorized = true;
      var status = NRF.getSecurityStatus();
      if (!send({kind:"link_authorized", request_id:id, security_proof_mode:proofMode,
        pairing_locked:pairingLocked,
        link_security:{connected:!!status.connected, encrypted:!!status.encrypted,
          mitm_protected:!!status.mitm_protected, bonded:!!status.bonded}})) linkAuthorized = false;
    },
    info:function (id) {
      if (!requestId(id) || !policyValid || (storedKeyMode ? !trusted() : !secure())) return;
      try {
        recount();
        var status = NRF.getSecurityStatus();
        send({kind:"info", request_id:id, schema:schema, logger_version:version,
          firmware:process.env.VERSION, hardware:process.env.BOARD,
          security_proof_mode:proofMode, link_authorized:trusted(), pairing_locked:pairingLocked,
          link_security:{connected:!!status.connected, encrypted:!!status.encrypted,
            mitm_protected:!!status.mitm_protected, bonded:!!status.bonded},
          session_id:session, next_seq:seq, watch_epoch_ms:Math.round(getTime() * 1000),
          mode:backlog ? "bounded_backlog_and_live" : "live_only", active_file:name,
          missed_live_events:missedLive, backlog_stopped:storageStopped,
          backlog_bytes:written, max_backlog_bytes:maxBytes, max_files:maxFiles, file_count:files().length,
          backlog_unstored_events:unstored, trusted_host_configured:!!trustedHost,
          time_sync_enabled:!!trustedHost && config.allowTimeSync === true,
          hrm_window_seconds:60, hrm_period_seconds:600});
      } catch (failure) { storageStopped = true; error(id, "storage_failure"); }
    },
    list:function (id) {
      if (!requestId(id) || !policyValid || (storedKeyMode ? !trusted() : !secure())) return;
      try { manifest(id); } catch (failure) { error(id, "storage_failure"); }
    },
    read:function (id, n, offset, count) {
      if (!requestId(id) || !policyValid || (storedKeyMode ? !trusted() : !secure())) return;
      if (!validName(n) || !integer(offset, 0, maxFile) || !integer(count, 1, 256)) {
        error(id, "invalid_read"); return;
      }
      try {
        if (files().indexOf(n) < 0) { error(id, "missing_file"); return; }
        var reader = S.open(n, "r"), remaining = offset;
        while (remaining > 0) {
          var skipped = reader.read(Math.min(256, remaining));
          if (!skipped) { error(id, "offset_beyond_file"); return; }
          remaining -= skipped.length;
        }
        send({kind:"chunk", request_id:id, name:n, offset:offset, data_b64:btoa(reader.read(count) || "")});
      } catch (failure) { error(id, "storage_failure"); }
    },
    seal:function (id) {
      if (!mutable(id)) return;
      try {
        var previous = session, following = nextSession();
        begin(following, "sealed");
        manifest(id, previous);
      } catch (failure) { storageStopped = true; error(id, "seal_failed"); }
    },
    ack:function (id, n, expectedLength, expectedCRC) {
      if (!mutable(id)) return;
      if (!validName(n) || !integer(expectedLength, 0, maxFile) || !integer(expectedCRC, 0, 4294967295)) {
        error(id, "invalid_ack"); return;
      }
      if (n === name) { error(id, "active_file"); return; }
      var reader, offset = 0, crc = -1;
      function finish(code) { busy = false; if (code) error(id, code); }
      try {
        if (files().indexOf(n) < 0) {
          send({kind:"ack", request_id:id, name:n, length:expectedLength, crc32:expectedCRC, status:"already_absent"});
          return;
        }
        if (length(n) !== expectedLength) { error(id, "length_mismatch"); return; }
        reader = S.open(n, "r");
        busy = true;
      } catch (failure) { finish("storage_failure"); return; }
      function step() {
        try {
          if (!trusted()) { finish("trusted_host_required"); return; }
          var budget = 2048;
          while (offset < expectedLength && budget > 0) {
            var amount = Math.min(256, expectedLength - offset, budget), value = reader.read(amount);
            if (!value || value.length > amount) { finish("incomplete_file"); return; }
            crc = crcChunk(crc, value);
            offset += value.length;
            budget -= value.length;
          }
          if (offset < expectedLength) { setTimeout(step, 0); return; }
          if (((crc ^ -1) >>> 0) !== expectedCRC) { finish("crc_mismatch"); return; }
          if (n === name || length(n) !== expectedLength || !trusted()) { finish("file_changed"); return; }
          // Only the verified, recognised, closed StorageFile can be removed.
          S.open(n, "r").erase();
          if (files().indexOf(n) >= 0) { finish("erase_failed"); return; }
          recount();
          storageStopped = backlog && !room(1);
          if (!storageStopped && backlog && sessionIncomplete) {
            // Never resume a file after skipped sequence numbers. Its saved
            // prefix remains closed; recovery begins with a fresh seq=0 start.
            storageStopped = true;
            var following = nextSession();
            storageStopped = false;
            begin(following, "capacity_recovered");
          }
          busy = false;
          send({kind:"ack", request_id:id, name:n, length:expectedLength, crc32:expectedCRC, status:"erased",
            session_id:session, next_seq:seq, watch_epoch_ms:Math.round(getTime() * 1000)});
        } catch (failure) { finish("ack_failed"); }
      }
      step();
    },
    syncTime:function (id, epochSeconds) {
      if (!mutable(id)) return;
      if (config.allowTimeSync !== true || typeof epochSeconds !== "number" || !isFinite(epochSeconds) ||
          epochSeconds < 1577836800 || epochSeconds > 4102444800) { error(id, "invalid_time_sync"); return; }
      var previous = session, following;
      try { following = nextSession(); } catch (failure) { error(id, "session_unavailable"); return; }
      file = undefined;
      try { setTime(epochSeconds); } catch (failure) {
        begin(following, "clock_sync_failed"); error(id, "clock_sync_failed"); return;
      }
      begin(following, "clock_sync");
      send({kind:"time_sync", request_id:id, previous_session_id:previous, session_id:session,
        watch_epoch_ms:Math.round(getTime() * 1000), next_seq:seq, first_seq:0, last_seq:seq - 1});
    }
  };
  // Espruino defines functions as it parses them, rather than hoisting them.
  trustedHost = address(config.trustedHost);
  if (storedKeyMode && trustedHost && config.lockPairing === true) {
    var options = config.securityOptions;
    var allowedOptions = ["passkey", "display", "keyboard", "mitm", "privacy", "pair", "encryptUart", "bond", "lesc"];
    if (options && typeof options === "object" && !Array.isArray(options) &&
        typeof options.passkey === "string" && options.passkey.length === 6 &&
        !/[^0-9]/.test(options.passkey) && (options.display === true || options.display === 1) &&
        (options.mitm === true || options.mitm === 1) && options.pair === false && options.encryptUart === true &&
        (options.bond === undefined || options.bond === true || options.bond === 1) &&
        (options.keyboard === undefined || options.keyboard === true || options.keyboard === false || options.keyboard === 0 || options.keyboard === 1) &&
        (options.lesc === undefined || options.lesc === true || options.lesc === false || options.lesc === 0 || options.lesc === 1) &&
        Object.keys(options).every(function (key) { return allowedOptions.indexOf(key) >= 0; }) &&
        typeof NRF.setSecurity === "function" && typeof NRF.on === "function") {
      try {
        NRF.on("connect", function () { linkAuthorized = false; });
        NRF.on("disconnect", function () { linkAuthorized = false; });
        NRF.on("security", function () { linkAuthorized = false; });
        NRF.setSecurity(JSON.parse(JSON.stringify(options)));
        pairingLocked = true;
      } catch (failure) { pairingLocked = false; }
    }
  }
  try { recount(); } catch (failure) { storageStopped = true; }
  begin(nextSession(), "loaded");
  Bangle.on("health", function (event) { record("health", JSON.parse(JSON.stringify(event))); });
  function sampleHeartRate() {
    if (Bangle.isCharging()) return;
    Bangle.setHRMPower(true, "healthmon");
    setTimeout(function () { Bangle.setHRMPower(false, "healthmon"); }, 60000);
  }
  sampleHeartRate();
  setInterval(sampleHeartRate, 600000);
})();
