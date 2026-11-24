import { readFile } from 'node:fs/promises';

export const defaults = Object.freeze({
  port: 8765, ntpHost: 'pi-gps.home.arpa', ntpPort: 123,
  ntpIntervalMs: 300_000, ntpTimeoutMs: 2000, timeZone: 'Europe/London',
  clockSyncIntervalMs: 300_000, minBrightness: 3, maxBrightness: 80,
  luxCeiling: 500, smoothingSeconds: 5, brightnessDeadband: 2,
  brightnessIntervalMs: 3000, sensorStaleMs: 15_000, clockStyle: 0, showDate: false,
});

export function validateConfig(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('Config must be an object');
  for (const key of Object.keys(input)) {
    if (!Object.hasOwn(defaults, key)) throw new Error(`Unknown config option: ${key}`);
  }
  const config = { ...defaults, ...input };
  const ranges = {
    port: [1, 65535], ntpPort: [1, 65535], ntpIntervalMs: [16_000, 86_400_000],
    ntpTimeoutMs: [100, 30_000], clockSyncIntervalMs: [1000, 86_400_000],
    minBrightness: [1, 100], maxBrightness: [1, 100], luxCeiling: [1, 100_000],
    smoothingSeconds: [0.1, 60], brightnessDeadband: [1, 100],
    brightnessIntervalMs: [1000, 60_000], sensorStaleMs: [2000, 300_000], clockStyle: [0, 7],
  };
  for (const [key, [min, max]] of Object.entries(ranges)) {
    if (!Number.isFinite(config[key]) || config[key] < min || config[key] > max) {
      throw new Error(`${key} must be a number from ${min} to ${max}`);
    }
  }
  for (const key of ['port', 'ntpPort', 'minBrightness', 'maxBrightness', 'brightnessDeadband', 'clockStyle']) {
    if (!Number.isInteger(config[key])) throw new Error(`${key} must be an integer`);
  }
  if (config.minBrightness > config.maxBrightness) throw new Error('minBrightness exceeds maxBrightness');
  if (typeof config.ntpHost !== 'string' || !config.ntpHost.trim()) throw new Error('ntpHost is required');
  if (typeof config.showDate !== 'boolean') throw new Error('showDate must be true or false');
  if (typeof config.timeZone !== 'string') throw new Error('timeZone must be a timezone name');
  new Intl.DateTimeFormat('en-GB', { timeZone: config.timeZone });
  return config;
}

export async function loadConfig(path = new URL('../config.local.json', import.meta.url)) {
  try { return validateConfig(JSON.parse(await readFile(path, 'utf8'))); }
  catch (error) { if (error.code === 'ENOENT') return { ...defaults }; throw error; }
}
