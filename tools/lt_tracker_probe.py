"""Probe tracker-related libtorrent API shapes, then exit."""
import sys
import time

import libtorrent as lt

sys.path.insert(0, '.')
from download_torrent import SETTINGS

sess = lt.session(SETTINGS)
ti = lt.torrent_info('810air.torrent')
atp = lt.add_torrent_params()
atp.ti = ti
atp.save_path = '/tmp/lt_smoke2'
h = sess.add_torrent(atp)
print('num_trackers:', h.num_trackers() if hasattr(h, 'num_trackers') else 'n/a')
trs = h.trackers()
print('type of element:', type(trs[0]))
print('sample element:', {k: v for k, v in trs[0].items()} if isinstance(trs[0], dict) else trs[0])
for form, arg in (('str', 'udp://tracker.example.org:6969/announce'),
                  ('dict', {'url': 'udp://tracker.example.org:6969/announce', 'verify': False}),
                  ('dict2', {'url': 'udp://tracker.example.org:6969/announce',
                             'verify_trackers': False}),
                  ('announce_entry', lt.announce_entry('udp://tracker.example.org:6969/announce'))):
    try:
        h.add_tracker(arg)
        print('add_tracker OK with', form)
        break
    except Exception as exc:
        print('add_tracker FAIL', form, str(exc)[:100].replace('\n', ' '))
print('after add, num:', len(h.trackers()))
print('has add_tracker overload str,int:', end=' ')
try:
    h.add_tracker('udp://tracker.example2.org:6969/announce', 100)
    print('ok')
except Exception as exc:
    print('fail', str(exc)[:80].replace('\n', ' '))
deadline = time.time() + 30
while time.time() < deadline:
    for a in sess.pop_alerts():
        n = type(a).__name__
        if n in ('tracker_error_alert', 'tracker_warning_alert', 'tracker_alert'):
            d = {k: v for k, v in a.__dict__.items()} if hasattr(a, '__dict__') else {}
            print('ALERT', n, str(a)[:160].replace('\n', ' '))
    time.sleep(2)
sess.remove_torrent(h)
print('done')
