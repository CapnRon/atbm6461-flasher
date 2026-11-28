#!/usr/bin/env python3
"""ATBM6461 (Wansview A1 / T23ZN) flash tool — Linux replacement for the
vendor's Altobem WIFI IOT GUI (bootloader_GUI.exe V1.0.52).

Subcommands:
  info     show bootloader info, chip version, flash header
  dump     read flash (Boot mode) — full, per partition, or an offset range
  verify   read flash and compare against a file
  write    flash an application partition (full partition only)
  recover  ROM-code recovery: chip erase + full-image write (needs BOOT_SEL low)

Two device modes are used (see ATBM6461-TOOL.md):

  Boot mode    flash bootloader CLI (`platinfo`/`rmem`/`fwupdata`),
               entered by holding Enter during power-on with BOOT_SEL high.
               Used for dumps, verification and application writes.
  ROM mode     chip ROM downloader (`flashErase`/`wmem`/`fwupdata`),
               entered by holding BOOT_SEL low through power-on.
               Used to restore the bootloader / the whole flash.

Protocol facts (verified against 448 captured vendor frames and many
device writes):
  * Msg-v2 frame: f3 a5 49 12 | len(payload+12) | 01 80 | offset u32 |
    first | type | checksum | payload
  * checksum = sum of 16-bit little-endian words over frame[4:14] + payload
  * types: 0x01 = CODE1 @0x10000, 0x04 = CODE2 @0x40000 (Boot mode);
           0x07 = absolute-offset boot/full write (ROM mode only)
  * the first block of a type erases its whole partition — never abort a
    transfer half way
  * ACK: 10 00 01 80 | offset u32 | status (0 = ok)
  * `rmem` (Boot mode) takes a HEX address and a DECIMAL length
"""
import argparse
import json
import os
import struct
import sys
import threading
import time

import serial

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BLOCK = 4096
SYNC = b"\xf3\xa5\x49\x12"
CONST = b"\x01\x80"
DEFAULT_BACKUP_DIR = os.path.join(ROOT, "logs", "backups")
DEFAULT_IMAGES = {
    "code1": os.path.join(ROOT, "recovery6461", "fw_update1.bin"),
    "code2": os.path.join(ROOT, "recovery6461", "fw_update2.bin"),
    "boot": os.path.join(ROOT, "recovery6461", "boot_image_full.bin"),
    "full": os.path.join(ROOT, "recovery6461", "firmware_full.bin"),
}
PARTITIONS_FILE = os.path.join(ROOT, "recovery6461", "partitions.json")
DEFAULT_PARTITIONS = {
    "boot": {"offset": 0x000000, "size": 0x00D100, "write": "rom", "type": 7,
             "note": "IVB 0x0-0xFFF + bootloader 0x1000-0xCFFF + boot_param 0xD000"},
    "gap1": {"offset": 0x00D100, "size": 0x002F00, "note": "erased"},
    "code1": {"offset": 0x010000, "size": 0x030000, "write": "boot", "type": 1},
    "code2": {"offset": 0x040000, "size": 0x1BFE18, "write": "boot", "type": 4,
              "note": "may overlap config by 0x218 bytes (layout ambiguity)"},
    "config": {"offset": 0x1FFC00, "size": 0x000A00},
    "gap2": {"offset": 0x200600, "size": 0x05FA00},
    "ota_code1": {"offset": 0x260000, "size": 0x024000},
    "ota_code2": {"offset": 0x284000, "size": 0x17BF00},
    "tail": {"offset": 0x3FFF00, "size": 0x000100},
}


