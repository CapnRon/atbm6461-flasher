# ATBM6461 UART flash protocol (reverse-engineered)

Source: full byte capture of the vendor `bootloader_GUI.exe` V1.0.52 burn
(`logs/burn_proto3.log`, strace on the Wine dosdevice fd, 448 unique blocks).
Verified by rebuilding every captured frame bit-exactly and by a full flash
with our own tool (`src/atbm6461_flash.py`, 496/496 blocks, 209.9 s at 115200).

## Getting into download mode

* MCU UART: `/dev/ttyUSB1`, 115200 8N1 (SoC console is `/dev/ttyUSB0`).
* Power-cycle with **Enter (CR) held during power-on**: GPIO2 high (normal
  BOOT_SEL), GPIO5 high, drop GPIO3, then raise GPIO3 while spamming `\r`.
  GPIO2 low does *not* enter download mode (silent).
* Bootloader prints `>` and echoes `>` for each CR.

## Sequence

```
host -> "platinfo\n"                  (informational; prints iot_boot_sect etc.)
host -> "rmem acc017c ac22345\n"      (chip version, 0xB3 for this part)
host -> "\nfwupdata 115200\n\x00"
mcu  <- "change Msg mode v2"
```

After that the link is binary until reset.

## Frame

16-byte header + payload (max 4096):

| bytes | value | meaning |
|---|---|---|
| 0-1 | `f3 a5` | sync |
| 2-3 | `49 12` | type |
| 4-5 | payload+12, LE | length |
| 6-7 | `01 80` | constant |
| 8-11 | offset, LE | stream offset within the current file |
| 12 | 0x01 on first block, else 0x00 | first-block marker |
| 13 | **0x01 = fw_update1 (CODE1), 0x04 = fw_update2 (CODE2)** | target file |
| 14-15 | checksum, LE | `sum16_le(frame[4:14] + payload) & 0xFFFF` |

The checksum is a plain 16-bit little-endian word sum (not a CRC), verified
on all 448 captured frames. Bytes 12-13 are inside the checksum.

Two transfers, each with offsets starting at 0:

1. fw_update1 → CODE1 at flash `0x10000`, flag byte 0x01, 48 blocks.
2. fw_update2 → CODE2 at flash `0x40000`, flag byte 0x04, 448 blocks.

The MCU erases the target region when the first block of each file arrives
(a rejected first block still erases — do not send a bad first frame).

## Ack

16 bytes, no framing:

```
10 00 01 80 <offset LE u32> <status> 00 00 00 01 00 00 00
```

* status 0x00 = accepted
* status 0x02 = rejected (bad checksum), no write
* offset 0x1000 etc. is echoed; retransmit on timeout (vendor retries ~0.4 s)

After the final ack the MCU jumps to the app (`init_cache_func` appears on
the UART, then the app banner/WiFi status).

## Using our flasher

See `ATBM6461-TOOL.md` for the complete tool manual (info/dump/verify/write/
recover). The older app-only script is kept as `src/atbm6461_flash.py`.

Run the tool **first**; it holds Enter for you, tells you when to power the
device, and reports progress:

```
python3 /root/a1-work/src/atbm6461_flash.py \
    --fw1 /root/a1-work/recovery6461/fw_update1.bin \
    --fw2 /root/a1-work/recovery6461/fw_update2.bin
```

* It sends CR every 100 ms and probes `fwupdata` once a second.
* If the app is running it prints `app is running - power-cycle the camera
  now`; power-cycling while the tool runs is the intended flow.
* The bootloader only samples input in a short window at power-on and then
  waits `bootdelay` (~10 s) before booting the app, so the continuous Enter
  matters.
* The app console also answers `>`, so detection uses the bootloader's
  `change Msg mode v2` reply, not the prompt.
* Power transients can glitch the USB-serial link; the tool reopens the port
  and retries the block.
* `--handshake-only` stops after `change Msg mode v2` (writes nothing),
  `--wait N` sets the entry timeout (default 120 s), `--dry-run` prints the
  first frames.

Measured: 209.9 s for 2,031,128 bytes (~9.7 KB/s), no retries.

## Traps

* Wine rewrites `dosdevices/com5` to `/dev/ttyS4` at startup; all writes then
  return EIO and the vendor GUI silently claims "erase may be success".
  Workaround used: `mount --bind /dev/ttyUSB1 /dev/ttyS4`.
* The vendor app's extra un-framed writes after each block are its own
  retry artifacts; they are not part of the protocol.
* `AT+FLASH_4M_TEST` (SoC side) is a destructive flash R/W/erase test.

## ROM-code mode (bootloader lost / blank flash)

Entry (hardware): hold **BOOT_SEL low through power-on** (GPIO2 is *not* a reset
line on our relay board; the physical boot pin must be grounded). The ROM code
detects the SPI flash (GD25Q32, id 0x1640C8) and prints, after any input byte:

```
ROM_spi_init success!  flash wakeup start!  device id:0x1640C8
ROM_flash_init success!  lmac uart download mode start
```

Its CLI is different from the flash bootloader:
`flashErase, brate, boot, fwupdata, wmem, rmem, help` (no platinfo/swap/wbp).

### Erase (full chip, ~17.6 s — must be in the same session as the write)

Captured from the GUI's EraseFlash button and scripted in `src/rom_erase.py`:

```
wmem 16a00040 ff
wmem 16a00030 20106
wmem 16a00020 47000000
wmem 16a00024 6
wmem 16a00030 20106
wmem 16a00020 47000000
wmem 16a00024 c7        -> wait ~20 s before writing
```

### Write (same Msg-v2 as the bootloader, file type 0x07 = boot region)

Frame layout identical, checksum `sum16_le(frame[4:14] + payload)`,
offsets are **absolute flash offsets** and the boot region is:

| flash | contents | size |
|---|---|---|
| 0x0 | IVB header (`45 ab 00 00 …`, entry 0x401000, len 0xC000, baud 0x1C200) | 0x1000 |
| 0x1000 | bootloader code | 0xC000 |
| 0xD000 | boot_param block (`a7 32 00 00 8c 56 …`) | 0x100 |

Full image: `recovery6461/boot_image_full.bin`, 53,504 B,
md5 `f29106c753396a4cc010675281bb615d` = `ref[0x0:0xD100]`.
Writing it without the 0xD000 boot_param block leaves the bootloader silent.

The GUI's `flash_one_bin` option writes the whole 4 MB image exactly this way
(type 0x07, file offsets) — after the case is fixed it died at 0x89000 on its
own decode errors, while our script wrote every block with status 0.

Scripted: `src/rom_flash_boot.py` (13–14 blocks, ~5 s). Verify afterwards with
`src/verify_bootloader.py` (rmem 0x400000..0x40D100) or by booting with
BOOT_SEL high.

Recovery sequence that worked:
1. BOOT_SEL low, power cycle -> ROM CLI.
2. `rom_erase.py` (20 s).
3. `rom_flash_boot.py` full image.
4. BOOT_SEL high, power cycle -> banner + `>` (verified 53,504/53,504 match).
5. Flash CODE1/CODE2 with `atbm6461_flash.py` (496 blocks, 209 s).
