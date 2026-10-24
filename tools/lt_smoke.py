"""Smoke-test every libtorrent call the downloader makes, then exit."""
import libtorrent as lt

import sys
sys.path.insert(0, '.')
from download_torrent import SETTINGS, DHT_NODES, EXTRA_TRACKERS

sess = lt.session(SETTINGS)
print('session ok')
print('start_dht:', sess.start_dht())
for node in DHT_NODES[:2]:
    print('add_dht_node', node, sess.add_dht_node(node))
ti = lt.torrent_info('810air.torrent')
print('torrent_info ok:', ti.name(), ti.num_files() if hasattr(ti, 'num_files') else len(ti.files()))
atp = lt.add_torrent_params()
atp.ti = ti
atp.save_path = '/tmp/lt_smoke'
h = sess.add_torrent(atp)
print('add_torrent ok')
for url in EXTRA_TRACKERS[:3]:
    try:
        h.add_tracker(lt.announce_entry(url))
        print('add_tracker ok', url)
    except Exception as exc:
        print('add_tracker FAIL', url, str(exc)[:80])
try:
    h.force_reannounce(0)
    print('force_reannounce ok')
except Exception as exc:
    print('force_reannounce FAIL', str(exc)[:80])
st = h.status()
print('status ok:', st.state, st.progress, st.num_peers, st.total_wanted)
print('trackers():', [t.url for t in h.list_trackers()] if hasattr(h, 'list_trackers') else [t.url for t in h.trackers()])
try:
    v = sess.get_session_status(['dht.num_dht_nodes'])
    print('get_session_status:', v, type(v))
except Exception as exc:
    print('get_session_status FAIL', str(exc)[:120])
try:
    h.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
    print('save_resume_data requested')
except Exception as exc:
    print('save_resume_data FAIL', str(exc)[:120])
import time
deadline = time.time() + 15
while time.time() < deadline:
    for a in sess.pop_alerts():
        n = type(a).__name__
        if n in ('save_resume_data_alert', 'save_resume_data_failed_alert'):
            print('alert:', n, str(a)[:120])
            if n == 'save_resume_data_alert':
                buf = lt.write_resume_data_buf(a.params)
                print('write_resume_data_buf bytes:', len(buf))
            sys.exit(0)
        elif 'error' in n.lower():
            print('alert:', n, str(a)[:120])
    time.sleep(0.5)
print('no resume alert within 15s')
print('save_state bencode bytes:', len(lt.bencode(sess.save_state())))
sess.remove_torrent(h)
print('done')
