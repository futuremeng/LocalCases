#!/usr/bin/env python3
"""Download the case-data torrent with libtorrent; logs progress, keeps resume.

Usage: download_torrent.py TORRENT SAVE_DIR [--state-dir DIR] [--interval SEC]
"""
import argparse
import pathlib
import re
import signal
import sys
import time

import libtorrent as lt

DHT_NODES = [
    ('router.bittorrent.com', 6881),
    ('router.utorrent.com', 6881),
    ('dht.transmissionbt.com', 6881),
    ('router.libtorrent.org', 6881),
    ('dht.libtorrent.org', 25401),
    ('dht.aelitis.com', 6881),
    ('router.vuze.com', 6881),
    ('dht.libtorrent.org', 6881),
]

EXTRA_TRACKERS = [
    'udp://tracker.opentrackr.org:1337/announce',
    'udp://open.demonii.com:1337/announce',
    'udp://tracker.torrent.eu.org:451/announce',
    'udp://tracker.openbittorrent.com:6969/announce',
    'udp://open.stealth.si:80/announce',
    'udp://tracker.tiny-vps.com:6969/announce',
    'udp://tracker.dler.com:6969/announce',
    'udp://tracker.bt4g.com:2090/announce',
    'udp://tracker.nyap2p.com:8080/announce',
    'http://tracker.openbittorrent.com:80/announce',
]

SETTINGS = {
    'enable_dht': True,
    'enable_lsd': True,
    'enable_upnp': False,
    'enable_natpmp': False,
    'listen_interfaces': '0.0.0.0:6881,[::]:6881',
    'active_downloads': 1,
    'active_seeds': 1,
    'active_limit': 1,
    'connections_limit': 300,
    'max_pex_peers': 80,
    'upload_rate_limit': 2 * 1024 * 1024,
    'max_out_request_queue': 1500,
    'request_timeout': 60,
    'peer_connect_timeout': 15,
    'max_failcount': 3,
    'suggest_mode': True,
    'alert_mask': lt.alert_category.error | lt.alert_category.status
                  | lt.alert_category.tracker | lt.alert_category.connect
                  | lt.alert_category.dht,
}

NOTIFY = ('error_alert', 'peer_error_alert', 'tracker_error_alert',
          'tracker_warning_alert', 'tracker_alert', 'peer_disconnected_alert',
          'listen_failed', 'file_error_alert', 'torrent_error_alert',
          'dht_bootstrap_alert', 'dht_node_not_running', 'no_files_alert',
          'out_of_storage_alert', 'peer_connect_alert', 'fastresume_rejected_alert',
          'torrent_finished_alert', 'url_seed_alert', 'file_renamed_alert')


def human(n):
    for u in ('B', 'K', 'M', 'G', 'T'):
        if n < 1024:
            return f'{n:.2f}{u}'
        n /= 1024
    return f'{n:.2f}P'


def stamp():
    return time.strftime('%F %T')


def log(msg):
    print(f'[{stamp()}] {msg}', flush=True)


