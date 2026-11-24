import dgram from 'node:dgram';
import { performance } from 'node:perf_hooks';

const NTP_EPOCH_SECONDS = 2_208_988_800;
const ERA_SECONDS = 2 ** 32;

export function writeTimestamp(packet, offset, unixMs) {
  const seconds = unixMs / 1000 + NTP_EPOCH_SECONDS;
  const whole = Math.floor(seconds);
  packet.writeUInt32BE(((whole % ERA_SECONDS) + ERA_SECONDS) % ERA_SECONDS, offset);
  packet.writeUInt32BE(Math.floor((seconds - whole) * ERA_SECONDS), offset + 4);
}

export function readTimestamp(packet, offset, pivotMs) {
  const seconds = packet.readUInt32BE(offset);
  const fraction = packet.readUInt32BE(offset + 4) / ERA_SECONDS;
  const pivot = pivotMs / 1000 + NTP_EPOCH_SECONDS;
  const era = Math.round((pivot - seconds - fraction) / ERA_SECONDS);
  return (seconds + fraction + era * ERA_SECONDS - NTP_EPOCH_SECONDS) * 1000;
}

export function createRequest(unixMs) {
  const request = Buffer.alloc(48);
  request[0] = 0x23; // LI=0, NTP version 4, client mode 3.
  writeTimestamp(request, 40, unixMs);
  return request;
}

export function parseReply(reply, request, sentMs, receivedMs) {
  if (reply.length < 48) throw new Error('NTP response shorter than 48 bytes');
  const version = (reply[0] >> 3) & 7;
  if ((reply[0] & 7) !== 4 || ![3, 4].includes(version)) throw new Error('Not an NTP v3/v4 server response');
  if ((reply[0] >> 6) === 3) throw new Error('NTP server is unsynchronised');
  if (reply[1] === 0) throw new Error(`NTP kiss-of-death: ${reply.toString('ascii', 12, 16)}`);
  if (reply[1] > 15) throw new Error('Invalid NTP stratum');
  if (!reply.subarray(24, 32).equals(request.subarray(40, 48))) throw new Error('NTP originate timestamp mismatch');
  if (reply.subarray(32, 40).equals(Buffer.alloc(8)) || reply.subarray(40, 48).equals(Buffer.alloc(8))) {
    throw new Error('NTP server returned a zero timestamp');
  }
  const receivedAtServer = readTimestamp(reply, 32, sentMs);
  const sentAtServer = readTimestamp(reply, 40, sentMs);
  const delayMs = (receivedMs - sentMs) - (sentAtServer - receivedAtServer);
  if (sentAtServer < receivedAtServer - 1 || delayMs < -1) throw new Error('Inconsistent NTP timestamps');
  const offsetMs = ((receivedAtServer - sentMs) + (sentAtServer - receivedMs)) / 2;
  return {
    epochMs: receivedMs + offsetMs, offsetMs, roundTripMs: Math.max(0, delayMs),
    stratum: reply[1], reference: reply.toString('ascii', 12, 16).replace(/[^\x20-\x7e]/g, '.'),
  };
}

// A connected UDP socket accepts datagrams only from this resolved peer and port.
// This is a simple LAN SNTP client, not a full NTP clock discipline or NTS client.
export function queryNtp({ host, port = 123, timeoutMs = 2000 }) {
  return new Promise((resolve, reject) => {
    const socket = dgram.createSocket('udp4');
    let finished = false;
    let request, sentMs, sentMono;
    const finish = (error, sample) => {
      if (finished) return;
      finished = true;
      clearTimeout(timeout);
      try { socket.close(); } catch { /* DNS/connect may fail before binding. */ }
      if (error) reject(error); else resolve(sample);
    };
    const timeout = setTimeout(() => finish(new Error(`NTP timeout: ${host}:${port}`)), timeoutMs);
    socket.on('error', error => finish(error));
    socket.on('message', reply => {
      const receivedMono = performance.now();
      try {
        const sample = parseReply(reply, request, sentMs, sentMs + receivedMono - sentMono);
        finish(null, { ...sample, monotonicMs: receivedMono });
      } catch (error) { finish(error); }
    });
    socket.connect(port, host, () => {
      if (finished) return;
      sentMs = Date.now();
      sentMono = performance.now();
      request = createRequest(sentMs);
      socket.send(request, error => { if (error) finish(error); });
    });
  });
}
