# ATBM6461 UART flasher

Linux replacement for the vendor's Altobem WIFI IOT GUI (`bootloader_GUI.exe`
V1.0.52), for the Wansview A1 / T23ZN camera (Ingenic T23 SoC + ATBM6461
WiFi/MCU with a 4 MB SPI flash).

Everything here was reverse-engineered and verified on real hardware: the
Msg-v2 frame protocol, the checksum, the two service modes, the chip-erase
sequence and the full-flash (one-bin) write path.

## Quick start

```bash
pip install pyserial bleak

# Boot mode: inspect / dump / verify / flash the application
python3 src/atbm6461.py info
python3 src/atbm6461.py dump  --partition boot --out boot.bin
python3 src/atbm6461.py verify --partition boot --in recovery6461/boot_image_full.bin
python3 src/atbm6461.py write --partition code1 --yes

# Fresh flash / new network: set MCU WiFi credentials (app must be running)
python3 src/atbm6461.py provision --ssid <name> --psk <pass> --disconnect
python3 src/atbm6461.py ble-provision --ssid <name> --psk <pass> --yes   # over BLE

# ROM mode (BOOT_SEL grounded low through power-on): restore everything
python3 src/atbm6461.py recover --yes
```

Entering the modes:

* **Boot mode** — BOOT_SEL high, hold Enter while powering on → bootloader
  banner + `>` prompt.
* **ROM mode** — BOOT_SEL held low through power-on → `lmac uart download
  mode start`. Needed when the bootloader is missing or the flash is corrupt.

`--relay` (lab setup, `src/relayset.py`) power-cycles the camera while the
tool holds Enter.

## Repository layout

```
src/atbm6461.py             main tool (info/dump/verify/write/recover)
src/atbm6461_flash.py       earlier app-only flasher (kept, proven)
src/rom_erase.py            captured vendor chip-erase sequence
src/rom_flash_boot.py       type-7 boot-region writer (ROM mode)
src/verify_bootloader.py    rmem readback compare
src/extract_mcu_bundle.py   unpack system/mcu_fw/mcu_fw.bin to CODE1/CODE2
src/ble_smartcfg.py        BLE SmartConfig provisioner (recovered protocol)
src/relayset.py, relay.py   relay control used by --relay
recovery6461/
  ATBM6461-TOOL.md          complete manual & reference
  PROTOCOL-ATBM6461-UART.md raw protocol notes (frames, ack, erase, modes)
  partitions.json           editable partition table
  fw_update1.bin            CODE1 image (0x10000)
  fw_update2.bin            CODE2 image (0x40000)
  bootloader.bin            bootloader region only
  boot_image_full.bin       IVB + bootloader + boot_param (0x0-0xD100)
  firmware_full.bin         full 4 MB flash image for `recover`
```

## What it can do

| operation | mode | notes |
|---|---|---|
| inspect chip | Boot | `platinfo`, chipver (`0xB3`), IVB, boot_param |
| dump full / partition / range | Boot | ~3.7 KB/s (4 MB ≈ 19 min) |
| verify against a file | Boot | byte compare with first-diff report |
| write CODE1 / CODE2 | Boot | 4 KB blocks, ~10 KB/s, full-partition only |
| provision WiFi | app | `AT+WIFI_JOIN_AP`, persists in MCU config |
| chip erase + full-image write | ROM | restores bootloader/app/config/OTA/tail |

## Safety

* The first block of a write **erases the whole target partition** —
  partial writes are refused, and an aborted transfer leaves the partition
  blank (re-run the write, do not power-cycle).
* `recover` chip-erases the flash; it requires `--yes`.
* Keep the images in `recovery6461/` as your recovery set.

## Firmware versions

1.0.6u7 is the stock build; 1.0.9u1 (SDK 2.10) adds a BLE HID mouse and a
larger AT set. The newer build needs one-time manual WiFi provisioning
(`AT+WIFI_JOIN_AP=<ssid>,<psk>`) because its SoC credential path differs;
the credentials then persist in the MCU config. Never commit personal
credentials — full dumps contain them in clear.

## BLE provisioning

Verified working: `ble-provision` resets the stored WiFi
(`AT+FLASH_CONFIG_RESET` + reboot), starts BLE SmartConfig, sends the frames
recovered from the Septekon app and verifies the join. See
`recovery6461/BLE-PROVISIONING.md`.

## Documentation

Read `recovery6461/ATBM6461-TOOL.md` — it covers the device architecture,
verified flash layout, both service modes, all commands and options,
protocol details, measured performance, troubleshooting, the recovery
runbook and the verified/open items.

## Status

Validated on hardware: `info`, `dump` (byte-exact), `verify` (`MATCH`),
`write` (CODE1 48/48 blocks, camera operational afterwards), and a complete
ROM-mode recovery that restored the bootloader and verified 53,504/53,504
bytes against the saved image.

The firmware images are vendor firmware captured from the device and are
included only for private recovery use.
