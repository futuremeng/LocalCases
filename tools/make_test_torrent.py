#!/usr/bin/env python3
"""Build a tiny multi-file torrent (stdlib only) for self-testing the recheck.

Usage: make_test_torrent.py SRC_DIR OUT_TORRENT [PIECE_BYTES]
SRC_DIR itself becomes the torrent's single top-level directory.
"""
import hashlib
import pathlib
import sys


def benc(obj):
    if isinstance(obj, bool):
        raise TypeError('bools are not bencode ints here')
    if isinstance(obj, int):
        return b'i' + str(obj).encode() + b'e'
    if isinstance(obj, bytes):
        return str(len(obj)).encode() + b':' + obj
    if isinstance(obj, str):
        return benc(obj.encode())
    if isinstance(obj, list):
        return b'l' + b''.join(benc(x) for x in obj) + b'e'
    if isinstance(obj, dict):
        return (b'd' + b''.join(benc(k) + benc(v)
                                for k, v in sorted(obj.items(),
                                                   key=lambda kv: kv[0])) + b'e')
    raise TypeError(type(obj))


def main(src_dir, out_torrent, piece_bytes=32768):
    root = pathlib.Path(src_dir).resolve()
    files = sorted(p for p in root.iterdir() if p.is_file())
    if not files:
        raise SystemExit('no files in ' + str(root))
    blob = b''.join(p.read_bytes() for p in files)
    pieces = b''.join(hashlib.sha1(blob[i:i + piece_bytes]).digest()
                      for i in range(0, len(blob), piece_bytes))
    info = {
        b'name': root.name.encode(),
        b'piece length': int(piece_bytes),
        b'pieces': pieces,
        b'files': [{b'length': p.stat().st_size, b'path': [p.name.encode()]}
                   for p in files],
    }
    meta = {b'announce': b'http://127.0.0.1:1/announce', b'info': info}
    pathlib.Path(out_torrent).write_bytes(benc(meta))
    print(f'wrote {out_torrent}: {len(files)} files, {len(blob)} bytes, '
          f'{len(pieces) // 20} pieces')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2],
         int(sys.argv[3]) if len(sys.argv) > 3 else 32768)
