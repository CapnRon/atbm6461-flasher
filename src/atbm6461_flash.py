#!/usr/bin/env python3
"""ATBM6461 (Wansview A1 / T23ZN) UART firmware flasher — Linux replacement
for the vendor's Altobem WIFI IOT GUI bootloader_GUI.exe (V1.0.52).

Protocol (reverse-engineered from a full capture of the vendor tool,
logs/burn_proto3.log, 448 blocks verified):

  host -> "platinfo\n"                 (optional, informational)
  host -> "rmem acc017c ac22345\n"     (optional, chip version check)
  host -> "\nfwupdata 115200\n\x00"    (enter binary message mode)
  mcu  <- "change Msg mode v2"

  frame (16-byte header + payload, payload <= 4096):
    0..1   f3 a5              sync
    2..3   49 12              type
    4..5   len                payload + 12, little endian
    6..7   01 80              constant
    8..11  offset             stream offset, little endian
    12..13 flags              (0x01 first block, 0x00 data blocks; ignored by MCU)
    14..15 checksum           sum of 16-bit LE words over frame[4:14] + payload

  ack (16 bytes):
    0..1   10 00
    2..3   01 80
    4..7   offset echoed
    8      status: 0 = OK, 2 = checksum/reject
    12     01

  Stream: fw_update1 (CODE1, 0x10000) then fw_update2 (CODE2, 0x40000);
  offsets are relative to the start of fw_update1 and must be contiguous.
  The MCU erases the target region on the first block and jumps to the app
  after the final ack.
"""
import argparse
import struct
import sys
import time

import serial

SYNC = b"\xf3\xa5\x49\x12"
CONST = b"\x01\x80"
BLOCK = 4096


