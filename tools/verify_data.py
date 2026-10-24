#!/usr/bin/env python3
"""Check which files of the torrent are complete on disk (sizes vs. metadata).

Usage: verify_data.py TORRENT SAVE_DIR
Note: byte sizes only prove a file was fully written; libtorrent verified
every piece hash while downloading.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from inspect_torrent import bdecode, human  # noqa: E402


def main(torrent_path, save_dir):
    raw = pathlib.Path(torrent_path).read_bytes()
    meta, _ = bdecode(raw)
    info = meta[b'info']
    name = info[b'name'].decode()
    base = pathlib.Path(save_dir)
    files = info[b'files']
    rels = ['/'.join(x.decode(errors='replace') for x in f[b'path'])
            for f in files]
    seen = []
    for cand in (base / name, base):
        if cand.is_dir() and cand not in seen:
            seen.append(cand)
    root = max(seen, key=lambda c: sum(1 for r in rels
                                       if (c / r).exists()), default=None)
    print(f'torrent name : {name}')
    print(f'scanning     : {root}')
    if root is None:
        print('no data files found under either candidate path')
        return 1
    files = info[b'files']
    total = sum(f[b'length'] for f in files)
    missing = []
    partial = []
    ok = 0
    ok_bytes = 0
    real_bytes = 0
    for f in files:
        rel = '/'.join(x.decode() for x in f[b'path'])
        p = root / rel
        want = f[b'length']
        if not p.exists():
            missing.append((rel, want))
            continue
        # libtorrent pre-allocates sparse files, so st_size is NOT proof of
        # completion; st_blocks*512 is the real amount of data on disk.
        st = p.stat()
        real = st.st_blocks * 512
        real_bytes += real
        # st_blocks is a multiple of 512 while `want` need not be, so a fully
        # written sparse file can read back slightly larger than wanted.
        if st.st_size == want and real + 4096 >= want:
            ok += 1
            ok_bytes += want
        else:
            partial.append((rel, real, want))
    print(f'files        : {ok}/{len(files)} fully written, '
          f'{len(partial)} in-progress/short, {len(missing)} not started')
    print(f'logical      : {human(ok_bytes)} / {human(total)}')
    print(f'on disk      : {human(real_bytes)} / {human(total)}')
    for rel, got, want in partial:
        print(f'  PARTIAL {human(got):>12}/{human(want):<12} '
              f'{100 * got / want:5.1f}% {rel}')
    for rel, want in missing:
        print(f'  MISSING {human(want):>12}             {rel}')
    if root != base:
        print(f'\nNOTE: files live in {root}')
        print(f'      convert.rs reads one level inside raw_data_path, so either')
        print(f'      set raw_data_path = "{root}" in config.toml, or move the '
              f'contents up to {base}/')
    return 0 if not missing and not partial else 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else '810air.torrent',
                  sys.argv[2] if len(sys.argv) > 2 else
                  '裁判文书全量数据（已完成）'))
