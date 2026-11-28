#!/usr/bin/env python3
"""ATBM6461 BLE SmartConfig provisioning (protocol recovered from the
Septekon/AJCloud app, class net.ajcloud.wansviewplus....BluetoothCmd).

Frames written to characteristic 0xFAC2 (service 0xFAC1), plaintext mode
(byte0 = 1 when the device advertises encryptionType 0):

  start    [0, seq, 0, 0x11]
  ssid     [1, seq, chk, 1, total_len, chunk_idx(1..), 14-byte chunk]
  passwd   [0, seq, 0, 2]  then
           [1, seq, chk, 2, total_len, chunk_idx(0..), 14-byte chunk]
  language [1, seq, chk, 4, len, data]
  region   [1, seq, chk, 5, len, data]
  end      [1, seq, 0, 0xEE]

chk = ((total_len + chunk_idx + sum(chunk14)) & 0xFF)
"""
import argparse
import asyncio
import sys

from bleak import BleakClient, BleakScanner

WRITE = "0000fac2-0000-1000-8000-00805f9b34fb"
NOTIFY = "0000fac3-0000-1000-8000-00805f9b34fb"


def chk(total_len: int, idx: int, chunk14: bytes) -> int:
    return (total_len + idx + sum(chunk14)) & 0xFF


def field_packets(seq: int, payload: bytes, ftype: int, idx_base: int):
    out = []
    total = len(payload)
    n = (total + 13) // 14
    for i in range(n):
        chunk = payload[i * 14:(i + 1) * 14]
        chunk14 = chunk + b"\x00" * (14 - len(chunk))
        idx = i + idx_base
        out.append(bytes([1, seq & 0xFF, chk(total, idx, chunk14), ftype,
                          total & 0xFF, idx & 0xFF]) + chunk)
        seq = (seq + 1) & 0xFF
    return out, seq


def build_frames(ssid: str, psk: str, language: str, region: str,
                 idx_base: int = 1, pwd_base: int = 0):
    frames = []
    seq = 1
    frames.append(bytes([0, seq, 0, 0x11]))
    seq = (seq + 1) & 0xFF
    ssid_pkts, seq = field_packets(seq, ssid.encode(), 1, idx_base)
    frames += ssid_pkts
    frames.append(bytes([0, seq, 0, 2]))
    seq = (seq + 1) & 0xFF
    pwd_pkts, seq = field_packets(seq, psk.encode(), 2, pwd_base)
    frames += pwd_pkts
    lang_pkts, seq = field_packets(seq, language.encode(), 4, 0)
    frames += lang_pkts
    region_pkts, seq = field_packets(seq, region.encode(), 5, 0)
    frames += region_pkts
    frames.append(bytes([1, seq, 0, 0xEE]))
    return frames


async def provision(addr: str, ssid: str, psk: str, language: str = "en",
                    region: str = "US", delay: float = 0.3,
                    listen: float = 6.0, quiet: bool = False):
    frames = build_frames(ssid, psk, language, region)
    acks = []
    async with BleakClient(addr, timeout=20.0) as client:
        def cb(_c, data: bytearray):
            acks.append(bytes(data))

        await client.start_notify(NOTIFY, cb)
        for f in frames:
            if not quiet:
                print("  tx:", f.hex(" "))
            await client.write_gatt_char(WRITE, f, response=True)
            await asyncio.sleep(delay)
        await asyncio.sleep(listen)
        await client.stop_notify(NOTIFY)
    return frames, acks


async def find_device(timeout: float = 10.0):
    devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
    for dev, adv in devices.values():
        if any(u.lower().startswith("0000fac1") for u in adv.service_uuids) or \
                (dev.name or "").lower() == "altobeam":
            return dev.address
    return None


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--addr", default="38:77:07:E3:68:1B")
    ap.add_argument("--ssid", required=True)
    ap.add_argument("--psk", required=True)
    ap.add_argument("--language", default="en")
    ap.add_argument("--region", default="US")
    ap.add_argument("--idx-base", type=int, default=1)
    ap.add_argument("--pwd-base", type=int, default=0)
    ap.add_argument("--delay", type=float, default=0.25)
    ap.add_argument("--no-lang", action="store_true")
    ap.add_argument("--listen", type=float, default=6.0)
    args = ap.parse_args()

    frames = []
    seq = 1
    frames.append(bytes([0, seq, 0, 0x11]))
    seq = (seq + 1) & 0xFF

    ssid_pkts, seq = field_packets(seq, args.ssid.encode(), 1, args.idx_base)
    frames += ssid_pkts

    frames.append(bytes([0, seq, 0, 2]))
    seq = (seq + 1) & 0xFF
    pwd_pkts, seq = field_packets(seq, args.psk.encode(), 2, args.pwd_base)
    frames += pwd_pkts

    if not args.no_lang:
        lang_pkts, seq = field_packets(seq, args.language.encode(), 4, 0)
        frames += lang_pkts
        region_pkts, seq = field_packets(seq, args.region.encode(), 5, 0)
        frames += region_pkts

    frames.append(bytes([1, seq, 0, 0xEE]))

    for f in frames:
        print("  tx:", f.hex(" "))

    async with BleakClient(args.addr, timeout=20.0) as client:
        def cb(_c, data: bytearray):
            print("  rx:", data.hex(" "), repr(bytes(data)))

        await client.start_notify(NOTIFY, cb)
        for f in frames:
            await client.write_gatt_char(WRITE, f, response=True)
            await asyncio.sleep(args.delay)
        await asyncio.sleep(args.listen)
        await client.stop_notify(NOTIFY)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