def checksum(header_and_payload: bytes) -> int:
    if len(header_and_payload) % 2:
        header_and_payload += b"\x00"
    words = struct.unpack("<%dH" % (len(header_and_payload) // 2), header_and_payload)
    return sum(words) & 0xFFFF


def build_frame(offset: int, payload: bytes, code: int, first: bool = False) -> bytes:
    hdr = bytearray()
    hdr += SYNC
    hdr += (len(payload) + 12).to_bytes(2, "little")
    hdr += CONST
    hdr += offset.to_bytes(4, "little")
    hdr += bytes((1 if first else 0, code))
    hdr += b"\x00\x00"  # checksum placeholder
    body = bytes(hdr[4:14]) + payload
    chk = checksum(body)
    hdr[14:16] = chk.to_bytes(2, "little")
    return bytes(hdr) + payload


def read_exact(s: serial.Serial, n: int, timeout: float) -> bytes:
    end = time.time() + timeout
    buf = bytearray()
    while len(buf) < n and time.time() < end:
        chunk = s.read(n - len(buf))
        if chunk:
            buf += chunk
    return bytes(buf)


def wait_for_text(s: serial.Serial, needle: bytes, timeout: float) -> bytes:
    end = time.time() + timeout
    buf = bytearray()
    while time.time() < end:
        chunk = s.read(s.in_waiting or 1)
        if chunk:
            buf += chunk
            if needle in buf:
                break
    return bytes(buf)


def read_ack(s: serial.Serial, timeout: float) -> bytes:
    """Collect 16-byte acks; skip noise."""
    end = time.time() + timeout
    buf = bytearray()
    while time.time() < end:
        chunk = s.read(s.in_waiting or 1)
        if not chunk:
            continue
        buf += chunk
        idx = buf.find(b"\x10\x00\x01\x80")
        while idx >= 0 and len(buf) - idx >= 16:
            ack = bytes(buf[idx:idx + 16])
            del buf[:idx + 16]
            return ack
    return b""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyUSB1")
    ap.add_argument("--fw1", default="/root/a1-work/recovery6461/fw_update1.bin")
    ap.add_argument("--fw2", default="/root/a1-work/recovery6461/fw_update2.bin")
    ap.add_argument("--retries", type=int, default=10)
    ap.add_argument("--wait", type=float, default=120.0,
                    help="seconds to hold Enter waiting for the bootloader prompt")
    ap.add_argument("--handshake-only", action="store_true",
                    help="stop after 'change Msg mode v2' (writes nothing)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    fw1 = open(args.fw1, "rb").read()
    fw2 = open(args.fw2, "rb").read()
    files = [(fw1, 0x01, "CODE1"), (fw2, 0x04, "CODE2")]
    total_blocks = sum((len(f) + BLOCK - 1) // BLOCK for f, _, _ in files)
    print(f"fw1={len(fw1)} B, fw2={len(fw2)} B, blocks={total_blocks}")

    if args.dry_run:
        for fw, code, name in files:
            f0 = build_frame(0, fw[:BLOCK], code, first=True)
            print(f"{name} frame0:", f0[:16].hex(" "),
                  "chk=0x%04x" % checksum(f0[4:14] + fw[:BLOCK]))
        return 0

    s = serial.Serial(args.port, 115200, timeout=0.1)

    print(f"Waiting for the bootloader on {args.port}.")
    print("Keep this running and POWER-CYCLE the camera now (Enter is held "
          "for you).")
    print("If the camera is already at the bootloader prompt it will be "
          "picked up automatically.")

    # Hold Enter and probe for the bootloader.  The bootloader only stays in
    # command mode while it keeps seeing input (bootdelay ~10 s), and the app
    # console also answers '>' but replies "+ERR Unknown cmd" to fwupdata.
    print("  holding Enter (CR every 100 ms); probe 'fwupdata' every second")
    deadline = time.time() + args.wait
    reply = b""
    in_msg = False
    hint_ts = 0.0
    i = 0
    probe = False
    while time.time() < deadline:
        # continuous Enter: the bootloader samples input only for a short
        # window at power-on, so gaps lose the race
        try:
            s.write(b"\r")
            if i % 10 == 0:
                s.write(b"\nfwupdata 115200\n\x00")
                probe = True
            chunk = s.read(s.in_waiting or 1)
        except serial.SerialException:
            print("  serial link glitched (power transient), reopening...",
                  flush=True)
            try:
                s.close()
            except Exception:
                pass
            time.sleep(0.5)
            s = serial.Serial(args.port, 115200, timeout=0.1)
            continue
        if chunk:
            reply += chunk
            reply = reply[-400:]
            if b"change Msg mode v2" in reply:
                in_msg = True
                break
        if probe and b"\r\n" in chunk:
            probe = False
            now = time.time()
            if (b"Unknown cmd" in reply or b"+ERR" in reply) and now - hint_ts > 5.0:
                print("  app is running - power-cycle the camera now "
                      "(Enter is held)", flush=True)
                hint_ts = now
            elif now - hint_ts > 5.0:
                print(f"  ...no bootloader yet ({int(deadline - now)}s left)",
                      flush=True)
                hint_ts = now
        i += 1
        time.sleep(0.1)

    if not in_msg:
        print("ERROR: bootloader never entered message mode. Power-cycle with "
              "BOOT/Enter held and retry.", file=sys.stderr)
        return 3
    print(f"  bootloader: {reply[-40:]!r}")

    if args.handshake_only:
        print("handshake OK (handshake-only mode, nothing written)")
        s.close()
        return 0

    t_start = time.time()
    done = 0
    for fw, code, name in files:
        blocks = [fw[i:i + BLOCK] for i in range(0, len(fw), BLOCK)]
        print(f"--- {name}: {len(blocks)} blocks, flag 0x{code:02x}")
        for i, payload in enumerate(blocks):
            offset = i * BLOCK
            frame = build_frame(offset, payload, code, first=(i == 0))
            for attempt in range(1, args.retries + 1):
                try:
                    s.reset_input_buffer()
                    s.write(frame)
                    s.flush()
                    ack = read_ack(s, 10.0 if i == 0 else 2.0)
                except serial.SerialException:
                    print(f"  {name} block 0x{offset:06x}: serial glitch, "
                          "reopening", flush=True)
                    try:
                        s.close()
                    except Exception:
                        pass
                    time.sleep(0.5)
                    s = serial.Serial(args.port, 115200, timeout=0.2)
                    continue
                if len(ack) == 16:
                    ack_off = int.from_bytes(ack[4:8], "little")
                    status = ack[8]
                    if ack_off == offset and status == 0:
                        break
                    print(f"  {name} block 0x{offset:06x} attempt {attempt}: "
                          f"ack_off=0x{ack_off:06x} status={status}", flush=True)
                else:
                    print(f"  {name} block 0x{offset:06x} attempt {attempt}: no ack",
                          flush=True)
            else:
                print(f"ERROR: {name} block 0x{offset:06x} failed", file=sys.stderr)
                return 4
            done += 1
            if i % 16 == 0 or i == len(blocks) - 1:
                pct = done * 100 // total_blocks
                print(f"  {done}/{total_blocks} {name} 0x{offset:06x} {pct}%", flush=True)

    print(f"done in {time.time() - t_start:.1f}s; MCU should boot the app now")
    s.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
