import { defaults } from './config.js';

const formatterCache = new Map();
export function localParts(epochMs, timeZone = 'Europe/London') {
  if (!formatterCache.has(timeZone)) {
    formatterCache.set(timeZone, new Intl.DateTimeFormat('en-GB', {
      timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
    }));
  }
  const parts = Object.fromEntries(formatterCache.get(timeZone).formatToParts(epochMs)
    .filter(part => part.type !== 'literal').map(part => [part.type, Number(part.value)]));
  const wallMs = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
  return { ...parts, weekday: new Date(wallMs).getUTCDay() || 7, wallMs,
    offsetMinutes: Math.round((wallMs - Math.floor(epochMs / 1000) * 1000) / 60_000),
    text: `${pad(parts.hour)}:${pad(parts.minute)}:${pad(parts.second)}`,
    date: `${parts.year}-${pad(parts.month)}-${pad(parts.day)}` };
}
const pad = value => String(value).padStart(2, '0');

export function clockPackets(parts, config = defaults) {
  if (parts.year < 2000 || parts.year > 2099) throw new Error('iPixel clock supports years 2000 to 2099');
  return [
    [0x08, 0, 0x01, 0x80, parts.hour, parts.minute, parts.second, 0],
    [0x0b, 0, 0x06, 0x01, config.clockStyle, 1, Number(config.showDate),
      parts.year - 2000, parts.month, parts.day, parts.weekday],
  ];
}
export function brightnessPacket(brightness) {
  return [0x05, 0, 0x04, 0x80, Math.round(Math.min(100, Math.max(0, brightness)))];
}
export const packetHex = packet => packet.map(byte => byte.toString(16).padStart(2, '0')).join(' ');

export class TimeSource {
  constructor({ demo = true, monotonicMs = 0, epochMs = Date.now(), staleAfterMs = 600_000 } = {}) {
    this.demo = demo;
    this.anchorMs = demo ? epochMs : null;
    this.anchorMono = monotonicMs;
    this.staleAfterMs = staleAfterMs;
    this.lastSuccessMono = null;
    this.lastSample = null;
    this.lastError = null;
    this.version = 0;
  }
  now(monotonicMs) { return this.anchorMs === null ? null : this.anchorMs + monotonicMs - this.anchorMono; }
  accept(sample) {
    this.anchorMs = sample.epochMs;
    this.anchorMono = sample.monotonicMs;
    this.lastSuccessMono = sample.monotonicMs;
    this.lastSample = sample;
    this.lastError = null;
    this.version++;
  }
  fail(error) { this.lastError = error.message; }
  status(monotonicMs) {
    const ageMs = this.lastSuccessMono === null ? null : Math.max(0, monotonicMs - this.lastSuccessMono);
    return { mode: this.demo ? 'demo' : 'ntp',
      state: this.demo ? 'demo' : this.anchorMs === null ? 'waiting' :
        this.lastError || ageMs > this.staleAfterMs ? 'holdover' : 'synchronised',
      ageMs, error: this.lastError, sample: this.lastSample };
  }
}

export class BrightnessController {
  constructor(config = defaults) {
    this.config = config;
    this.filteredLux = null;
    this.smoothedBrightness = null;
    this.lastReadingMono = null;
    this.lastTickMono = null;
    this.lastSent = null;
    this.lastSentMono = -Infinity;
  }
  update(lux, mono) {
    const elapsed = this.lastReadingMono === null ? 0 : Math.max(0, mono - this.lastReadingMono);
    this.lastTickMono = mono;
    this.valid = Number.isFinite(lux) && lux >= 0;
    if (this.valid) {
      this.lastReadingMono = mono;
      const alpha = 1 - Math.exp(-elapsed / (this.config.smoothingSeconds * 1000));
      this.filteredLux = this.filteredLux === null ? lux : this.filteredLux + alpha * (lux - this.filteredLux);
      const cfg = this.config;
      const target = cfg.minBrightness + (cfg.maxBrightness - cfg.minBrightness) *
        Math.log1p(Math.min(lux, cfg.luxCeiling)) / Math.log1p(cfg.luxCeiling);
      this.smoothedBrightness = this.smoothedBrightness === null ? target :
        this.smoothedBrightness + alpha * (target - this.smoothedBrightness);
    }
    const cfg = this.config;
    this.desired = Math.round(this.smoothedBrightness ?? cfg.minBrightness);
    this.stale = this.lastReadingMono === null || mono - this.lastReadingMono > cfg.sensorStaleMs;
    return this.desired;
  }
  shouldSend(mono, force = false) {
    return force || (Math.abs(this.desired - (this.lastSent ?? -Infinity)) >= this.config.brightnessDeadband &&
      mono - this.lastSentMono >= this.config.brightnessIntervalMs);
  }
  sent(mono) { this.lastSent = this.desired; this.lastSentMono = mono; }
}

