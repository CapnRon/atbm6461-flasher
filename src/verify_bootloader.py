#!/usr/bin/env python3
"""Read the ATBM6461 bootloader region over `rmem` and compare it byte-for-byte
with our saved dump (recovery6461/bootloader.bin, flash 0x1000-0xD100)."""
import sys
import time

import serial

BASE = 0x400000          # uncached alias of flash offset 0x0000
SIZE = 0xD100
CHUNK = 256
REF = "/root/a1-work/recovery6461/boot_image_full.bin"


def main() -> int:
    ref = open(REF, "rb").read()
    assert len(ref) == SIZE, (len(ref), SIZE)

    s = serial.Serial("/dev/ttyUSB1", 115200, timeout=0.2)
    s.reset_input_buffer()
    s.write(b"\r")
    s.flush()
    if b">" not in s.read(64):
        print("ERROR: no bootloader prompt", file=sys.stderr)
        return 2

    got = bytearray()
    t0 = time.time()
    addr = BASE
    while len(got) < SIZE:
        want = min(CHUNK, SIZE - len(got))
        s.reset_input_buffer()
        s.write(f"rmem {addr:x} {want}\r\n".encode())
        s.flush()
        lines = {}
        end = time.time() + 3.0
        while time.time() < end and len(lines) < want // 16:
            text = s.readline().decode("utf-8", "replace").strip()
            if ":" not in text:
                continue
            off_s, rest = text.split(":", 1)
            try:
                off = int(off_s, 16)
            except ValueError:
                continue
            words = rest.split()
            if len(words) != 4 or any(len(w) != 8 for w in words):
                continue
            try:
                lines[off] = [int(w, 16) for w in words]
            except ValueError:
                continue
        if not lines:
            print(f"no data at 0x{addr:x}", file=sys.stderr)
            return 3
        for off in sorted(lines):
            for w in lines[off]:
                got += w.to_bytes(4, "little")
        got = got[:len(got)]
        addr += want
        done = min(len(got), SIZE)
        print(f"\r  {done}/{SIZE} ({done * 100 // SIZE}%)", end="", flush=True)
    print()

    n = min(len(got), SIZE)
    if got[:n] == ref[:n]:
        print(f"MATCH: {n} bytes identical to {REF}")
        return 0
    diffs = [i for i in range(n) if got[i] != ref[i]]
    print(f"MISMATCH: {len(diffs)} bytes differ, first at 0x{diffs[0]:x}")
    for i in diffs[:8]:
        print(f"  0x{i:05x} mcu={got[i]:02x} ref={ref[i]:02x}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
