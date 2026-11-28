# ATBM6461 flash tool — manual & reference

`src/atbm6461.py` replaces the vendor's Altobem WIFI IOT GUI
(`bootloader_GUI.exe` V1.0.52) for the Wansview A1 / T23ZN camera.
Everything below was verified on the unit itself; the raw protocol is in
`PROTOCOL-ATBM6461-UART.md`.

---

## 1. Device architecture

The camera has two independent processors:

* **Ingenic T23** — the "SoC", runs Thingino Linux, reaches us at
  192.168.2.128.
* **ATBM6461** — the WiFi/MCU chip, 4 MB SPI flash (GD25Q32, id `0x1640C8`).
  The tool only talks to this chip, over `/dev/ttyUSB1` at 115200 8N1.
  The T23 console is `/dev/ttyUSB0` and is not used by the tool.

Inside the ATBM6461 flash there are three executable layers:

| layer | entry | what it is |
|---|---|---|
| ROM code | mask ROM in the chip | tiny bootstrap, cannot be erased |
| flash bootloader | flash `0x1000` (loaded via the IVB at `0x0`) | 48 KB program, banner `bootloader.flashIotBoot… fw_version 22156` |
| application | flash `0x10000` (CODE1) + `0x40000` (CODE2) | WiFi/BLE/GPIO logic, powers the T23 |

Boot chain: **ROM → IVB header → bootloader → application**.
Each stage can instead wait on UART for a download, which is what the two
service modes are.

## 2. Flash layout (verified)

| region | offset | size | notes |
|---|---|---|---|
| IVB header | `0x000000` | `0x001000` | magic `45 ab 00 00`, entry `0x401000`, len `0xC000`, baud `0x1C200` |
| bootloader | `0x001000` | `0xC000` | code |
| boot_param | `0x00D000` | `0x000100` | `a7 32 00 00 8c 56 …`; **required**, blank = silent boot |
| gap | `0x00D100` | `0x002F00` | erased |
| CODE1 (ICCM) | `0x010000` | `0x030000` | `fw_update1.bin` |
| CODE2 | `0x040000` | `0x1BFE18` | `fw_update2.bin`; may overlap config by 0x218 B |
| config | `0x1FFC00` | `0x000A00` | survives normal operation |
| gap | `0x200600` | `0x05FA00` | |
| OTA CODE1 | `0x260000` | `0x024000` | zlib image (used by OTA updates) |
| OTA CODE2 | `0x284000` | `0x17BF00` | zlib image |
| tail | `0x3FFF00` | `0x000100` | factory data in the reference dump |

The table lives in `recovery6461/partitions.json` (editable; the tool falls
back to built-in defaults).

## 3. The two service modes

### 3.1 Boot mode — the flash bootloader CLI

* Enter: **BOOT_SEL high** (normal) and hold **Enter** while powering on.
* You see: banner + `>` prompt.
* CLI: `platinfo`, `rmem`, `wmem`, `swap`, `wbp`, `boot`, `fwupdata`, `help`.
* Capabilities: read flash (`rmem`, address **hex**, length **decimal**),
  write CODE1/CODE2 (Msg-v2 types `0x01`/`0x04`), full-partition erase.
* Limitations: **cannot** write the boot region (type `0x07` is not
  accepted here) and cannot write config/OTA/tail.

### 3.2 ROM code mode — the chip downloader (recovery)

* Enter: **BOOT_SEL low held through power-on**. On this board the relay's
  `GPIO2` line is reset-like (low = silence), so the physical boot pin must
  be grounded (a soldered wire + switch is ideal).
* You see (after sending any byte): `ROM_spi_init success! … device
  id:0x1640C8 … ROM_flash_init success! lmac uart download mode start`.
* CLI: `flashErase`, `brate`, `boot`, `fwupdata`, `wmem`, `rmem`, `help`.
* Capabilities: **chip erase** (`wmem 16a00024 c7`, ~20 s), and Msg-v2
  **type `0x07` with absolute offsets** — writes any flash region,
  including the bootloader itself.
* Limitations: no flash readback (`rmem` only reaches registers), so a ROM
  write can only be verified by booting.

### 3.3 Choosing a mode

| you want… | mode | command |
|---|---|---|
| inspect / dump / verify | Boot | `info`, `dump`, `verify` |
| update the application | Boot | `write --partition code1|code2` |
| restore bootloader or whole flash | ROM | `recover` |

## 4. Hardware

* UART: FTDI on `/dev/ttyUSB1` (MCU), 115200 8N1; CH340 on `/dev/ttyUSB0`
  (T23, unused by the tool).
