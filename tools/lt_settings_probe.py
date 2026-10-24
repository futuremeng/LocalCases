import libtorrent as lt

SAMPLES = {
    'enable_dht': True, 'enable_lsd': True, 'enable_pex': True,
    'enable_upnp': True, 'enable_natpmp': True,
    'listen_interfaces': '0.0.0.0:0', 'outgoing_interfaces': '0.0.0.0',
    'active_downloads': 1, 'active_seeds': 1, 'active_limit': 1,
    'connections_limit': 100, 'connections_tracker': 20,
    'max_uploads': 4, 'upload_rate_limit': 100000, 'download_rate_limit': 0,
    'max_out_request_queue': 1500, 'request_timeout': 60, 'suggest_mode': True,
    'alert_mask': 0, 'enable_outgoing_utp': True, 'enable_incoming_utp': True,
    'enable_outgoing_tcp': True, 'enable_incoming_tcp': True,
    'dht_bootstrap_nodes': 'dht.libtorrent.org:25401', 'max_failcount': 3,
    'active_tracker_limit': 1600, 'stop_tracker_timeout': 1,
    'tracker_completion_factor': 10, 'max_pex_peers': 50, 'lf_mse_setup': True,
    'allow_queued_download_speed': 0, 'ip_to_country': '', 'handshake_timeout': 20,
    'peer_connect_timeout': 20, 'urlseed_wait_retry': 30, 'max_web_seed_connections': 8,
}
for k, v in SAMPLES.items():
    try:
        lt.session({k: v})
        print('OK   ', k)
    except Exception as exc:
        msg = str(exc)[:90].replace('\n', ' ')
        kind = 'UNKNOWN_NAME' if 'unknown name' in msg else 'type/other'
        print(f'BAD  {k:32s} {kind} {msg}')
