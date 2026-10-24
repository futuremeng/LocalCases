import libtorrent as lt

st = lt.torrent_status()
print('ts attrs:', [m for m in dir(st) if not m.startswith('_')])
print('torrent_flags:', [m for m in dir(lt.torrent_flags) if not m.startswith('_')])
s = lt.session({'listen_interfaces': '0.0.0.0:0'})
d = s.save_state()
buf = lt.bencode(d)
print('session state bytes:', len(buf))
s.load_state(lt.bdecode(buf))
print('load_state ok')
print('dht metrics:', [m for m in lt.session_stats_metrics() if 'dht' in m][:10])
print(s.get_session_status(['dht.num_dht_nodes', 'net.download_rate',
                            'net.upload_rate', 'net.peercount']))
th = lt.torrent_handle()
print('th methods:', [m for m in dir(th) if 'tracker' in m or 'file' in m][:20])
ae = lt.announce_entry('http://x/')
print('announce_entry:', [m for m in dir(ae) if not m.startswith('_')])
