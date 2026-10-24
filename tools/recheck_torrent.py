#!/usr/bin/env python3
"""Authoritative integrity check: have libtorrent re-hash every piece on disk.

Stronger than comparing file sizes: it verifies all piece hashes against the
torrent. Deliberately does NOT load resume data — adding the torrent without it
makes libtorrent check the files on disk from scratch, so the single
torrent_checked_alert we then see is unambiguous (with resume data there are two
checks, resume-data and files, and the first one fires while the real check is
still running, which is what made an earlier version report a false failure).

Exit codes: 0 = every piece present and hash-verified, 2 = missing/corrupt,
3 = could not start the check, 4 = timed out waiting for the check.

Usage: recheck_torrent.py TORRENT SAVE_DIR [--interval SEC] [--timeout SEC]
"""
import argparse
import pathlib
import sys
import time

import libtorrent as lt

SETTINGS = {
    'enable_dht': False,
    'enable_lsd': False,
    'enable_upnp': False,
    'enable_natpmp': False,
    'listen_interfaces': '0.0.0.0:0',
    'alert_mask': lt.alert_category.status | lt.alert_category.error
                  | lt.alert_category.storage,
}


def human(n):
    for u in ('B', 'K', 'M', 'G', 'T'):
        if n < 1024:
            return f'{n:.2f}{u}'
        n /= 1024
    return f'{n:.2f}P'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('torrent')
    ap.add_argument('save_dir')
    ap.add_argument('--interval', type=float, default=20.0,
                    help='seconds between progress lines')
    ap.add_argument('--timeout', type=int, default=7200,
                    help='max seconds to wait for the check to finish')
    args = ap.parse_args()

    torrent = pathlib.Path(args.torrent).resolve()
    save_dir = pathlib.Path(args.save_dir).resolve()

    sess = lt.session(SETTINGS)
    ti = lt.torrent_info(str(torrent))
    atp = lt.add_torrent_params()
    atp.ti = ti
    atp.save_path = str(save_dir)
    # paused: verify only, never start pulling from the network
    atp.flags |= lt.torrent_flags.paused
    try:
        h = sess.add_torrent(atp)
    except Exception as exc:  # noqa: BLE001
        print(f'add_torrent failed: {exc}', file=sys.stderr)
        return 3
    print(f'checking {human(ti.total_size())} across {ti.num_pieces()} '
          f'pieces in {save_dir} ...', flush=True)

    started = time.monotonic()
    last_print = 0.0
    checked = False
    while True:
        for a in sess.pop_alerts():
            cat = type(a).__name__
            if cat == 'torrent_checked_alert':
                checked = True
                print(f'[{cat}] {str(a).splitlines()[0][:200]}', flush=True)
            elif cat in ('file_error_alert', 'error_alert',
                         'fastresume_rejected_alert'):
                print(f'[{cat}] {str(a).splitlines()[0][:200]}', flush=True)
        st = h.status()
        if time.monotonic() - last_print > args.interval:
            last_print = time.monotonic()
            print(f'state={st.state} checked_so_far={st.progress:.4%} '
                  f'({time.monotonic() - started:.0f}s)', flush=True)
        if checked:
            st = h.status()
            ok = st.is_seeding or st.progress >= 1.0
            print(f'checked: pieces={ti.num_pieces()} '
                  f'progress={st.progress:.4%} is_seeding={st.is_seeding}')
            sess.remove_torrent(h)
            if ok:
                print('RECHECK OK: all pieces present and hash-verified')
                return 0
            print('RECHECK FAILED: pieces missing/corrupt', file=sys.stderr)
            return 2
        if time.monotonic() - started > args.timeout:
            print(f'TIMEOUT after {args.timeout}s waiting for the check '
                  f'(state={h.status().state})', file=sys.stderr)
            sess.remove_torrent(h)
            return 4
        time.sleep(1.0)


if __name__ == '__main__':
    sys.exit(main())