* Lab relay on `/dev/ttyACM0` (`src/relayset.py`):
  * `GPIO3` = board power (`low` = on)
  * `GPIO5` = T23 bypass (`low` = keep the SoC powered)
  * `GPIO2` = reset-like line (`low` holds the MCU silent)
* BOOT_SEL is **not** on the relay; ground it physically for ROM mode.

`--relay` makes the tool power-cycle (`3=high` 6 s → `3=low`) while it
holds Enter; without it, power-cycle by hand when prompted.

## 5. Requirements

* Python 3 + `pyserial`
* The port free (close gtkterm etc.)
* `src/relayset.py` present if `--relay` is used

## 6. Commands

All commands accept `--port`, `--relay`, `--wait SECONDS`.

### 6.1 `info`

Reads `platinfo`, the chip version (`0x0ACC017C` → `0xB3`), the IVB header
(`0x400000`) and the boot_param (`0x40D000`).

```
python3 src/atbm6461.py info
```

### 6.2 `dump`

Read flash, resumable by nature (each chunk is independent), writes a `.bin`
and prints its md5.

```
# whole flash (4 MB, ~19 min)
python3 src/atbm6461.py dump --out logs/full.bin

# one partition (~15 s .. 8 min)
python3 src/atbm6461.py dump --partition boot --out logs/boot.bin
python3 src/atbm6461.py dump --partition code1 --out logs/code1.bin

# arbitrary range
python3 src/atbm6461.py dump --offset 0x1ffc00 --length 0xa00 --out logs/cfg.bin
```

Speed is limited by the bootloader's ASCII output: ~3.7 KB/s.
boot 53 KB ≈ 15 s, CODE1 192 KB ≈ 53 s, CODE2 1.8 MB ≈ 8 min, 4 MB ≈ 19 min.

### 6.3 `verify`

Read flash and compare with a file (md5-equivalent, reports first differing
bytes and their offsets).

```
python3 src/atbm6461.py verify --partition boot --in recovery6461/boot_image_full.bin
python3 src/atbm6461.py verify --partition code1 --in recovery6461/fw_update1.bin
```

### 6.4 `write`

Writes an **application** partition (CODE1 or CODE2). Requires `--yes`.

* **Full partition only.** A partial write is refused because the first
  block erases the whole partition (partial ranges therefore destroy data).
  Read-modify-write is deliberately not implemented.
* **Pre-write backup:** the current partition is dumped to
  `logs/backups/<name>_<timestamp>.bin` before writing (`--no-backup` to
  skip; the backup can add minutes for CODE2).
* Verification afterwards needs a second boot-mode entry (`verify`).

```
python3 src/atbm6461.py write --partition code1 --yes              # default image
python3 src/atbm6461.py write --partition code2 --yes --no-backup
python3 src/atbm6461.py write --partition code1 --in my.bin --yes
```

The MCU boots the application when the transfer ends.

### 6.5 `recover`

Restores the bootloader or the whole flash from **ROM mode**. Requires
`--yes` (it chip-erases everything).

```
# default: full 4 MB image (~7-10 min write + 20 s erase)
python3 src/atbm6461.py recover --yes

# boot region only (53 KB) — the application is gone afterwards
python3 src/atbm6461.py recover --boot-only --yes
```

The tool prints the hardware instruction, waits for the ROM banner, runs
the erase sequence, writes the image with progress/ETA, and then tells you
to cut the BOOT_SEL ground and power-cycle.

**A chip erase wipes config/OTA/tail.** Only the image you write is
restored; use the full 4 MB reference image to restore everything, or
restore the app afterwards with `write` (config survives, OTA/tail stay
erased).

## 7. Exit codes

| code | meaning |
|---|---|
| 0 | success |
| 2 | wrong mode / missing argument / not confirmed |
| 3 | handshake (`change Msg mode v2`) failed |
| 4 | a block failed (re-run; do not power-cycle mid-write) |
| 5 | verify mismatch |

## 8. Protocol summary

Msg-v2 frame (both modes):

```
f3 a5 49 12 | len = payload+12 (LE u16) | 01 80 |
offset (LE u32) | first | type | checksum (LE u16) | payload
checksum = sum of 16-bit little-endian words over frame[4:14] + payload
```

| type | target | mode |
|---|---|---|
| `0x01` | CODE1 at `0x10000` | Boot |
| `0x04` | CODE2 at `0x40000` | Boot |
| `0x07` | absolute offset (boot/full image) | ROM only |

ACK: `10 00 01 80 | offset (LE u32) | status | 00 00 00 01 00 00 00`;
status `0x00` = accepted. Retransmit on timeout (first block needs up to
20 s because it erases).

ROM erase sequence (20 s wait, same session as the write):