def scan_dir(root):
    out = {}
    p = pathlib.Path(root)
    if p.is_dir():
        for f in sorted(p.rglob('*')):
            if f.is_file():
                out[str(f.relative_to(p))] = f.stat().st_size
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('torrent')
    ap.add_argument('save_dir')
    ap.add_argument('--state-dir', default=None)
    ap.add_argument('--interval', type=float, default=30.0)
    args = ap.parse_args()

    torrent = pathlib.Path(args.torrent).resolve()
    save_dir = pathlib.Path(args.save_dir).resolve()
    save_dir.mkdir(parents=True, exist_ok=True)
    state_dir = pathlib.Path(args.state_dir or (torrent.parent / 'state'))
    state_dir.mkdir(parents=True, exist_ok=True)
    resume_path = state_dir / (torrent.stem + '.resume')
    sess_state = state_dir / 'session.state'
    log(f'starting torrent={torrent.name} save_dir={save_dir}')
    sess = lt.session(SETTINGS)
    try:
        sess.set_max_uploads(4)
    except Exception as exc:  # noqa: BLE001
        log(f'set_max_uploads failed: {exc}')
    if sess_state.exists():
        try:
            sess.load_state(lt.bdecode(open(sess_state, 'rb').read()))
            log('loaded session state')
        except Exception as exc:  # noqa: BLE001
            log(f'session state load failed: {exc}')
    if not sess.is_listening():
        sess.listen_on('0.0.0.0:6881,[::]:6881')
    try:
        log(f'listen_port={sess.listen_port()} dht_running={sess.is_dht_running()}')
    except Exception as exc:  # noqa: BLE001
        log(f'session info unavailable: {exc}')

    sess.start_dht()
    for node in DHT_NODES:
        try:
            sess.add_dht_node(node)
        except Exception as exc:  # noqa: BLE001
            log(f'add_dht_node {node} failed: {exc}')

    ti = lt.torrent_info(str(torrent))
    atp = lt.add_torrent_params()
    atp.ti = ti
    atp.save_path = str(save_dir)
    if resume_path.exists():
        try:
            atp = lt.read_resume_data(open(resume_path, 'rb').read())
            atp.save_path = str(save_dir)
            atp.ti = ti
            log(f'resuming from {resume_path.name}')
        except Exception as exc:  # noqa: BLE001
            log(f'resume load failed: {exc}')

    h = sess.add_torrent(atp)

    # `kill -USR1 <pid>` boosts the tiny files that never started: those are the
    # rarest pieces here (the 1985-1994 zips sit at the head of the torrent and
    # tend to be the last thing a thin swarm gives up).
    boost = {'on': False}

    def on_usr1(signum, frame):  # noqa: ARG001
        boost['on'] = True

    try:
        signal.signal(signal.SIGUSR1, on_usr1)
    except (ValueError, AttributeError) as exc:  # pragma: no cover
        log(f'SIGUSR1 handler unavailable: {exc}')

    for url in EXTRA_TRACKERS:
        try:
            h.add_tracker({'url': url, 'verify': False})
        except Exception as exc:  # noqa: BLE001
            log(f'add_tracker {url} failed: {exc}')
    try:
        h.force_reannounce(0)
    except Exception:  # noqa: BLE001
        pass
    seen = set()
    last_save = time.monotonic()
    finished = False
    try:
        while True:
            for a in sess.pop_alerts():
                cat = type(a).__name__
                if cat == 'peer_disconnected_alert':
                    continue
                if cat in NOTIFY or 'error' in cat.lower():
                    msg = str(a).split('\n')[0]
                    m = re.search(r'\(([^)]+)\)', msg)
                    key = (cat, m.group(1) if m else '',
                           re.sub(r'\[[^\]]*\]', '', msg)[:90])
                    if key not in seen and len(seen) < 4000:
                        seen.add(key)
                        log(f'[{cat}] {msg[:200]}')
            st = h.status()
            if boost['on']:
                boost['on'] = False
                boost_stalled_files(h, ti, log)
            if st.error and ('torrent_error', st.error[:120]) not in seen:
                seen.add(('torrent_error', st.error[:120]))
                log(f'TORRENT ERROR: {st.error}')
            if st.is_seeding and not st.error:
                log(f'COMPLETE {human(st.total_done)} -> {save_dir}')
                finished = True
                break
            on_disk = sum(scan_dir(save_dir).values())
            try:
                trs = list(h.trackers())
            except Exception:  # noqa: BLE001
                trs = []
            tr_errors = sum(1 for t in trs if t.get('message'))
            seeds = max([t.get('scrape_complete', 0) for t in trs] or [0])
            leech = max([t.get('scrape_incomplete', 0) for t in trs] or [0])
            log(f'state={st.state} progress={st.progress:.4%} '
                f'done={human(st.total_done)}/{human(st.total_wanted)} '
                f'on_disk={human(on_disk)} dl={human(st.download_payload_rate)}/s '
                f'ul={human(st.upload_payload_rate)}/s peers={st.num_peers} '
                f'seeds_in_swarm={seeds} leech_in_swarm={leech} '
                f'dht_nodes={dht_node_count(sess)} tracker_errors={tr_errors}')
            if time.monotonic() - last_save > 300:
                save_resume(sess, h, resume_path)
                try:
                    open(sess_state, 'wb').write(lt.bencode(sess.save_state()))
                except Exception:  # noqa: BLE001
                    pass
                last_save = time.monotonic()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        log('interrupted')
    finally:
        save_resume(sess, h, resume_path)
        try:
            open(sess_state, 'wb').write(lt.bencode(sess.save_state()))
        except Exception:  # noqa: BLE001
            pass
        sess.remove_torrent(h)
        log(f'stopped (complete={finished}) resume -> {resume_path}')


def boost_stalled_files(h, ti, log, max_size=16 * 1024 * 1024, prio=7):
    """Raise file priority for incomplete small files and switch to sequential
    ordering, so rare pieces at the head of the torrent get requested first."""
    try:
        files = ti.files()
        progress = list(h.file_progress())
    except Exception as exc:  # noqa: BLE001
        log(f'boost failed (cannot enumerate files): {exc}')
        return
    boosted = []
    for idx, prog in enumerate(progress):
        try:
            size = files.file_size(idx)
            path = files.file_path(idx)
        except Exception:  # noqa: BLE001
            continue
        if (prog or 0) >= 1.0:
            continue
        if size <= max_size or (prog or 0) == 0:
            try:
                h.file_priority(idx, prio)
                boosted.append(path.rsplit('/', 1)[-1])
            except Exception:  # noqa: BLE001
                pass
    log(f'boosted {len(boosted)} incomplete files to priority {prio}: '
        f'{", ".join(boosted[:15])}')
    try:
        h.set_sequential_download(True)
        log('set_sequential_download(True) — head pieces now requested before '
            'rarest-first ordering')
    except Exception as exc:  # noqa: BLE001
        log(f'set_sequential_download failed: {exc}')


def dht_node_count(sess):
    try:
        v = sess.get_session_status(['dht.dht_nodes', 'dht.dht_peers'])
        if isinstance(v, dict):
            return list(v.values())[0] if v else -1
        return v[0] if v else -1
    except Exception:  # noqa: BLE001
        return -1


def save_resume(sess, h, resume_path):
    try:
        h.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
    except Exception as exc:  # noqa: BLE001
        log(f'save_resume_data failed: {exc}')
        return
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        for a in sess.pop_alerts():
            if type(a).__name__ == 'save_resume_data_alert':
                try:
                    open(resume_path, 'wb').write(lt.write_resume_data_buf(a.params))
                    return
                except Exception as exc:  # noqa: BLE001
                    log(f'write_resume failed: {exc}')
                    return
        time.sleep(0.4)
    log('no resume data alert received')


if __name__ == '__main__':
    main()
