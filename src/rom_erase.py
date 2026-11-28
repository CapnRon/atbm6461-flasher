#!/usr/bin/env python3
"""Run the vendor's ROM-mode flash erase sequence (captured from EraseFlash).

Copied from logs/bootloader_rom2.log:
  wmem 16a00040 ff
  wmem 16a00030 20106
  wmem 16a00020 47000000
  wmem 16a00024 6
  wmem 16a00030 20106
  wmem 16a00020 47000000
  wmem 16a00024 c7      <- erase, took ~17.6 s in the GUI
"""
import sys
import time

import serial

CMDS = [
    b"wmem 16a00040 ff",
    b"wmem 16a00030 20106",
    b"wmem 16a00020 47000000",
    b"wmem 16a00024 6",
    b"wmem 16a00030 20106",
    b"wmem 16a00020 47000000",
]


def main() -> int:
    s = serial.Serial("/dev/ttyUSB1", 115200, timeout=0.3)
    s.reset_input_buffer()
    s.write(b"\r")
    s.flush()
    time.sleep(0.5)
    s.read(8192)

    for c in CMDS:
        s.reset_input_buffer()
        s.write(c + b"\r")
        s.flush()
        r = b""
        t = time.time()
        while time.time() - t < 1.5:
            r += s.read(s.in_waiting or 1)
        print(c.decode(), "->", repr(r[-60:]))

    print("erasing (fixed 20 s wait like the vendor GUI)...")
    s.reset_input_buffer()
    s.write(b"wmem 16a00024 c7\r")
    s.flush()
    t = time.time()
    r = b""
    while time.time() - t < 20:
        r += s.read(s.in_waiting or 1)
        time.sleep(0.1)
    print(f"  erase reply after {time.time() - t:.1f}s: {r[-60:]!r}")
    s.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