# --------------------------------------------------------------------------
# framing / checksums
# --------------------------------------------------------------------------
def sum16(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    return sum(struct.unpack("<%dH" % (len(data) // 2), data)) & 0xFFFF


def build_frame(offset: int, payload: bytes, code: int, first: bool) -> bytes:
    h = bytearray(SYNC)
    h += (len(payload) + 12).to_bytes(2, "little")
    h += CONST
    h += offset.to_bytes(4, "little")
    h += bytes((1 if first else 0, code))
    h += b"\x00\x00"
    h[14:16] = sum16(bytes(h[4:14]) + payload).to_bytes(2, "little")
    return bytes(h) + payload


# --------------------------------------------------------------------------
# serial link
# --------------------------------------------------------------------------
class Link:
    def __init__(self, port: str, baud: int = 115200):
        self.port = port
        self.baud = baud
        self.s = serial.Serial(port, baud, timeout=0.1)
        self._lock = threading.Lock()

    def reopen(self):
        with self._lock:
            try:
                self.s.close()
            except Exception:
                pass
            time.sleep(0.5)
            self.s = serial.Serial(self.port, self.baud, timeout=0.1)

    def safe_reopen(self):
        for _ in range(5):
            try:
                self.reopen()
                return True
            except Exception:
                time.sleep(0.5)
        return False

    def safe_write(self, data: bytes) -> bool:
        for _ in range(3):
            try:
                self.write(data)
                return True
            except serial.SerialException:
                if not self.safe_reopen():
                    return False
        return False

    def write(self, data: bytes):
        self.s.write(data)
        self.s.flush()

    def read(self, secs: float = 0.2, quiet_stop: float = 0.0) -> bytes:
        buf = b""
        end = time.time() + secs
        last = time.time()
        while time.time() < end:
            c = self.s.read(self.s.in_waiting or 1)
            if c:
                buf += c
                last = time.time()
            elif quiet_stop and buf and time.time() - last > quiet_stop:
                break
        return buf

    def drain(self, quiet: float = 0.4):
        self.s.reset_input_buffer()
        while True:
            c = self.s.read(self.s.in_waiting or 1)
            if not c:
                time.sleep(quiet)
                if not self.s.in_waiting:
                    return
                continue

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


# --------------------------------------------------------------------------
# relay (lab helper; optional)
# --------------------------------------------------------------------------
def relay(*args):
    import subprocess
    subprocess.run(["python3", os.path.join(HERE, "relayset.py"), *args],
                   capture_output=True)


def power_cycle(off: float = 6.0):
    relay("3=high", "5=high")
    time.sleep(off)
    relay("3=low")


# --------------------------------------------------------------------------
# mode entry
# --------------------------------------------------------------------------
def enter_msg_mode(link: Link, timeout: float = 3.0) -> bool:
    link.drain(0.2)
    link.write(b"\nfwupdata 115200\n\x00")
    r = b""
    t = time.time()
    while time.time() - t < timeout:
        r += link.read(0.1)
        if b"change Msg mode v2" in r:
            return True
    return False


def _enter_spammer(link: Link, stop: threading.Event):
    while not stop.is_set():
        link.safe_write(b"\r")
        stop.wait(0.08)


def _classify(buf: bytes) -> str:
    if b"flashErase" in buf:
        return "rom"
    if b"platinfo" in buf and b"Supported commands" in buf:
        return "boot"
    return ""


def wait_mode(link: Link, timeout: float, use_relay: bool,
              hold_enter: bool = True, cycles: int = 4,
              want: str = "") -> str:
    """Wait for the bootloader ('boot') or ROM code ('rom').

    A background thread keeps Enter (CR) flowing so the power-on sampling
    window is never missed, even if the USB link glitches on the power cut.
    """
    stop = threading.Event()
    th = None
    if hold_enter:
        th = threading.Thread(target=_enter_spammer, args=(link, stop),
                              daemon=True)
        th.start()
    deadline = time.time() + timeout
    next_cycle = time.time() + 12.0
    used = 0
    buf = b""
    try:
        while time.time() < deadline:
            link.safe_write(b"help\r")
            try:
                chunk = link.read(0.2)
            except serial.SerialException:
                link.safe_reopen()
                chunk = b""
            if chunk:
                buf = (buf + chunk)[-4000:]
                mode = _classify(buf)
                if mode and (not want or mode == want):
                    return mode
            if use_relay and used < cycles and time.time() >= next_cycle:
                print("  power-cycling (Enter held)...", flush=True)
                power_cycle()
                used += 1
                next_cycle = time.time() + 25.0
    finally:
        stop.set()
        if th:
            th.join(timeout=2)
    return ""


def boot_cli(link: Link, wait: float, use_relay: bool,
             label: str = "bootloader") -> bool:
    print(f"Waiting for the {label} (Enter held"
          + (", relay power-cycle enabled" if use_relay else "") + ")...")
    print("  if it does not come up: power-cycle the camera now")
    mode = wait_mode(link, wait, use_relay, hold_enter=True, want="boot")
    if mode == "boot":
        print("  bootloader CLI ready")
        return True
    if mode == "rom":
        print("  ERROR: ROM mode detected - cut the BOOT_SEL ground and "
              "power-cycle", file=sys.stderr)
    else:
        print("ERROR: bootloader not reached", file=sys.stderr)
    return False


# --------------------------------------------------------------------------
# rmem / dump
# --------------------------------------------------------------------------
def parse_rmem(buf: bytes):
    """Yield (offset, [4 words]) from bootloader rmem output."""
    for line in buf.split(b"\n"):
        if b":" not in line:
            continue
        off_s, rest = line.split(b":", 1)
        w = rest.split()
        if len(w) != 4 or any(len(x) != 8 for x in w):
            continue
        try:
            yield int(off_s.strip(), 16), [int(x, 16) for x in w]
        except ValueError:
            continue


def rmem(link: Link, addr: int, length: int, chunk: int = BLOCK) -> bytes:
    """Read `length` bytes of flash at absolute address `addr` (0x400000+)."""
    out = bytearray()
    done = 0
    while done < length:
        want = min(chunk, length - done)
        link.drain(0.15)
        link.write(f"rmem {addr + done:x} {want}\r".encode())
        buf = b""
        last = time.time()
        need = (want + 15) // 16
        lines = 0
        end = time.time() + 15
        while time.time() < end and lines < need:
            c = link.read(0.05)
            if c:
                buf += c
                last = time.time()
            elif buf and time.time() - last > 0.6:
                break
        for off, words in parse_rmem(buf):
            for w in words:
                out += w.to_bytes(4, "little")
            lines += 1
        if lines == 0:
            raise RuntimeError(f"no rmem data at 0x{addr + done:x}")
        done += want
    return bytes(out[:length])


def partition(name: str, table: dict) -> dict:
    if name not in table:
        raise SystemExit(f"unknown partition '{name}' (have: {', '.join(table)})")
    return table[name]


def load_partitions() -> dict:
    if os.path.exists(PARTITIONS_FILE):
        with open(PARTITIONS_FILE) as f:
            data = json.load(f)
        return data.get("partitions", data)
    return DEFAULT_PARTITIONS


def dump_range(link: Link, flash_off: int, length: int, out_path: str,
               backup: bool = False) -> bytes:
    print(f"reading 0x{flash_off:06x}..0x{flash_off + length:06x} "
          f"({length} B, ~{length / 3700:.0f}s)")
    data = rmem(link, 0x400000 + flash_off, length)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(data)
    import hashlib
    print(f"  wrote {out_path} md5 {hashlib.md5(data).hexdigest()}")
    return data


# --------------------------------------------------------------------------
# write (Boot mode, application partitions)
# --------------------------------------------------------------------------
def write_partition(link: Link, name: str, part: dict, image_path: str,
                    retries: int, no_backup: bool) -> bool:
    img = open(image_path, "rb").read()
    print(f"{name}: image {len(img)} B, partition {part['size']} B, "
          f"type 0x{part.get('type', 0):02x}")
    if len(img) > part["size"]:
        print("ERROR: image larger than partition", file=sys.stderr)
        return False
    if len(img) < part["size"]:
        print(f"  note: image shorter than partition; writing {len(img)} B only")

    if not no_backup:
        os.makedirs(DEFAULT_BACKUP_DIR, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = os.path.join(DEFAULT_BACKUP_DIR, f"{name}_{stamp}.bin")
        print("backing up current partition first...")
        dump_range(link, part["offset"], len(img), bak, backup=True)

    if not enter_msg_mode(link):
        print("ERROR: could not enter message mode", file=sys.stderr)
        return False

    code = part.get("type", 0)
    if code not in (1, 4):
        print(f"ERROR: part '{name}' is not writable in Boot mode", file=sys.stderr)
        return False
    blocks = [img[i:i + BLOCK] for i in range(0, len(img), BLOCK)]
    total = len(blocks)
    t0 = time.time()
    for i, payload in enumerate(blocks):
        off = i * BLOCK
        frame = build_frame(off, payload, code, first=(i == 0))
        ok = False
        for attempt in range(1, retries + 1):
            try:
                link.drain(0.05)
                link.write(frame)
                ack = b""
                end = time.time() + (20.0 if i == 0 else 3.0)
                while time.time() < end and len(ack) < 16:
                    ack += link.read(0.05)
            except serial.SerialException:
                link.reopen()
                continue
            if len(ack) >= 16 and int.from_bytes(ack[4:8], "little") == off \
                    and ack[8] == 0:
                ok = True
                break
            print(f"  block 0x{off:05x} attempt {attempt}: {ack.hex(' ')}")
        if not ok:
            print("ERROR: block failed; re-run — do NOT power-cycle mid-write",
                  file=sys.stderr)
            return False
        if i % 16 == 0 or i == total - 1:
            el = time.time() - t0
            done = i + 1
            eta = el / done * (total - done)
            print(f"  {done}/{total} 0x{off:05x} {done * 100 // total}% "
                  f"(eta {eta:.0f}s)")
    print(f"write finished in {time.time() - t0:.1f}s; the MCU now boots the app")
    return True


# --------------------------------------------------------------------------
# ROM recovery
# --------------------------------------------------------------------------
ERASE_CMDS = [
    b"wmem 16a00040 ff",
    b"wmem 16a00030 20106",
    b"wmem 16a00020 47000000",
    b"wmem 16a00024 6",
    b"wmem 16a00030 20106",
    b"wmem 16a00020 47000000",
]


def rom_erase(link: Link):
    for c in ERASE_CMDS:
        link.drain(0.1)
        link.write(c + b"\r")
        r = link.read(1.2)
        print(f"  {c.decode()} -> {r[-40:]!r}")
    print("  chip erase (20 s)...")
    link.drain(0.1)
    link.write(b"wmem 16a00024 c7\r")
    t = time.time()
    r = b""
    while time.time() - t < 20:
        r += link.read(0.1)
    print(f"  erase done ({time.time() - t:.0f}s)")


def rom_write(link: Link, img: bytes, retries: int) -> bool:
    if not enter_msg_mode(link, 3.0):
        print("ERROR: ROM did not enter message mode", file=sys.stderr)
        return False
    blocks = [img[i:i + BLOCK] for i in range(0, len(img), BLOCK)]
    total = len(blocks)
    t0 = time.time()
    for i, payload in enumerate(blocks):
        off = i * BLOCK
        frame = build_frame(off, payload, 0x07, first=(i == 0))
        ok = False
        for attempt in range(1, retries + 1):
            try:
                link.drain(0.05)
                link.write(frame)
                ack = b""
                end = time.time() + (20.0 if i == 0 else 5.0)
                while time.time() < end and len(ack) < 16:
                    ack += link.read(0.05)
            except serial.SerialException:
                link.reopen()
                continue
            if len(ack) >= 16 and int.from_bytes(ack[4:8], "little") == off \
                    and ack[8] == 0:
                ok = True
                break
            print(f"  block 0x{off:05x} attempt {attempt}: {ack.hex(' ')}")
        if not ok:
            print("ERROR: ROM block failed; the chip is erased — re-run "
                  "recover, do not power-cycle", file=sys.stderr)
            return False
        if i % 32 == 0 or i == total - 1:
            el = time.time() - t0
            done = i + 1
            eta = el / done * (total - done)
            print(f"  {done}/{total} 0x{off:06x} {done * 100 // total}% "
                  f"(eta {eta:.0f}s)")
    print(f"ROM write finished in {time.time() - t0:.1f}s")
    return True


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_info(args):
    link = Link(args.port)
    if not boot_cli(link, args.wait, args.relay):
        return 2
    link.drain(0.2)
    link.write(b"platinfo\r")
    print(link.read(1.5).decode("latin1").strip())
    for label, addr, n in (("chipver", 0x0ACC017C, 16),
                           ("flash header", 0x400000, 16),
                           ("boot_param", 0x40D000, 16)):
        link.drain(0.1)
        link.write(f"rmem {addr:x} {n}\r".encode())
        r = link.read(1.0)
        lines = [x.strip() for x in r.split(b"\n")
                 if b":" in x and len(x.split(b":", 1)[1].split()) == 4]
        print(f"{label:12s} @0x{addr:08x}: "
              f"{lines[-1].decode('latin1') if lines else '?'}")
    link.close()
    return 0


def cmd_dump(args):
    table = load_partitions()
    if args.partition:
        p = partition(args.partition, table)
        off, length = p["offset"], p["size"]
    else:
        off, length = args.offset, args.length
        if length is None:
            length = 0x400000 - off
    if off is None:
        print("ERROR: give --partition or --offset", file=sys.stderr)
        return 2
    out = args.out or os.path.join(ROOT, "logs", f"dump_{off:06x}_{length:x}.bin")
    link = Link(args.port)
    if not boot_cli(link, args.wait, args.relay):
        return 2
    dump_range(link, off, length, out)
    link.close()
    return 0


def cmd_verify(args):
    table = load_partitions()
    if args.partition:
        p = partition(args.partition, table)
        off, length = p["offset"], p["size"]
    else:
        off, length = args.offset, args.length
    if off is None or length is None:
        print("ERROR: give --partition or --offset/--length", file=sys.stderr)
        return 2
    ref = open(args.infile, "rb").read()
    link = Link(args.port)
    if not boot_cli(link, args.wait, args.relay):
        return 2
    got = rmem(link, 0x400000 + off, length)
    link.close()
    n = min(len(ref), len(got), length)
    diffs = [i for i in range(n) if got[i] != ref[i]]
    if not diffs:
        print(f"MATCH: {n} bytes identical to {args.infile}")
        return 0
    print(f"MISMATCH: {len(diffs)} bytes differ, first at +0x{diffs[0]:x}")
    for i in diffs[:8]:
        print(f"  +0x{i:05x} device={got[i]:02x} file={ref[i]:02x}")
    return 5


def cmd_provision(args):
    """Set WiFi credentials on the running app (AT+WIFI_JOIN_AP)."""
    link = Link(args.port)
    link.drain(0.3)
    link.safe_write(b"AT+GET_VER\r")
    probe = link.read(1.0)
    if b"Unknown cmd" in probe and b"ATBM" not in probe:
        print("ERROR: no AT console (bootloader?). Power-cycle to the app.",
              file=sys.stderr)
        return 2
    print(f"provisioning SSID {args.ssid!r} (PSK hidden)")

    if args.disconnect:
        link.safe_write(b"AT+WIFI_DISCONNECT\r")
        link.read(1.5)

    link.safe_write(f"AT+WIFI_JOIN_AP={args.ssid},{args.psk}\r".encode())
    buf = b""
    connected = False
    badkey = False
    t0 = time.time()
    while time.time() - t0 < args.wait:
        chunk = link.read(0.2)
        if chunk:
            buf += chunk
        if b"WIFI_CONNECT_GOT_IP" in buf or b"dhcp: IP:" in buf:
            connected = True
            break
        if b"MIC fail" in buf:
            badkey = True
            break
        if b"Unknown cmd" in buf:
            break
    link.safe_write(b"AT+WIFI_STATUS\r")
    status = link.read(1.5).decode("latin1")
    link.close()

    for line in status.splitlines():
        if any(k in line for k in ("STA mode", "mac", "status", "ssid", "bssid",
                                   "channel", "enctype")):
            print("  " + line.strip())
    if connected:
        print("provisioned and connected")
        return 0
    if badkey:
        print("ERROR: join rejected (MIC fail) - wrong PSK?", file=sys.stderr)
        return 3
    print("ERROR: did not connect", file=sys.stderr)
    return 4


def cmd_ble_provision(args):
    """Provision WiFi over BLE SmartConfig (needs bleak + a BLE adapter)."""
    if not args.yes:
        print("refusing without --yes (this resets the stored WiFi config)")
        return 2
    try:
        import asyncio
        import ble_smartcfg
    except ImportError as e:
        print(f"ERROR: {e} (pip install bleak)", file=sys.stderr)
        return 2

    if args.reset:
        print("resetting stored WiFi config (AT+FLASH_CONFIG_RESET + reboot)...")
        s = serial.Serial(args.port, 115200, timeout=0.3)
        s.write(b"AT+FLASH_CONFIG_RESET\r")
        s.flush()
        time.sleep(1.0)
        s.write(b"AT+REBOOT\r")
        s.flush()
        time.sleep(0.3)
        s.close()
        time.sleep(12)

    print("starting BLE smart-config mode...")
    s = serial.Serial(args.port, 115200, timeout=0.3)
    s.reset_input_buffer()
    s.write(b"AT+BLE_SMT_START\r")
    s.flush()
    time.sleep(0.8)
    s.close()

    addr = args.addr
    if not addr:
        addr = asyncio.run(ble_smartcfg.find_device(10.0))
    if not addr:
        print("ERROR: BLE device not found (name AltoBeam, service 0xFAC1)",
              file=sys.stderr)
        return 3
    print(f"provisioning via BLE at {addr}")
    frames, acks = asyncio.run(ble_smartcfg.provision(
        addr, args.ssid, args.psk, args.language, args.region,
        delay=args.delay, listen=args.listen))
    print(f"sent {len(frames)} frames, {len(acks)} ack(s)")
    if not acks:
        print("ERROR: no ACKs from the device", file=sys.stderr)
        return 4

    print("waiting for the MCU to join...")
    deadline = time.time() + args.wait
    while time.time() < deadline:
        s = serial.Serial(args.port, 115200, timeout=0.3)
        s.reset_input_buffer()
        s.write(b"AT+WIFI_STATUS\r")
        s.flush()
        b = b""
        t = time.time()
        while time.time() - t < 1.5:
            b += s.read(s.in_waiting or 1)
        s.close()
        txt = b.decode("latin1")
        lines = [l.strip() for l in txt.splitlines()
                 if "status" in l or "ssid" in l]
        if "connect]" in txt and args.ssid in txt:
            print("  " + "\n  ".join(lines))
            print("provisioned and connected over BLE")
            return 0
        time.sleep(2)
    print("ERROR: did not connect in time", file=sys.stderr)
    return 5


def cmd_write(args):
    table = load_partitions()
    p = partition(args.partition, table)
    if p.get("write") != "boot":
        print(f"ERROR: '{args.partition}' is not writable in Boot mode "
              f"(use recover)", file=sys.stderr)
        return 2
    image = args.infile or DEFAULT_IMAGES.get(args.partition)
    if not image or not os.path.exists(image):
        print("ERROR: no image given/found", file=sys.stderr)
        return 2
    if not args.yes:
        print("refusing to write without --yes")
        return 2
    link = Link(args.port)
    if not boot_cli(link, args.wait, args.relay):
        return 2
    ok = write_partition(link, args.partition, p, image,
                         args.retries, args.no_backup)
    link.close()
    return 0 if ok else 4


def cmd_recover(args):
    table = load_partitions()
    image = args.image or DEFAULT_IMAGES["full" if not args.boot_only else "boot"]
    img = open(image, "rb").read()
    print(f"recovery image {image} ({len(img)} B)")
    if not args.yes:
        print("refusing to recover without --yes (this ERASES the whole flash)")
        return 2
    link = Link(args.port)
    print("Waiting for ROM code: ground BOOT_SEL (hold low) and power-cycle.")
    mode = wait_mode(link, args.wait, False, hold_enter=False, want="rom")
    if mode != "rom":
        print("ERROR: ROM mode not reached", file=sys.stderr)
        return 2
    print("ROM mode ready")
    rom_erase(link)
    ok = rom_write(link, img, args.retries)
    link.close()
    if not ok:
        return 4
    print("\nRecovery write finished.")
    print("Next: cut the BOOT_SEL ground and power-cycle the camera.")
    print("The bootloader banner should appear; then run `info` / `dump`.")
    return 0


def main():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", default="/dev/ttyUSB1")
    common.add_argument("--relay", action="store_true",
                        help="power-cycle the camera via relayset.py (lab setup)")
    common.add_argument("--wait", type=float, default=120.0,
                        help="seconds to wait for the requested mode")

    ap = argparse.ArgumentParser(
        description="ATBM6461 flash tool (Boot mode + ROM recovery)",
        epilog="See recovery6461/ATBM6461-TOOL.md for the full manual.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("info", parents=[common], help="bootloader/chip info")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("dump", parents=[common], help="read flash")
    p.add_argument("--partition")
    p.add_argument("--offset", type=lambda x: int(x, 0))
    p.add_argument("--length", type=lambda x: int(x, 0))
    p.add_argument("--out")
    p.set_defaults(func=cmd_dump)

    p = sub.add_parser("verify", parents=[common], help="compare flash with a file")
    p.add_argument("--partition")
    p.add_argument("--offset", type=lambda x: int(x, 0))
    p.add_argument("--length", type=lambda x: int(x, 0))
    p.add_argument("--in", dest="infile", required=True)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("provision", parents=[common],
                       help="set WiFi credentials on the running app")
    p.add_argument("--ssid", required=True)
    p.add_argument("--psk", required=True)
    p.add_argument("--disconnect", action="store_true")
    p.set_defaults(func=cmd_provision)

    p = sub.add_parser("ble-provision", parents=[common],
                       help="provision WiFi over BLE SmartConfig")
    p.add_argument("--ssid", required=True)
    p.add_argument("--psk", required=True)
    p.add_argument("--addr")
    p.add_argument("--language", default="en")
    p.add_argument("--region", default="US")
    p.add_argument("--no-reset", dest="reset", action="store_false")
    p.add_argument("--delay", type=float, default=0.3)
    p.add_argument("--listen", type=float, default=6.0)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_ble_provision)

    p = sub.add_parser("write", parents=[common], help="write an application partition")
    p.add_argument("--partition", required=True)
    p.add_argument("--in", dest="infile")
    p.add_argument("--retries", type=int, default=6)
    p.add_argument("--no-backup", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_write)

    p = sub.add_parser("recover", parents=[common],
                       help="ROM-mode erase + full image write")
    p.add_argument("--image")
    p.add_argument("--boot-only", action="store_true")
    p.add_argument("--retries", type=int, default=6)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_recover)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