```
wmem 16a00040 ff
wmem 16a00030 20106
wmem 16a00020 47000000
wmem 16a00024 6
wmem 16a00030 20106
wmem 16a00020 47000000
wmem 16a00024 c7
```

`rmem` (Boot mode): **address in hex, length in decimal**; output is four
32-bit words per line, printed byte-swapped relative to memory.

The vendor GUI's own failures (`DOWNLOAD_ERR_DECODE`, `Count(1460)`) come
from extra raw writes it interleaves between frames; the device accepts the
clean stream from this tool.

## 9. Safety rules

1. Never abort a transfer half-way: the first block erased the partition and
   the MCU waits for the rest; a power cut leaves the partition blank.
2. Partial writes are refused for a reason — see above.
3. ROM mode needs the physical BOOT_SEL ground; if the bootloader is gone,
   ROM mode is the only way back.
4. Keep the reference images: `firmware_full.bin` (4 MB) and
   `boot_image_full.bin` (boot region).
5. `--relay` power-cycles the camera; it is lab-specific.

## 10. Troubleshooting

| symptom | cause / fix |
|---|---|
| “bootloader not reached” | power-cycle with Enter held; on the app it prints WiFi logs. `--relay` automates the cycle. |
| ROM mode not detected | BOOT_SEL must be low **through** power-on; the ROM prints only after input. |
| serial `EIO` / “device reports readiness…” | USB glitch on power cuts; the tool reopens automatically. |
| `unknown partition` | name not in `partitions.json`. |
| write stalls at block 0 | erase still running; the first ACK can take ~20 s. |
| mid-write failure | re-run the same write; do not power-cycle until it completes. |
| `platinfo` shows a different family string | strings are built at runtime; compare the boot banner instead. |

## 11. Recovery runbook (proven end-to-end)

1. Ground the MCU BOOT_SEL through a switch or wire.
2. Power-cycle (`3=high` 6 s → `3=low`).
3. `python3 src/atbm6461.py recover --yes` (waits for ROM, erases, writes
   the full image).
4. Cut the BOOT_SEL ground, power-cycle.
5. Expect: `bootloader.flashIotBoot… fw_version 22156` + `>`.
6. `python3 src/atbm6461.py info` and `verify --partition boot --in
   recovery6461/boot_image_full.bin`.
7. If only the boot region was restored (`--boot-only`), flash the app:
   `write --partition code1 --yes` then `write --partition code2 --yes`.

## 11b. Firmware bundles and BLE (1.0.9u1 findings)

The SoC rootfs carries `system/mcu_fw/mcu_fw.bin` (+ `mcu_fw.ini` with
`VERSION=`), a bundle the camera's userspace updater can send to the MCU:

```
0x000  5a 47 f2 10          magic
0x014  u32 le               compressed CODE1 size
0x018  u32 le               compressed CODE2 size
0x200  zlib                 CODE1 (196,608 B)
...    zlib                 CODE2 (1,834,520 B), 0x200-aligned
```

`src/extract_mcu_bundle.py mcu_fw.bin OUTDIR` writes `code1.bin` / `code2.bin`
ready for `write`. Verified: the 1.0.6u7 bundle extracts to exactly this
camera's current images (md5 `a9c204e1…` / `3bfea557…`).

Version comparison (1.0.9u1 vs 1.0.6u7): same image sizes; SDK 2.10
(Apr 21 2026) vs 2.0.5 (Nov 10 2025). 1.0.9 adds, among ~600 changed
strings:

* **BLE HID mouse**: `AT+BLE_MOUSE_START`, `BLE_Mouse_Start!`,
  `blemouse_tx_reset`, NimBLE 4.2 `hid_mouse_demo`, BLE version query
  (`get-ble-version`), HCI tracing;
* `AT+AJC_REBOOT_TEST`, `EN_FEM[%d]` (external front-end module enable);
* a much larger AT set (210 commands: sockets, `AT+PING`, iperf, GPIO/I2C/
  SPI, `AT+DTM_*`, `AT+FLASH_4M_TEST` — do not run that one).

Flashing 1.0.9u1 CODE1+CODE2 works, but **WiFi provisioning breaks**: the
MCU associates to the real SSID yet the 4-way handshake fails (`MIC fail`),
because SDK 2.10 no longer accepts the credential message the SoC sends at
boot. Provision the MCU directly once:

```
AT+WIFI_JOIN_AP=<ssid>,<psk>
```

It answers `+OK`, gets DHCP and the credentials are **stored in the MCU
config** (survives cold boots; observed `WIFI_CONNECT_GOT_IP` with no MIC
failures afterwards). Verified on 1.0.9u1: WiFi WPA2-PSK, HTTP :80 and SSH
:22 open, RTSP 554 closed on that build; BLE starts advertising on
`AT+BLE_MOUSE_START` (not auto-started at boot).

