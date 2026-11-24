import assert from 'node:assert/strict';
import dgram from 'node:dgram';
import { once } from 'node:events';
import test from 'node:test';
import { createRequest, parseReply, queryNtp, readTimestamp, writeTimestamp } from '../src/ntp.js';

function replyFor(request, receivedMs, transmittedMs = receivedMs) {
  const reply = Buffer.alloc(48);
  reply[0] = 0x24;
  reply[1] = 1;
  reply.write('GPS\0', 12, 'ascii');
  request.copy(reply, 24, 40, 48);
  writeTimestamp(reply, 32, receivedMs);
  writeTimestamp(reply, 40, transmittedMs);
  return reply;
}

async function responder(t, respond) {
  const server = dgram.createSocket('udp4');
  server.bind(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  server.on('message', (request, peer) => respond(server, request, peer));
  return { host: '127.0.0.1', port: server.address().port, timeoutMs: 500 };
}

test('timestamps retain fractional seconds across the 2036 NTP era rollover', () => {
  for (const iso of ['2026-11-24T17:23:45.125Z', '2036-02-07T06:28:15.875Z',
    '2036-02-07T06:28:16.125Z', '2070-01-01T00:00:00.500Z']) {
    const epoch = Date.parse(iso);
    const packet = Buffer.alloc(8);
    writeTimestamp(packet, 0, epoch);
    assert.ok(Math.abs(readTimestamp(packet, 0, epoch) - epoch) < 0.001, iso);
  }
});

test('NTP computes clock offset and network delay using all four timestamps', () => {
  const sentMs = Date.parse('2026-11-24T17:00:00Z');
  const request = createRequest(sentMs);
  const sample = parseReply(replyFor(request, sentMs + 1010, sentMs + 1012), request, sentMs, sentMs + 22);
  assert.equal(request[0], 0x23);
  assert.equal(sample.stratum, 1);
  assert.ok(Math.abs(sample.offsetMs - 1000) < 0.001);
  assert.ok(Math.abs(sample.roundTripMs - 20) < 0.001);
  assert.ok(Math.abs(sample.epochMs - (sentMs + 1022)) < 0.001);
});

test('NTP rejects truncated, unrelated and unhealthy server replies', () => {
  const sentMs = Date.parse('2026-11-24T17:00:00Z');
  const request = createRequest(sentMs);
  const cases = [
    ['short', reply => reply.subarray(0, 47), /shorter/],
    ['client mode', reply => { reply[0] = 0x23; return reply; }, /server response/],
    ['unsupported version', reply => { reply[0] = 0x14; return reply; }, /server response/],
    ['unsynchronised leap indicator', reply => { reply[0] |= 0xc0; return reply; }, /unsynchronised/],
    ['kiss of death', reply => { reply[1] = 0; reply.write('RATE', 12); return reply; }, /kiss-of-death: RATE/],
    ['invalid stratum', reply => { reply[1] = 16; return reply; }, /stratum/],
    ['wrong origin', reply => { reply[31] ^= 1; return reply; }, /originate/],
    ['zero receive time', reply => { reply.fill(0, 32, 40); return reply; }, /zero timestamp/],
    ['zero transmit time', reply => { reply.fill(0, 40, 48); return reply; }, /zero timestamp/],
    ['server time goes backwards', reply => { writeTimestamp(reply, 40, sentMs - 1000); return reply; }, /Inconsistent/],
  ];
  for (const [name, change, pattern] of cases) {
    assert.throws(() => parseReply(change(replyFor(request, sentMs + 10)), request, sentMs, sentMs + 20), pattern, name);
  }
});

test('UDP query receives a real local response and anchors its sample monotonically', async t => {
  const options = await responder(t, (server, request, peer) => {
    server.send(replyFor(request, Date.now() + 1250), peer.port, peer.address);
  });
  const sample = await queryNtp(options);
  assert.equal(sample.stratum, 1);
  assert.match(sample.reference, /^GPS/);
  assert.ok(Math.abs(sample.offsetMs - 1250) < 100, `offset ${sample.offsetMs}`);
  assert.ok(sample.roundTripMs >= 0);
  assert.ok(Number.isFinite(sample.monotonicMs));
});

test('connected UDP ignores a response from a different source port', async t => {
  const impostor = dgram.createSocket('udp4');
  impostor.bind(0, '127.0.0.1');
  await once(impostor, 'listening');
  t.after(() => new Promise(resolve => impostor.close(resolve)));
  const options = await responder(t, (server, request, peer) => {
    impostor.send(replyFor(request, Date.now() + 60_000), peer.port, peer.address);
    setTimeout(() => server.send(replyFor(request, Date.now()), peer.port, peer.address), 20);
  });
  const sample = await queryNtp(options);
  assert.ok(Math.abs(sample.offsetMs) < 100, `accepted unrelated peer: offset ${sample.offsetMs}`);
});

test('UDP query reports bad origin, KoD and unsynchronised responses', async t => {
  for (const [name, change, pattern] of [
    ['origin', reply => { reply[24] ^= 1; }, /originate/],
    ['KoD', reply => { reply[1] = 0; reply.write('RATE', 12); }, /kiss-of-death/],
    ['unsynchronised', reply => { reply[0] |= 0xc0; }, /unsynchronised/],
  ]) {
    await t.test(name, async child => {
      const options = await responder(child, (server, request, peer) => {
        const reply = replyFor(request, Date.now());
        change(reply);
        server.send(reply, peer.port, peer.address);
      });
      await assert.rejects(queryNtp(options), pattern);
    });
  }
});

test('UDP query times out when a server is reachable but sends no response', async t => {
  const options = await responder(t, () => {});
  await assert.rejects(queryNtp({ ...options, timeoutMs: 30 }), /NTP timeout/);
});
