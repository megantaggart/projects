"""Secret-free synthetic public egress probe for an isolated acceptance pod.

No credentials, proxy discovery, application files or response bodies are used.
Only TCP/TLS/HTTP and UDP DNS success booleans leave the process. This helper
does not change the VPN, firewall, cluster or host services.
"""

import json
import os
import socket
import ssl
import struct


QUESTION = b'\x07example\x03com\x00\x00\x01\x00\x01'


def valid_dns_response(packet, transaction):
    if len(packet) < 12 + len(QUESTION):
        return False
    ident, flags, questions, answers, _, _ = struct.unpack('!HHHHHH', packet[:12])
    return (ident == transaction and flags & 0x8000 != 0
            and flags & 0x780F == 0 and flags & 0x0200 == 0
            and questions == 1 and answers > 0
            and packet[12:12 + len(QUESTION)] == QUESTION)


def udp_dns(resolver):
    transaction = int.from_bytes(os.urandom(2), 'big')
    query = struct.pack('!HHHHHH', transaction, 0x0100, 1, 0, 0, 0) + QUESTION
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(3)
            client.connect((resolver, 53))
            client.send(query)
            packet = client.recv(4096)
        return valid_dns_response(packet, transaction)
    except OSError:
        return False


def tcp_tls_head():
    try:
        context = ssl.create_default_context()
        with socket.create_connection(('1.1.1.1', 443), timeout=3) as raw:
            with context.wrap_socket(raw, server_hostname='cloudflare-dns.com') as client:
                client.settimeout(3)
                client.sendall(b'HEAD / HTTP/1.1\r\nHost: cloudflare-dns.com\r\nConnection: close\r\n\r\n')
                # Stop at the first status line; neither headers nor a body are
                # retained or returned. TLS verification is enabled above.
                status = bytearray()
                while len(status) < 128 and not status.endswith(b'\r\n'):
                    chunk = client.recv(1)
                    if not chunk:
                        break
                    status.extend(chunk)
        parts = bytes(status).split()
        return (len(parts) >= 2 and parts[0] in {b'HTTP/1.0', b'HTTP/1.1'}
                and parts[1].isdigit() and 100 <= int(parts[1]) <= 599)
    except (OSError, ValueError):
        return False


def cluster_dns():
    try:
        return bool(socket.getaddrinfo('kubernetes.default.svc.cluster.local.', 443,
                                      socket.AF_INET, socket.SOCK_STREAM))
    except OSError:
        return False


def public_dns():
    try:
        return bool(socket.getaddrinfo('example.com', 443,
                                      socket.AF_INET, socket.SOCK_STREAM))
    except OSError:
        return False


def probe():
    return {'tcp_tls_head': tcp_tls_head(),
            'udp_dns_primary': udp_dns('1.1.1.1'),
            'udp_dns_secondary': udp_dns('9.9.9.9'),
            'cluster_dns': cluster_dns(), 'public_dns': public_dns()}


if __name__ == '__main__':
    print(json.dumps(probe()))