Never commit a personal SSID/PSK: the config sector of a full dump contains
them in clear.

## 11c. WiFi provisioning (fresh flash)

The MCU keeps its WiFi credentials in its own config. Three ways to set them:

**Wired (recommended, any build with the AT console):**

```
python3 src/atbm6461.py provision --ssid <name> --psk <pass> --disconnect
```

It issues `AT+WIFI_JOIN_AP=<ssid>,<psk>`, waits for `WIFI_CONNECT_GOT_IP`,
prints `AT+WIFI_STATUS`, and reports `MIC fail` as a wrong-PSK error. The
credentials persist across cold boots. No boot mode needed — the app must be
running. (The console echoes the command, so keep the terminal private; never
commit credentials.)

**BLE SmartConfig (vendor app):** the BLE application in 1.0.9u1 is
`ble_smart_cfg` (source path `…/nimble_v42/user_app/ble_smart_cfg/`), with
`ble_smart_info.step`, `BLE_SMART_CFG_STATUS_BUSY`, `ble notify ok`,
`ssid %s ssid_len %d passwd %s pwdlen %d,key_mgmt %d`, `WIFI connect ok!!!`
and `ble_name:%s`. So the phone can push SSID/PSK over a GATT characteristic.
`AT+BLE_SMT_START` is the mode entry; our console logs flood with
`LMACtoUMAC_CopySdiot too many bug` in that state, and the GATT service UUID
and framing still need to be extracted or taken from the vendor app.

**WiFi SmartConfig (vendor app):** `AT+SMART_CFG_START` disconnects WiFi and
scans channels 1–13 for the SmartConfig frames (`START_SMARTCONFIG scan`);
`AT+SMART_CFG_STOP` returns to normal. Needs a compatible phone app.

The HID mouse (`AT+BLE_MOUSE_START`, NimBLE `hid_mouse_demo`) is an SDK demo
compiled into the BLE app tree, not the provisioning path — it is what the
vendor used to bring the BLE stack up.

On a fresh flash: with 1.0.6u7 the SoC provisions the MCU automatically over
the WSM interface; with 1.0.9u1 that message is incompatible (SDK 2.10), so
use `provision` (wired) once.

## 12. State of the unit and open items

* Camera operational after the recovery: bootloader, CODE1, CODE2 and config
  restored; **OTA areas and tail are erased** (chip erase) — a full-image
  `recover` restores them.
* Now running **1.0.9u1** (BLE build) with WiFi manually provisioned; the
  1.0.6u7 images remain in `recovery6461/fw_update1.bin`/`fw_update2.bin`
  for an immediate revert.
* Open questions:
  * meaning of frame header types `0x02/0x03/0x05/0x06`;
  * exact erase granularity of a type's first block (whole partition
    observed; sector-level not measured);
  * whether config can be written in Boot mode with another type;
  * `flash_one_bin` (type 7) is ROM-only here.

## 13. Files

| path | purpose |
|---|---|
| `src/atbm6461.py` | this tool |
| `src/atbm6461_flash.py` | earlier app-only flasher (kept, proven) |
| `src/rom_erase.py` | captured vendor erase sequence |
| `src/rom_flash_boot.py` | type-7 boot-image writer |
| `src/verify_bootloader.py` | rmem readback compare |
| `src/relayset.py` | relay control |
| `recovery6461/fw_update1.bin` | CODE1 (196,608 B) |
| `recovery6461/fw_update2.bin` | CODE2 (1,834,520 B) |
| `recovery6461/bootloader.bin` | bootloader region only (49,408 B) |
| `recovery6461/boot_image_full.bin` | IVB+bootloader+boot_param (53,504 B) |
| `recovery6461/firmware_full.bin` | full 4 MB reference image |
| `recovery6461/partitions.json` | partition table (editable) |
| `recovery6461/PROTOCOL-ATBM6461-UART.md` | raw protocol notes |
| `logs/burn_proto3.log` | vendor app-flash capture (18 MB) |
| `logs/bootloader_rom2.log` | ROM-mode erase + GUI failures |
| `logs/gui_onebin.log` | GUI one-bin attempt (type 7) |

## 14. History

* Reverse-engineered the vendor Msg-v2 protocol (frame, checksum file types)
  from a strace capture; validated 448/448 frames.
* Lost the bootloader while testing type `0x07` in Boot mode; discovered the
  ROM downloader, the erase sequence and the type-7 absolute write; restored
  the boot region and verified 53,504/53,504 bytes.
* Built this tool; validated `info`, `dump` (byte-exact), `verify`, and a full
  CODE1 rewrite on hardware.
