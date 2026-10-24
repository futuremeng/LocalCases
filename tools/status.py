#!/usr/bin/env python3
"""Summarize download progress/ETA from the downloader log.

Usage: status.py [LOG]
"""
import pathlib
import re
import sys
import time

UNITS = {'B': 1, 'K': 1024, 'M': 1024**2, 'G': 1024**3, 'T': 1024**4}


def to_bytes(num, unit):
    return float(num) * UNITS[unit]


def human(n):
    for u in ('B', 'K', 'M', 'G', 'T'):
        if n < 1024:
            return f'{n:.2f}{u}'
        n /= 1024
    return f'{n:.2f}P'


def main(log_path='tools/dl.log'):
    pat = re.compile(
        r'^\[(?P<ts>[\d\- :]+)\] state=(?P<state>\S+) progress=(?P<pct>[\d.]+)% '
        r'done=(?P<done>[\d.]+)(?P<du>[BKMG])?/(?P<total>[\d.]+)(?P<tu>[BKMG])? .*? '
        r'dl=(?P<dl>[\d.]+)(?P<dlu>[BKMG])/s ul=(?P<ul>[\d.]+)(?P<ulu>[BKMG])/s '
        r'peers=(?P<peers>\d+)')
    lines = [l for l in pathlib.Path(log_path).read_text(errors='replace')
             .splitlines() if 'state=' in l]
    if not lines:
        print('no status lines yet in', log_path)
        return 1
    last = None
    samples = []
    for line in lines:
        m = pat.match(line)
        if m:
            last = m
            try:
                t = time.mktime(time.strptime(m['ts'], '%Y-%m-%d %H:%M:%S'))
                samples.append((t, to_bytes(m['done'], m['du'] or 'B')))
            except ValueError:
                pass
    if last is None:
        print('could not parse status lines; last raw line:')
        print(lines[-1])
        return 1
    g = last.groupdict()
    done = to_bytes(g['done'], g['du'] or 'B')
    total = to_bytes(g['total'], g['tu'] or 'B')
    rate = to_bytes(g['dl'], g['dlu'])
    remaining = total - done

    def avg_rate(window):
        """Bytes/s averaged over the last `window` seconds of the log."""
        if len(samples) < 2:
            return 0.0
        t_end, d_end = samples[-1]
        start = [(t, d) for t, d in samples if t >= t_end - window]
        if len(start) < 2:
            return 0.0
        t0, d0 = start[0]
        return (d_end - d0) / (t_end - t0) if t_end > t0 else 0.0

    inst = rate
    recent = avg_rate(600)
    overall = avg_rate(10 ** 9)
    primary = recent or overall or inst

    def eta_h(r):
        return remaining / r / 3600 if r > 0 else float('inf')

    print(f'last update : {g["ts"]}')
    print(f'state       : {g["state"]}   peers={g["peers"]}')
    print(f'progress    : {float(g["pct"]):.4f}%  {human(done)} / {human(total)}')
    print(f'rate        : instant {human(inst)}/s | last10min {human(recent)}/s '
          f'| overall {human(overall)}/s')
    print(f'remaining   : {human(remaining)}  ->  ETA ~{eta_h(primary):.1f} h '
          f'(~{eta_h(primary) / 24:.1f} days)  [instant would say '
          f'~{eta_h(inst):.1f} h]')
    stale = time.time() - time.mktime(time.strptime(g['ts'], '%Y-%m-%d %H:%M:%S'))
    if stale > 300:
        print(f'WARNING: log is {stale / 60:.1f} min old — the downloader may be dead; '
              f'check `pgrep -af download_torrent.py`')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else 'tools/dl.log'))
