/* Synthetic fixture for the actual Espruino interpreter, not Node's JS engine.
 * check_bangle_logger_espruino.py inserts the production source at the marker.
 * All Storage, radio, clock, sensor and timer operations below are RAM mocks.
 */
(function () {
  var host = "AA:BB:CC:DD:EE:01", old = "hmon-0000000000000001.log";
  var config = {backlog:true, maxBytes:262144, trustedHost:host, allowTimeSync:true};
  var data = {}, frames = [], handlers = {}, timers = [], clockChanges = [];
  var security = {connected:true, encrypted:true, mitm_protected:true, bonded:true,
    connected_addr:host.toLowerCase() + " public"};
  var epoch = 1735689600;
  data[old] = "123456789";
  data[old + ".unrelated"] = "preserve";
  function check(ok, message) { if (!ok) throw new Error(message); }
  function last() { return JSON.parse(frames[frames.length - 1].slice(6)); }
  function drain() {
    for (var n = 0; n < 1000; n++) {
      var found = -1;
      for (var i = 0; i < timers.length; i++) {
        if (!timers[i].interval && timers[i].delay === 0) { found = i; break; }
      }
      if (found < 0) return;
      timers.splice(found, 1)[0].callback();
    }
    throw new Error("Unbounded synthetic timer queue");
  }
  var storage = {
    readJSON:function () { return config; },
    getFree:function () { return 1000000; },
    list:function (pattern) {
      return Object.keys(data).filter(function (name) { return pattern.test(name); });
    },
    open:function (name, mode) {
      check(mode === "a" || mode === "r", "Unexpected overwrite");
      var cursor = 0;
      return {
        getLength:function () { return (data[name] || "").length; },
        write:function (text) {
          check(mode === "a", "Write through read handle");
          data[name] = (data[name] || "") + text;
        },
        read:function (count) {
          check(mode === "r", "Read through append handle");
          var text = (data[name] || "").slice(cursor, cursor + count);
          cursor += text.length;
          return text || undefined;
        },
        erase:function () { check(mode === "r", "Unexpected erase handle"); delete data[name]; }
      };
    }
  };
  var require = function (name) { check(name === "Storage", "Unexpected module"); return storage; };
  var radioHandlers = {}, appliedOptions;
  var NRF = {getSecurityStatus:function () { return security; },
    on:function (name, callback) { radioHandlers[name] = callback; },
    setSecurity:function (options) { appliedOptions = options; }};
  var Bluetooth = {println:function (line) { frames.push(line); }};
  var Bangle = {
    isCharging:function () { return false; },
    on:function (name, callback) { handlers[name] = callback; },
    setHRMPower:function () {}
  };
  var E = {getBattery:function () { return 90; }};
  var process = {env:{VERSION:"2v29", BOARD:"BANGLEJS2"}};
  var getTime = function () { return epoch; };
  var setTime = function (value) { epoch = value; clockChanges.push(value); };
  var setInterval = function (callback, delay) { timers.push({callback:callback, delay:delay, interval:true}); };
  var setTimeout = function (callback, delay) { timers.push({callback:callback, delay:delay, interval:false}); };

  function loadLogger() {
    /*__LOGGER_SOURCE__*/
  }
  loadLogger();

  var api = global.HMON;
  check(!!api, "Logger did not initialise");
  api.info("info");
  check(last().trusted_host_configured === true, "Trusted address rejected");
  check(last().file_count === 2, "Owned-file validation or Storage filtering failed");
  handlers.health({steps:0, bpm:71.5, bpmConfidence:88, future:"\u00ff\u20ac"});
  check(last().record.payload.future === "\u00ff\u20ac", "Unicode payload changed");
  for (var f = 0; f < frames.length; f++) {
    for (var c = 0; c < frames[f].length; c++) check(frames[f].charCodeAt(c) < 127, "Non-ASCII UART frame");
  }
  var count = frames.length;
  api.info("invalid id");
  check(frames.length === count, "Invalid request id accepted");
  api.ack("ack", old, 9, 0xCBF43926);
  drain();
  check(last().status === "erased" && data[old] === undefined, "Exact CRC ACK failed");
  check(data[old + ".unrelated"] === "preserve", "Lookalike file changed");
  security.connected_addr = "AA:BB:CC:DD:EE:02 public";
  api.syncTime("time", 1767225600);
  check(clockChanges.length === 0, "Foreign host changed clock");
  security.connected_addr = host + " random";
  api.syncTime("time", 1767225600);
  check(clockChanges.length === 1 && last().kind === "time_sync", "Trusted clock sync failed");
  check(timers.filter(function (timer) { return timer.interval; }).length === 1, "Duplicated sampling timer");
  global.HMON = undefined;
  frames = []; handlers = {}; timers = []; clockChanges = [];
  security.bonded = false;
  config.securityProofMode = "stored-ltk-v1";
  config.lockPairing = true;
  config.securityOptions = {passkey:"123456", display:1, mitm:1, pair:false, encryptUart:true};
  data[old] = "123456789";
  loadLogger();
  api = global.HMON;
  check(appliedOptions.pair === false && appliedOptions.encryptUart === true &&
    appliedOptions.passkey === config.securityOptions.passkey, "Complete reviewed lock options not retained");
  api.info("blocked"); api.read("blocked", old, 0, 9); api.ack("blocked", old, 9, 0xCBF43926);
  check(frames.length === 0 && data[old] === "123456789", "Stored-key mode accepted data before authorization");
  api.authorizeStoredKey("invalid");
  check(frames.length === 0, "Malformed authorization id accepted");
  api.authorizeStoredKey("0123456789abcdef0123456789abcdef");
  check(last().kind === "link_authorized" && last().link_security.bonded === false,
    "Stored-key authorization changed the actual diagnostic");
  api.info("info");
  check(last().link_authorized === true && last().security_proof_mode === "stored-ltk-v1",
    "Stored-key policy metadata differs");
  api.ack("ack", old, 9, 0xCBF43926); drain();
  check(last().status === "erased" && data[old] === undefined, "Authorized exact ACK failed");
  count = frames.length;
  radioHandlers.disconnect();
  api.info("blocked"); api.syncTime("blocked", 1767225601);
  check(frames.length === count && clockChanges.length === 0, "Authorization survived disconnect");
  global.HMON = undefined;
  result = true;
})();
