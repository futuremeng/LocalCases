#!/usr/bin/env python3
"""Minimal bdecoder + torrent inspector (stdlib only)."""
import sys
import pathlib


def bdecode(data: bytes, idx: int = 0):
    t = data[idx]
    if t == 0x64:  # 'd'
        out = {}
        idx += 1
        while data[idx] != 0x65:  # 'e'
            k, idx = bdecode(data, idx)
            v, idx = bdecode(data, idx)
            out[k] = v
        return out, idx + 1
    if t == 0x6c:  # 'l'
        out = []
        idx += 1
        while data[idx] != 0x65:
            v, idx = bdecode(data, idx)
            out.append(v)
        return out, idx + 1
    if t == 0x69:  # 'i'
        j = data.index(b'e', idx)
        return int(data[idx + 1:j]), j + 1
    # byte string
    j = data.index(b':', idx)
    n = int(data[idx:j])
    return data[j + 1:j + 1 + n], j + 1 + n


def human(n):
    for u in ("B", "K", "M", "G", "T"):
        if n < 1024:
            return f"{n:.2f}{u}"
        n /= 1024
    return f"{n:.2f}P"


def main(path):
    raw = pathlib.Path(path).read_bytes()
    meta, _ = bdecode(raw)
    info = meta[b'info']
    print("== announce / trackers ==")
    ann = meta.get(b'announce')
    print("announce:", ann.decode() if ann else None)
    for i, tier in enumerate(meta.get(b'announce-list', [])):
        for u in tier:
            print(f"  tier{i}: {u.decode()}")
    print("creation date:", meta.get(b'creation date'))
    print("created by:", meta.get(b'created by'))
    print("comment:", (meta.get(b'comment') or b'').decode(errors='replace')[:300])
    print("url-list (web seeds):", [u.decode() for u in meta.get(b'url-list', [])])
    print("httpseeds:", meta.get(b'httpseeds'))
    print("\n== info ==")
    print("name:", info.get(b'name', b'').decode(errors='replace'))
    pl = info.get(b'piece length')
    pieces = info.get(b'pieces')
    print("piece length:", pl, "pieces:", len(pieces) // 20 if pieces else 0)
    if b'files' in info:
        print("mode: multi-file")
        total = 0
        files = []
        for f in info[b'files']:
            p = "/".join(x.decode(errors='replace') for x in f[b'path'])
            files.append((f[b'length'], p))
            total += f[b'length']
        print("file count:", len(files), "total size:", human(total))
        for ln, p in files[:15]:
            print(f"  {human(ln):>12}  {p}")
        if len(files) > 15:
            print("  ...")
            for ln, p in files[-5:]:
                print(f"  {human(ln):>12}  {p}")
        # top level dir summary
        tops = {}
        for ln, p in files:
            top = p.split("/")[0]
            tops[top] = tops.get(top, 0) + ln
        print("top-level entries:", len(tops))
        for k, v in sorted(tops.items(), key=lambda x: -x[1])[:15]:
            print(f"  {human(v):>12}  {k}")
    else:
        print("mode: single-file, size:", human(info[b'length']))
    ext = meta.get(b'private')
    print("private:", ext)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "810air.torrent")
