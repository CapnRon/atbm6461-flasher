#!/usr/bin/env python3
"""Write the ATBM6461 boot image through the ROM-code download mode (Msg v2,
file type 0x07). Use while BOOT_SEL is held low (ROM code is in control).
"""
import argparse
import struct
import sys
import time

import serial

BLOCK = 4096


def frame(offset, payload, code, first):
    h = bytearray(b"\xf3\xa5\x49\x12")
    h += (len(payload) + 12).to_bytes(2, "little")
    h += b"\x01\x80"
    h += offset.to_bytes(4, "little")
    h += bytes((1 if first else 0, code))
    h += b"\x00\x00"
    d = bytes(h[4:14]) + payload
    chk = sum(struct.unpack("<%dH" % (len(d) // 2), d)) & 0xFFFF
    h[14:16] = chk.to_bytes(2, "little")
    return bytes(h) + payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--img", default="/root/a1-work/recovery6461/boot_image_ours.bin")
    ap.add_argument("--port", default="/dev/ttyUSB1")
    ap.add_argument("--code", type=lambda x: int(x, 0), default=0x07)
    ap.add_argument("--retries", type=int, default=6)
    args = ap.parse_args()

    img = open(args.img, "rb").read()
    blocks = [img[i:i + BLOCK] for i in range(0, len(img), BLOCK)]
    print(f"image {len(img)} B, {len(blocks)} blocks, type 0x{args.code:02x}")

    s = serial.Serial(args.port, 115200, timeout=0.2)

    s.reset_input_buffer()
    s.write(b"\r")
    s.flush()
    time.sleep(0.5)
    s.read(8192)
    s.write(b"\nfwupdata 115200\n\x00")
    s.flush()
    r = b""
    t = time.time()
    while time.time() - t < 2:
        r += s.read(s.in_waiting or 1)
    if b"change Msg mode v2" not in r:
        print("ERROR: ROM did not enter message mode:", repr(r[-60:]), file=sys.stderr)
        return 2
    print("message mode ok")

    t_start = time.time()
    for i, payload in enumerate(blocks):
        off = i * BLOCK
        f = frame(off, payload, args.code, first=(i == 0))
        for attempt in range(1, args.retries + 1):
            s.reset_input_buffer()
            s.write(f)
            s.flush()
            got = b""
            deadline = time.time() + 5.0
            while time.time() < deadline and len(got) < 16:
                got += s.read(s.in_waiting or 1)
            if len(got) >= 16 and int.from_bytes(got[4:8], "little") == off and got[8] == 0:
                break
            print(f"  block 0x{off:05x} attempt {attempt}: {got.hex(' ')}", flush=True)
        else:
            print(f"ERROR: block 0x{off:05x} failed", file=sys.stderr)
            return 3
        print(f"  {i + 1}/{len(blocks)} 0x{off:05x} ok", flush=True)

    print(f"done in {time.time() - t_start:.1f}s; power-cycle with BOOT_SEL high "
          "to boot the restored bootloader")
    s.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