export class ClockController {
  constructor(source, config = defaults) {
    this.source = source;
    this.config = config;
    this.dimmer = new BrightnessController(config);
    this.connected = true;
    this.needsRestore = true;
    this.lux = 100;
    this.events = [];
    this.sequence = 0;
    this.lastClockMono = -Infinity;
    this.lastSourceVersion = -1;
    this.lastLocalKey = null;
    this.panelAnchor = null;
    this.panelBrightness = 0;
    this.lastTickMono = 0;
  }
  setConnected(connected) {
    if (connected && !this.connected) this.needsRestore = true;
    this.connected = connected;
  }
  record(kind, packet, mono, detail) {
    this.events.unshift({ id: ++this.sequence, kind, hex: packetHex(packet), monotonicMs: mono, detail });
    this.events.length = Math.min(this.events.length, 30);
  }
  tick(mono) {
    this.lastTickMono = mono;
    const epoch = this.source.now(mono);
    const parts = epoch === null ? null : localParts(epoch, this.config.timeZone);
    this.dimmer.update(this.lux, mono);
    if (!this.connected) return;
    const force = this.needsRestore;
    if (this.dimmer.shouldSend(mono, force)) {
      this.panelBrightness = this.dimmer.desired;
      this.record('brightness', brightnessPacket(this.panelBrightness), mono, `${this.panelBrightness}%`);
      this.dimmer.sent(mono);
    }
    const localKey = parts && `${parts.date}/${parts.offsetMinutes}`;
    if (parts && (force || this.source.version !== this.lastSourceVersion || localKey !== this.lastLocalKey ||
      mono - this.lastClockMono >= this.config.clockSyncIntervalMs)) {
      const reason = force ? 'Connect / restore' : localKey !== this.lastLocalKey ? 'Date / timezone change' : 'Time correction';
      for (const packet of clockPackets(parts, this.config)) this.record('clock', packet, mono, `${reason}: ${parts.text}`);
      this.panelAnchor = { wallMs: parts.wallMs, mono };
      this.lastClockMono = mono;
      this.lastSourceVersion = this.source.version;
      this.lastLocalKey = localKey;
    }
    this.needsRestore = false;
  }
  state(mono) {
    const epoch = this.source.now(mono);
    const local = epoch === null ? null : localParts(epoch, this.config.timeZone);
    const panelDate = this.panelAnchor && new Date(this.panelAnchor.wallMs + mono - this.panelAnchor.mono);
    const panelText = panelDate ? `${pad(panelDate.getUTCHours())}:${pad(panelDate.getUTCMinutes())}:${pad(panelDate.getUTCSeconds())}` : '--:--:--';
    return {
      source: this.source.status(mono), timeZone: this.config.timeZone, utc: epoch === null ? null : new Date(epoch).toISOString(),
      local, connected: this.connected, clockSetAgeMs: this.panelAnchor ? mono - this.panelAnchor.mono : null,
      sensor: { lux: this.lux, filteredLux: this.dimmer.filteredLux, valid: this.dimmer.valid, stale: this.dimmer.stale },
      brightness: { desired: this.dimmer.desired, applied: this.panelBrightness },
      panel: { width: 96, height: 16, text: panelText }, events: this.events,
    };
  }
}
