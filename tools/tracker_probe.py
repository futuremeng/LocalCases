#!/usr/bin/env python3
"""Probe public trackers over UDP/HTTP to check swarm health (stdlib only).

Sends a BitTorrent connect+announce to each UDP tracker and an HTTP GET
announce to each HTTP tracker, then prints how many complete peers (seeders)
each tracker reports for this torrent.
"""
import pathlib
import socket
import struct
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from inspect_torrent import bdecode  # noqa: E402


def info_hash(raw_torrent: bytes) -> bytes:
    meta, _ = bdecode(raw_torrent)
    info = meta[b'info']
    # re-encode exactly the bytes of the info dict
    start = raw_torrent.index(b'4:info') + len(b'4:info')
    end = len(raw_torrent)
    # find the true end by decoding with position tracking
    _, pos = bdecode(raw_torrent, start)
    import hashlib
    return hashlib.sha1(raw_torrent[start:pos]).digest()


def udp_announce(host, port, ih, timeout=15):
    try:
        ip = socket.gethostbyname(host)
    except Exception as exc:  # noqa: BLE001
        return None, f'DNS {type(exc).__name__}: {exc}'
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        conn = struct.pack('>qI', 0, 0) + b'\x00' * 16 + struct.pack('>I', 0x12345678)
        s.sendto(conn, (ip, port))
        data = s.recv(65535)
        if len(data) < 16 or struct.unpack('>II', data[:8])[1] != 0x00000000:
            return None, 'bad connect response'
        action, tid, cid = struct.unpack('>IIq', data[:16])
        req = struct.pack('>qI', cid, 1) + ih + b'-probe00000000000000' + \
            struct.pack('>QQQIIIIH', 0, 0, 100 * 1024**3, 0, 0, 0x12345678, 50, 6881)
        s.sendto(req, (ip, port))
        data = s.recv(65535)
        if len(data) < 20:
            return None, 'short announce response'
        action, tid, interval, leech, complete = struct.unpack('>IIIII', data[:20])
        if action != 1:
            msg = data[16:] if len(data) > 16 else b''
            return None, f'error: {msg[:120]!r}'
        peers = []
        for i in range(16, len(data), 6):
            chunk = data[i:i + 6]
            if len(chunk) < 6:
                break
            p4, pport = struct.unpack('>4sH', chunk)
            peers.append((socket.inet_ntoa(p4), pport))
        return (complete, leech, peers), 'ok'
    except Exception as exc:  # noqa: BLE001
        return None, f'{type(exc).__name__}: {exc}'
    finally:
        s.close()


def http_announce(url, ih, timeout=15):
    q = urllib.parse.urlencode({
        'info_hash': ih, 'peer_id': b'-probe00000000000000', 'port': 6881,
        'uploaded': 0, 'left': 100 * 1024**3, 'downloaded': 0, 'compact': 1,
        'numwant': 50,
        'event': 'started', 'key': '0123456789abcdef',
    })
    sep = '&' if '?' in url else '?'
    try:
        with urllib.request.urlopen(url + sep + q, timeout=timeout) as r:
            body = r.read()
        import re
        comp = re.search(rb'complete(?:\s+i)?i?(\d+)e?', body) or re.search(rb'complete(\d+)', body)
        return (int(comp.group(1)) if comp else -1, body[:200]), 'ok'
    except Exception as exc:  # noqa: BLE001
        return None, f'{type(exc).__name__}: {exc}'


def probe_one(url, ih):
    if url.startswith('udp://'):
        authority = url[6:].split('/', 1)[0]
        host, _, port = authority.rpartition(':')
        host = host or authority
        res, status = udp_announce(host, int(port or 6969), ih)
        if res:
            complete, leech, peers = res
            return url, f'seeders={complete} leechers={leech} peers_returned={len(peers)}', complete
        return url, f'FAIL {status}', 0
    if url.startswith('http'):
        res, status = http_announce(url, ih)
        if res:
            return url, f'{res[1]!r}', max(res[0], 0)
        return url, f'FAIL {status}', 0
    return url, 'skipped (unsupported scheme)', 0


def main(path):
    from concurrent.futures import ThreadPoolExecutor
    raw = pathlib.Path(path).read_bytes()
    ih = info_hash(raw)
    meta, _ = bdecode(raw)
    print('info_hash:', ih.hex())
    tiers = meta.get(b'announce-list') or [[meta[b'announce']]]
    urls = [u.decode() for tier in tiers for u in tier]
    with ThreadPoolExecutor(max_workers=12) as ex:
        results = list(ex.map(lambda u: probe_one(u, ih), urls))
    total_seed = 0
    for url, status, seeds in results:
        total_seed += seeds
        print(f'{url:55s} {status}')
    print('sum of reported seeders:', total_seed)
    print('\n== DHT bootstrap nodes (UDP ping) ==')
    nodes = ['router.bittorrent.com', 'router.utorrent.com', 'dht.transmissionbt.com',
             'router.libtorrent.org', 'dht.libtorrent.org']
    with ThreadPoolExecutor(max_workers=8) as ex:
        for node, status in ex.map(lambda h: dht_probe(h), nodes):
            print(f'{node:30s} {status}')


def dht_probe(host, port=6881, timeout=15):
    try:
        ip = socket.gethostbyname(host)
    except Exception as exc:  # noqa: BLE001
        return host, f'DNS {type(exc).__name__}'
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        payload = b'd1:rd2:id12:aaaaaaaaaaaae1:q4:ping1:t4:aaaa1:y1:qe'
        s.sendto(payload, (ip, port))
        data = s.recv(65535)
        return host, f'reply {len(data)} bytes: {data[:60]!r}'
    except Exception as exc:  # noqa: BLE001
        return host, f'FAIL {type(exc).__name__}'
    finally:
        s.close()


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '810air.torrent')
