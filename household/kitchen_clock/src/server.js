import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { performance } from 'node:perf_hooks';
import { pathToFileURL } from 'node:url';
import { loadConfig, validateConfig } from './config.js';
import { ClockController, TimeSource } from './clock.js';
import { queryNtp } from './ntp.js';

const staticFiles = new Map([
  ['/', ['index.html', 'text/html; charset=utf-8']],
  ['/app.js', ['app.js', 'text/javascript; charset=utf-8']],
  ['/style.css', ['style.css', 'text/css; charset=utf-8']],
]);
const scenarios = {
  spring: Date.parse('2026-03-29T00:59:55Z'),
  autumn: Date.parse('2026-10-25T00:59:55Z'),
};

export async function startServer({ config: input = {}, demo = true, port } = {}) {
  const config = validateConfig(input);
  const source = new TimeSource({ demo, monotonicMs: performance.now(), staleAfterMs: config.ntpIntervalMs * 2 });
  const controller = new ClockController(source, config);
  controller.tick(performance.now());
  let pollTimer;
  let stopped = false;
  const json = (response, status, data) => {
    response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
    response.end(JSON.stringify(data));
  };
  const server = http.createServer(async (request, response) => {
    try {
      const pathname = new URL(request.url, 'http://localhost').pathname;
      if (request.method === 'GET' && pathname === '/api/state') {
        return json(response, 200, { ...controller.state(performance.now()), ntpHost: config.ntpHost });
      }
      if (request.method === 'POST' && pathname === '/api/control') {
        const expectedOrigin = `http://${request.headers.host}`;
        if ((request.headers.origin && request.headers.origin !== expectedOrigin) ||
          request.headers['content-type']?.split(';')[0] !== 'application/json') {
          return json(response, 403, { error: 'Use a same-origin JSON request' });
        }
        let raw = '';
        for await (const chunk of request) {
          raw += chunk;
          if (raw.length > 2048) return json(response, 413, { error: 'Request too large' });
        }
        let body;
        try { body = JSON.parse(raw); } catch { return json(response, 400, { error: 'Invalid JSON' }); }
        if (!body || typeof body !== 'object' || Array.isArray(body) ||
          Object.keys(body).some(key => !['lux', 'connected', 'scenario'].includes(key))) {
          return json(response, 400, { error: 'Expected lux, connected or scenario controls' });
        }
        if ('lux' in body && body.lux !== null && (!Number.isFinite(body.lux) || body.lux < 0 || body.lux > 100_000)) {
          return json(response, 400, { error: 'Lux must be null (sensor fault) or a number from 0 to 100000' });
        }
        if ('connected' in body && typeof body.connected !== 'boolean') {
          return json(response, 400, { error: 'connected must be true or false' });
        }
        if ('scenario' in body && (!demo || !['live', 'spring', 'autumn'].includes(body.scenario))) {
          return json(response, 400, { error: 'Time scenarios are available only in demo mode' });
        }
        if ('lux' in body) controller.lux = body.lux;
        if ('connected' in body) controller.setConnected(body.connected);
        if ('scenario' in body) {
          source.anchorMs = body.scenario === 'live' ? Date.now() : scenarios[body.scenario];
          source.anchorMono = performance.now();
          source.version++;
        }
        controller.tick(performance.now());
        return json(response, 200, { ok: true });
      }
      if (request.method === 'GET' && staticFiles.has(pathname)) {
        const [name, type] = staticFiles.get(pathname);
        const body = await readFile(new URL(`../simulator/${name}`, import.meta.url));
        response.writeHead(200, {
          'Content-Type': type, 'Cache-Control': 'no-cache',
          'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'",
          'X-Content-Type-Options': 'nosniff',
        });
        return response.end(body);
      }
      json(response, 404, { error: 'Not found' });
    } catch (error) { json(response, 500, { error: error.message }); }
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port ?? config.port, '127.0.0.1', resolve);
  });
  const ticker = setInterval(() => controller.tick(performance.now()), 100);
  async function pollNtp() {
    try {
      const sample = await queryNtp({ host: config.ntpHost, port: config.ntpPort, timeoutMs: config.ntpTimeoutMs });
      if (stopped) return;
      const year = new Date(sample.epochMs).getUTCFullYear();
      if (year < 2000 || year > 2099) throw new Error('NTP time is outside the panel calendar range (2000 to 2099)');
      source.accept(sample);
      controller.tick(performance.now());
    } catch (error) { if (!stopped) source.fail(error); }
    if (!stopped) pollTimer = setTimeout(pollNtp, source.lastError ? Math.min(16_000, config.ntpIntervalMs) : config.ntpIntervalMs);
  }
  if (!demo) void pollNtp();
  return { server, controller, source, config, url: `http://127.0.0.1:${server.address().port}`,
    async close() {
      stopped = true;
      clearInterval(ticker);
      clearTimeout(pollTimer);
      await new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
    },
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const unknownArgs = process.argv.slice(2).filter(arg => arg !== '--ntp');
    if (unknownArgs.length) throw new Error(`Unknown argument: ${unknownArgs.join(' ')}`);
    const app = await startServer({ config: await loadConfig(), demo: !process.argv.includes('--ntp') });
    console.log(`Kitchen clock emulator: ${app.url}`);
    console.log(app.source.demo ? 'DEMO: PC time, simulated panel and light sensor.' :
      `NTP: ${app.config.ntpHost}:${app.config.ntpPort}; simulated panel and light sensor. Waiting for a valid response.`);
    let closing = false;
    const close = async () => { if (closing) return; closing = true; await app.close(); };
    process.on('SIGINT', close);
    process.on('SIGTERM', close);
  } catch (error) { console.error(error.message); process.exitCode = 1; }
}
