#!/usr/bin/env python3
"""Scan a wider list of candidate trackers for this info_hash.

Reports, per tracker, whether it is reachable from this network and how many
seeders it reports for the torrent. Reachable ones are the ones worth feeding
to the downloader.
"""
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from tracker_probe import info_hash, probe_one  # noqa: E402

EXTRA = [
    'udp://tracker.bt4g.com:2090/announce',
    'http://tracker.bt4g.com:2090/announce',
    'udp://tracker.zhuqiyun.com:6969/announce',
    'udp://tracker.hdchina.org:2710/announce',
    'udp://tracker.nyap2p.com:8080/announce',
    'udp://tracker.kuroyuyu.com:6669/announce',
    'udp://tracker.yume-hanso.me:6969/announce',
    'https://tracker.yume-hanso.me:443/announce',
    'https://tracker.moeblog.cn:443/announce',
    'http://tracker.gcrenwp.top:80/announce',
    'udp://tracker.pomf.se:80/announce',
    'udp://tracker.dump.cl:6969/announce',
    'udp://tracker.hhtz.info:6969/announce',
    'udp://tracker.zer0day.so:1337/announce',
    'udp://tracker.cyberia.is:6969/announce',
    'udp://tracker.bluefrog.pw:2710/announce',
    'udp://tracker.gigantifreaks.com:6969/announce',
    'udp://tracker.joybomb.tw:6969/announce',
    'udp://tracker.dler.com:6969/announce',
    'udp://tracker.ducks.party:1984/announce',
    'udp://tracker.arace契u.moe:1337/announce',
    'https://tracker.tamersunion.org:443/announce',
    'udp://tr4ck3r.duckduckgo.com:6969/announce',
    'udp://tracker.bittor.pw:1337/announce',
    'udp://tracker.qu.ax:6969/announce',
    'udp://tracker.skyts.net:6969/announce',
    'udp://tracker.renfei.net:8080/announce',
    'udp://tracker.njupt.edu.cn:6969/announce',
    'udp://f9de.com:6969/announce',
    'http://tracker.publicbt.com:80/announce',
]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else '810air.torrent'
    ih = info_hash(pathlib.Path(path).read_bytes())
    print('info_hash:', ih.hex())
    urls = sys.stdin.read().split() if len(sys.argv) > 2 else EXTRA
    with ThreadPoolExecutor(max_workers=15) as ex:
        results = list(ex.map(lambda u: probe_one(u, ih), urls))
    ok = []
    for url, status, seeds in results:
        mark = 'OK ' if not status.startswith('FAIL') and 'skipped' not in status else '   '
        print(f'{mark}{url:52s} {status[:160]}')
        if not status.startswith('FAIL') and 'skipped' not in status:
            ok.append(url)
    print('\nreachable trackers:', ok or 'NONE')


if __name__ == '__main__':
    main()
