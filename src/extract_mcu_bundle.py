#!/usr/bin/env python3
"""Extract CODE1/CODE2 from an ATBM MCU firmware bundle (system/mcu_fw/mcu_fw.bin).

Bundle layout (verified on 1.0.6u7 and 1.0.9u1):

    0x000  5a 47 f2 10              magic
    0x014  u32 le                   compressed size of CODE1
    0x018  u32 le                   compressed size of CODE2
    0x200  zlib stream              CODE1 (196,608 B)
    ...    zlib stream              CODE2 (1,834,520 B), 0x200-byte aligned

usage: extract_mcu_bundle.py mcu_fw.bin OUTDIR
"""
import hashlib
import os
import sys
import zlib


def extract(path, outdir):
    d = open(path, "rb").read()
    print(f"{path}: {len(d)} B md5 {hashlib.md5(d).hexdigest()}")
    print(f"  header: {d[:4].hex(' ')}  sizes {int.from_bytes(d[0x14:0x18], 'little')}"
          f" + {int.from_bytes(d[0x18:0x1c], 'little')}")
    os.makedirs(outdir, exist_ok=True)
    pos = 0x200
    for i in (1, 2):
        o = zlib.decompressobj()
        data = o.decompress(d[pos:])
        used = len(d) - pos - len(o.unused_data)
        out = os.path.join(outdir, f"code{i}.bin")
        open(out, "wb").write(data)
        print(f"  code{i}: {len(data)} B (compressed {used}) md5 "
              f"{hashlib.md5(data).hexdigest()} -> {out}")
        pos = ((pos + used) + 0x1FF) // 0x200 * 0x200


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    extract(sys.argv[1], sys.argv[2])
